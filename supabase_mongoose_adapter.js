'use strict';
/**
 * supabase_mongoose_adapter.js
 * Drop-in replacement for `mongoose` — maps Mongoose API onto Supabase REST.
 * Strategy: every document is stored as a row with (id TEXT PK, doc JSONB).
 * All query logic runs in-process on the fetched JSONB payload.
 */

const { createClient } = require('@supabase/supabase-js');
const crypto = require('crypto');
const EventEmitter = require('events');

// ─── Supabase client (lazy-initialised on connect) ───────────────────────────
let _supabase = null;
let _readyState = 0; // 0=disconnected 1=connected
const _connectionEmitter = new EventEmitter();

function getClient() {
    if (!_supabase) throw new Error('Supabase not connected. Call mongoose.connect() first.');
    return _supabase;
}

// ─── Table name registry ──────────────────────────────────────────────────────
const MODEL_TABLE_MAP = {
    Account: 'accounts',
    SystemProxy: 'system_proxies',
    TelegramUser: 'telegram_users',
    TelegramSession: 'telegram_sessions',
    TelegramLoginCode: 'telegram_login_codes',
    BotState: 'bot_states',
    ShopeeAccountLookupCache: 'shopee_account_lookup_cache',
    ShopeeProductResultCache: 'shopee_product_result_cache',
};

function tableForModel(name) {
    return MODEL_TABLE_MAP[name] || name.toLowerCase() + 's';
}

// ─── ID helpers ───────────────────────────────────────────────────────────────
function newObjectId() {
    // Supabase/Postgres sử dụng UUID format: xxxxxxxx-xxxx-xxxx-xxxx-xxxxxxxxxxxx
    // Tạo UUID v4 compliant để tương thích với Supabase
    const hex = crypto.randomBytes(16).toString('hex');
    return `${hex.substr(0,8)}-${hex.substr(8,4)}-${hex.substr(12,4)}-${hex.substr(16,4)}-${hex.substr(20,12)}`;
}

function isValidObjectId(str) {
    // Accept both MongoDB ObjectId (24 hex) and UUID format
    return typeof str === 'string' && (/^[a-f0-9]{24}$/.test(str) || /^[a-f0-9]{8}-[a-f0-9]{4}-[a-f0-9]{4}-[a-f0-9]{4}-[a-f0-9]{12}$/.test(str));
}

// ─── Schema (no-op stub, just stores defaults) ────────────────────────────────
class Schema {
    constructor(definition, options) {
        this.definition = definition || {};
        this.options = options || {};
        this._indexes = [];
        this._defaults = extractDefaults(definition || {});
    }
    index() { return this; }
    pre() { return this; }
    post() { return this; }
    virtual() { return { get() {}, set() {} }; }
    plugin() { return this; }
}

function extractDefaults(def, prefix) {
    const out = {};
    for (const [k, v] of Object.entries(def)) {
        const fullKey = prefix ? `${prefix}.${k}` : k;
        if (v && typeof v === 'object' && !Array.isArray(v)) {
            if ('default' in v) {
                out[fullKey] = typeof v.default === 'function' ? v.default : () => v.default;
            } else if (v.type === undefined) {
                Object.assign(out, extractDefaults(v, fullKey));
            }
        }
    }
    return out;
}

function applyDefaults(schema, data) {
    const result = Object.assign({}, data);
    for (const [key, defaultFn] of Object.entries(schema._defaults)) {
        if (result[key] === undefined) result[key] = defaultFn();
    }
    return result;
}

// ─── In-process filter engine ─────────────────────────────────────────────────
function matchDoc(doc, query) {
    if (!query || typeof query !== 'object') return true;
    for (const [key, cond] of Object.entries(query)) {
        if (key === '$and') { if (!cond.every(c => matchDoc(doc, c))) return false; continue; }
        if (key === '$or')  { if (!cond.some(c => matchDoc(doc, c)))  return false; continue; }
        if (key === '$nor') { if (cond.some(c => matchDoc(doc, c)))   return false; continue; }

        const val = getNestedValue(doc, key);
        if (cond !== null && typeof cond === 'object' && !Array.isArray(cond)) {
            for (const [op, opVal] of Object.entries(cond)) {
                switch (op) {
                    case '$eq':     if (!looseEq(val, opVal)) return false; break;
                    case '$ne':     if (looseEq(val, opVal))  return false; break;
                    case '$gt':     if (!(val > opVal))        return false; break;
                    case '$gte':    if (!(val >= opVal))       return false; break;
                    case '$lt':     if (!(val < opVal))        return false; break;
                    case '$lte':    if (!(val <= opVal))       return false; break;
                    case '$in':     if (!opVal.some(v => looseEq(val, v))) return false; break;
                    case '$nin':    if (opVal.some(v => looseEq(val, v)))  return false; break;
                    case '$exists': if (Boolean(opVal) !== (val !== undefined)) return false; break;
                    case '$regex': {
                        const flags = cond.$options || '';
                        if (!new RegExp(opVal, flags).test(String(val ?? ''))) return false;
                        break;
                    }
                    case '$options': break; // handled above
                    default: break;
                }
            }
        } else {
            if (!looseEq(val, cond)) return false;
        }
    }
    return true;
}

function getNestedValue(obj, path) {
    const parts = String(path).split('.');
    let cur = obj;
    for (const p of parts) {
        if (cur == null) return undefined;
        cur = cur[p];
    }
    return cur;
}

function looseEq(a, b) {
    if (a === b) return true;
    if (a == null && b == null) return true;
    return String(a) === String(b);
}

// ─── Sort / update helpers ────────────────────────────────────────────────────
function sortDocs(docs, sortSpec) {
    if (!sortSpec) return docs;
    const entries = typeof sortSpec === 'string'
        ? [[sortSpec, 1]]
        : Object.entries(sortSpec);
    return [...docs].sort((a, b) => {
        for (const [key, dir] of entries) {
            const av = getNestedValue(a, key);
            const bv = getNestedValue(b, key);
            const d = dir === -1 || dir === 'desc' ? -1 : 1;
            if (av == null && bv == null) continue;
            if (av == null) return d;
            if (bv == null) return -d;
            if (av < bv) return -d;
            if (av > bv) return d;
        }
        return 0;
    });
}

function applyUpdate(doc, update) {
    const result = deepClone(doc);
    if (!update || typeof update !== 'object') return result;

    // Plain replacement (no operators)
    if (!Object.keys(update).some(k => k.startsWith('$'))) {
        return Object.assign(result, update);
    }

    if (update.$set)    { for (const [k, v] of Object.entries(update.$set))    setNestedValue(result, k, v); }
    if (update.$unset)  { for (const k of Object.keys(update.$unset))          deleteNestedValue(result, k); }
    if (update.$inc)    { for (const [k, v] of Object.entries(update.$inc))    setNestedValue(result, k, (getNestedValue(result, k) || 0) + v); }
    if (update.$push)   {
        for (const [k, v] of Object.entries(update.$push)) {
            const arr = getNestedValue(result, k) || [];
            if (v && typeof v === 'object' && v.$each) arr.push(...v.$each);
            else arr.push(v);
            setNestedValue(result, k, arr);
        }
    }
    if (update.$pull)   {
        for (const [k, v] of Object.entries(update.$pull)) {
            const arr = getNestedValue(result, k) || [];
            setNestedValue(result, k, arr.filter(item => !matchDoc({ _v: item }, { _v: v })));
        }
    }
    if (update.$addToSet) {
        for (const [k, v] of Object.entries(update.$addToSet)) {
            const arr = getNestedValue(result, k) || [];
            const items = v && typeof v === 'object' && v.$each ? v.$each : [v];
            for (const item of items) {
                if (!arr.some(x => looseEq(x, item))) arr.push(item);
            }
            setNestedValue(result, k, arr);
        }
    }
    if (update.$setOnInsert) { /* handled during upsert */ }
    return result;
}

function setNestedValue(obj, path, value) {
    const parts = String(path).split('.');
    let cur = obj;
    for (let i = 0; i < parts.length - 1; i++) {
        if (cur[parts[i]] == null || typeof cur[parts[i]] !== 'object') cur[parts[i]] = {};
        cur = cur[parts[i]];
    }
    cur[parts[parts.length - 1]] = value;
}

function deleteNestedValue(obj, path) {
    const parts = String(path).split('.');
    let cur = obj;
    for (let i = 0; i < parts.length - 1; i++) {
        if (!cur || typeof cur !== 'object') return;
        cur = cur[parts[i]];
    }
    if (cur && typeof cur === 'object') delete cur[parts[parts.length - 1]];
}

function deepClone(obj) {
    if (obj === null || typeof obj !== 'object') return obj;
    try { return JSON.parse(JSON.stringify(obj)); } catch { return Object.assign({}, obj); }
}

// ─── Supabase row ↔ document ──────────────────────────────────────────────────
function rowToDoc(row) {
    if (!row) return null;
    const doc = deepClone((row.doc && typeof row.doc === 'object') ? row.doc : {});
    // Promote top-level columns into doc so filters & property access work
    for (const [k, v] of Object.entries(row)) {
        if (k !== 'doc' && v !== null && v !== undefined) {
            if (!(k in doc) || doc[k] === null || doc[k] === undefined) {
                doc[k] = v;
            }
        }
    }
    // Fallback for proxy & camelCase attributes
    const proxyVal = row.proxy || doc.proxy || doc.formattedProxy || '';
    if (proxyVal) {
        doc.proxy = proxyVal;
        doc.formattedProxy = proxyVal;
    }
    const telegramIdVal = row.telegramId || row.telegram_id || doc.telegramId || doc.telegram_id || '';
    if (telegramIdVal) {
        doc.telegramId = String(telegramIdVal);
        doc.telegram_id = String(telegramIdVal);
    }
    const phoneHintVal = row.phoneHint || row.phone_hint || doc.phoneHint || doc.phone_hint || '';
    if (phoneHintVal) {
        doc.phoneHint = String(phoneHintVal);
    }
    const lastCheckedVal = row.lastChecked || row.last_checked || doc.lastChecked || doc.last_checked;
    if (lastCheckedVal) {
        doc.lastChecked = lastCheckedVal;
    }
    const proxySourceVal = row.proxySource || row.proxy_source || doc.proxySource || doc.proxy_source;
    if (proxySourceVal) {
        doc.proxySource = proxySourceVal;
    }
    const proxyAssignedAtVal = row.proxyAssignedAt || row.proxy_assigned_at || doc.proxyAssignedAt || doc.proxy_assigned_at;
    if (proxyAssignedAtVal) {
        doc.proxyAssignedAt = proxyAssignedAtVal;
    }

    if (!doc._id) doc._id = String(row._id || row.id || '');
    if (!doc.id)  doc.id  = doc._id;
    return doc;
}

function docToRow(doc) {
    const id = String(doc._id || doc.id || newObjectId());
    const payload = deepClone(doc);
    payload._id = id;
    payload.id  = id;
    const row = { id, doc: payload };
    for (const key of ['username', 'status', 'proxy', 'cookie', 'loginMethod', 'proxySource']) {
        if (doc[key] !== undefined && doc[key] !== null) row[key] = doc[key];
    }
    if (doc.telegramId) row.telegram_id = String(doc.telegramId);
    if (doc.phoneHint) row.phone_hint = String(doc.phoneHint);
    if (doc.proxySource) row.proxy_source = String(doc.proxySource);
    if (doc.lastChecked) row.last_checked = doc.lastChecked;
    if (doc.proxyAssignedAt) row.proxy_assigned_at = doc.proxyAssignedAt;
    return row;
}

// ─── Fetch all rows from a table ─────────────────────────────────────────────
async function fetchAllRows(table) {
    const client = getClient();
    // Supabase returns max 1000 rows by default; page through all
    let from = 0;
    const pageSize = 1000;
    const all = [];
    while (true) {
        const { data, error } = await client
            .from(table)
            .select('*')
            .range(from, from + pageSize - 1);
        if (error) {
            // Table doesn't exist → return empty
            if (error.code === 'PGRST200' || error.code === 'PGRST205' || /does not exist|schema cache/i.test(error.message || '')) return [];
            throw new Error(`Supabase fetch error [${table}]: ${error.message}`);
        }
        all.push(...(data || []));
        if (!data || data.length < pageSize) break;
        from += pageSize;
    }
    return all;
}

async function fetchAndFilter(table, query) {
    const rows = await fetchAllRows(table);
    const docs = rows.map(rowToDoc);
    return docs.filter(d => matchDoc(d, query || {}));
}

// ─── QueryBuilder — supports chained .sort().limit().select().lean() ─────────
class QueryBuilder {
    constructor(promiseFn) {
        this._promiseFn = promiseFn;
        this._sort = null;
        this._limit = null;
        this._skip = null;
        this._select = null;
        this._isLean = false;
        this._isSingle = false;
    }

    sort(spec) { this._sort = spec; return this; }
    limit(n)   { this._limit = Number(n); return this; }
    skip(n)    { this._skip = Number(n); return this; }
    select(fields) { this._select = fields; return this; }
    lean()     { this._isLean = true; return this; }

    _postProcess(docs) {
        if (this._sort)  docs = sortDocs(docs, this._sort);
        if (this._skip)  docs = docs.slice(this._skip);
        if (this._limit) docs = docs.slice(0, this._limit);
        if (this._select) {
            const fields = typeof this._select === 'string'
                ? this._select.split(/\s+/).filter(Boolean)
                : Object.keys(this._select).filter(k => this._select[k]);
            docs = docs.map(d => {
                const out = { _id: d._id };
                for (const f of fields) out[f] = d[f];
                return out;
            });
        }
        return docs;
    }

    then(resolve, reject) {
        return this._promiseFn(this).then(resolve, reject);
    }
    catch(reject) { return this.then(undefined, reject); }
    finally(fn)   { return this.then(undefined, undefined).finally(fn); }
}

// ─── Document proxy — gives .save() and $locals on returned docs ──────────────
function wrapDoc(rawDoc, table, schema) {
    if (!rawDoc) return null;
    // KHÔNG deep clone — làm việc trực tiếp trên object để mutations được preserve
    const doc = rawDoc;
    
    // $locals is a non-enumerable scratch space (Mongoose behaviour)
    if (!doc.$locals) {
        Object.defineProperty(doc, '$locals', { value: {}, writable: true, enumerable: false, configurable: true });
    }

    // save() method — chỉ thêm nếu chưa có
    if (!doc.save || typeof doc.save !== 'function') {
        Object.defineProperty(doc, 'save', {
            value: async function() {
                const row = docToRow(this);
                const client = getClient();
                const { error } = await client.from(table).upsert(row, { onConflict: 'id' });
                if (error) throw new Error(`save() failed [${table}]: ${error.message}`);
                return this;
            },
            writable: true,
            enumerable: false,
            configurable: true
        });
    }

    // toObject / toJSON — return plain data (strip save/$locals)
    if (!doc.toObject) {
        Object.defineProperty(doc, 'toObject', {
            value: function() { 
                const plain = {};
                for (const k in this) {
                    if (k !== 'save' && k !== 'toObject' && k !== 'toJSON' && k !== '$locals') {
                        plain[k] = this[k];
                    }
                }
                return plain;
            },
            enumerable: false,
            configurable: true
        });
    }
    
    if (!doc.toJSON) {
        Object.defineProperty(doc, 'toJSON', {
            value: function() { return this.toObject(); },
            enumerable: false,
            configurable: true
        });
    }

    return doc;
}

// ─── Model class ──────────────────────────────────────────────────────────────
class Model {
    constructor(data) {
        // new Model(data) — builds an unsaved document
        const withDefaults = applyDefaults(this.constructor._schema, data || {});
        if (!withDefaults._id) withDefaults._id = newObjectId();
        if (!withDefaults.id)  withDefaults.id  = withDefaults._id;
        const doc = wrapDoc(withDefaults, this.constructor._table, this.constructor._schema);
        return doc; // return the plain object so callers can do `const acc = new Account({...}); acc.save()`
    }

    // ── Static query methods ────────────────────────────────────────────────
    static find(query) {
        const table = this._table;
        const schema = this._schema;
        return new QueryBuilder(async (qb) => {
            const docs = await fetchAndFilter(table, query);
            const processed = qb._postProcess(docs);
            return processed.map(d => qb._isLean ? d : wrapDoc(d, table, schema));
        });
    }

    static findOne(query) {
        const table = this._table;
        const schema = this._schema;
        return new QueryBuilder(async (qb) => {
            const docs = await fetchAndFilter(table, query);
            const sorted = qb._sort ? sortDocs(docs, qb._sort) : docs;
            const raw = sorted[0] || null;
            if (!raw) return null;
            let result = raw;
            if (qb._select) {
                const fields = typeof qb._select === 'string'
                    ? qb._select.split(/\s+/).filter(Boolean)
                    : Object.keys(qb._select).filter(k => qb._select[k]);
                const out = { _id: raw._id };
                for (const f of fields) out[f] = raw[f];
                result = out;
            }
            return qb._isLean ? result : wrapDoc(result, table, schema);
        });
    }

    static findById(id) {
        return this.findOne({ _id: String(id) });
    }

    static async findOneAndUpdate(query, update, options) {
        const table = this._table;
        const schema = this._schema;
        const client = getClient();
        const docs = await fetchAndFilter(table, query);
        let doc = docs[0] || null;
        let isInsert = false;

        if (!doc) {
            if (!options?.upsert) return null;
            // Build new doc from query fields + $setOnInsert
            doc = deepClone(query);
            doc._id = newObjectId();
            doc.id  = doc._id;
            isInsert = true;
            if (update.$setOnInsert) Object.assign(doc, update.$setOnInsert);
        }

        const updated = applyUpdate(doc, update);
        if (isInsert) {
            const withDefaults = applyDefaults(schema, updated);
            const row = docToRow(withDefaults);
            const { error } = await client.from(table).upsert(row, { onConflict: 'id' });
            if (error) throw new Error(`findOneAndUpdate insert [${table}]: ${error.message}`);
            return options?.new !== false ? wrapDoc(withDefaults, table, schema) : null;
        } else {
            const row = docToRow(updated);
            const { error } = await client.from(table).upsert(row, { onConflict: 'id' });
            if (error) throw new Error(`findOneAndUpdate update [${table}]: ${error.message}`);
            return options?.new !== false ? wrapDoc(updated, table, schema) : wrapDoc(doc, table, schema);
        }
    }

    static async updateOne(query, update) {
        const table = this._table;
        const client = getClient();
        const docs = await fetchAndFilter(table, query);
        const doc = docs[0];
        if (!doc) return { matchedCount: 0, modifiedCount: 0, acknowledged: true };
        const updated = applyUpdate(doc, update);
        const row = docToRow(updated);
        const { error } = await client.from(table).upsert(row, { onConflict: 'id' });
        if (error) throw new Error(`updateOne [${table}]: ${error.message}`);
        return { matchedCount: 1, modifiedCount: 1, acknowledged: true };
    }

    static async updateMany(query, update) {
        const table = this._table;
        const client = getClient();
        const docs = await fetchAndFilter(table, query);
        if (!docs.length) return { matchedCount: 0, modifiedCount: 0, acknowledged: true };
        const rows = docs.map(doc => docToRow(applyUpdate(doc, update)));
        const { error } = await client.from(table).upsert(rows, { onConflict: 'id' });
        if (error) throw new Error(`updateMany [${table}]: ${error.message}`);
        return { matchedCount: docs.length, modifiedCount: docs.length, acknowledged: true };
    }

    static async deleteOne(query) {
        const table = this._table;
        const client = getClient();
        const docs = await fetchAndFilter(table, query);
        if (!docs.length) return { deletedCount: 0, acknowledged: true };
        const id = docs[0]._id || docs[0].id;
        const { error } = await client.from(table).delete().eq('id', String(id));
        if (error) throw new Error(`deleteOne [${table}]: ${error.message}`);
        return { deletedCount: 1, acknowledged: true };
    }

    static async deleteMany(query) {
        const table = this._table;
        const client = getClient();
        const docs = await fetchAndFilter(table, query);
        if (!docs.length) return { deletedCount: 0, acknowledged: true };
        const ids = docs.map(d => String(d._id || d.id));
        const { error } = await client.from(table).delete().in('id', ids);
        if (error) throw new Error(`deleteMany [${table}]: ${error.message}`);
        return { deletedCount: ids.length, acknowledged: true };
    }

    static async countDocuments(query) {
        const docs = await fetchAndFilter(this._table, query || {});
        return docs.length;
    }

    static async estimatedDocumentCount() {
        return this.countDocuments({});
    }

    static async distinct(field, query) {
        const docs = await fetchAndFilter(this._table, query || {});
        const seen = new Set();
        const out = [];
        for (const d of docs) {
            const v = getNestedValue(d, field);
            const key = JSON.stringify(v);
            if (!seen.has(key)) { seen.add(key); out.push(v); }
        }
        return out;
    }

    static aggregate(pipeline) {
        const table = this._table;
        // Returns a thenable
        return {
            then: async (resolve, reject) => {
                try {
                    let docs = await fetchAllRows(table).then(rows => rows.map(rowToDoc));
                    for (const stage of (pipeline || [])) {
                        if (stage.$match)  docs = docs.filter(d => matchDoc(d, stage.$match));
                        if (stage.$sort)   docs = sortDocs(docs, stage.$sort);
                        if (stage.$limit)  docs = docs.slice(0, stage.$limit);
                        if (stage.$skip)   docs = docs.slice(stage.$skip);
                        if (stage.$sample) {
                            const n = stage.$sample.size || 1;
                            const shuffled = [...docs].sort(() => Math.random() - 0.5);
                            docs = shuffled.slice(0, n);
                        }
                        if (stage.$group) {
                            // Minimal group support
                            const grouped = {};
                            for (const d of docs) {
                                const key = JSON.stringify(stage.$group._id);
                                if (!grouped[key]) grouped[key] = { _id: stage.$group._id, _docs: [] };
                                grouped[key]._docs.push(d);
                            }
                            docs = Object.values(grouped).map(g => {
                                const out = { _id: g._id };
                                for (const [k, expr] of Object.entries(stage.$group)) {
                                    if (k === '_id') continue;
                                    if (expr.$sum !== undefined) {
                                        const field = typeof expr.$sum === 'string' ? expr.$sum.replace('$', '') : null;
                                        out[k] = g._docs.reduce((s, d) => s + (field ? Number(getNestedValue(d, field) || 0) : Number(expr.$sum)), 0);
                                    } else if (expr.$first !== undefined) {
                                        const field = typeof expr.$first === 'string' ? expr.$first.replace('$', '') : null;
                                        out[k] = field ? getNestedValue(g._docs[0], field) : expr.$first;
                                    }
                                }
                                return out;
                            });
                        }
                        if (stage.$project) {
                            const fields = Object.keys(stage.$project).filter(k => stage.$project[k] && k !== '_id');
                            docs = docs.map(d => {
                                const out = {};
                                if (stage.$project._id !== 0) out._id = d._id;
                                for (const f of fields) out[f] = getNestedValue(d, f);
                                return out;
                            });
                        }
                    }
                    resolve(docs);
                } catch (e) { reject(e); }
            },
            catch(fn)   { return this.then(null, fn); },
            finally(fn) { return this.then(v => { fn(); return v; }, e => { fn(); throw e; }); }
        };
    }

    static async create(data) {
        const doc = new this(data);
        await doc.save();
        return doc;
    }
}

// ─── Model registry ───────────────────────────────────────────────────────────
const _models = {};

function createModel(name, schema) {
    const table = tableForModel(name);

    class SupabaseModel extends Model {}
    SupabaseModel._table  = table;
    SupabaseModel._schema = schema;
    SupabaseModel._name   = name;
    // Make constructor name match for debugging
    Object.defineProperty(SupabaseModel, 'name', { value: name });

    _models[name] = SupabaseModel;
    return SupabaseModel;
}

// ─── Connection object (mimics mongoose.connection) ───────────────────────────
const connection = Object.assign(new EventEmitter(), {
    get readyState() { return _readyState; },
    get name() { return 'supabase'; },
    db: {
        admin: () => ({
            ping: async () => {
                // Verify connectivity by doing a lightweight query
                const client = getClient();
                const { error } = await client.from('accounts').select('id').limit(1);
                // PGRST200 = table not found = still connected
                if (error && !/does not exist|PGRST/i.test(error.message || '')) {
                    throw new Error(error.message);
                }
                return true;
            }
        })
    },
    useDb: (name) => {
        // Multi-db: not natively supported in Supabase — return same connection
        return {
            models: _models,
            model: (modelName, schema) => {
                if (_models[modelName]) return _models[modelName];
                return createModel(modelName, schema || new Schema({}));
            }
        };
    }
});

// ─── Main mongoose-compatible export object ───────────────────────────────────
const mongoose = {
    Schema,
    connection,
    models: _models,

    set(key, value) {
        // Ignore bufferCommands etc — not applicable to Supabase
    },

    async connect(uri, opts) {
        // uri is ignored — we use SUPABASE_URL + SUPABASE_KEY from env
        const url = String(process.env.SUPABASE_URL || '').replace(/^["']|["']$/g, '').trim();
        const key = String(process.env.SUPABASE_KEY || '').replace(/^["']|["']$/g, '').trim();
        if (!url || !key) throw new Error('SUPABASE_URL and SUPABASE_KEY environment variables are required');
        _supabase = createClient(url, key, {
            auth: { persistSession: false, autoRefreshToken: false }
        });
        _readyState = 1;
        connection.emit('connected');
        return { connection };
    },

    disconnect: async () => {
        _supabase = null;
        _readyState = 0;
        connection.emit('disconnected');
    },

    model(name, schema) {
        if (_models[name]) return _models[name];
        return createModel(name, schema || new Schema({}));
    },

    Types: {
        ObjectId: {
            isValid(str) { return isValidObjectId(String(str || '')); }
        }
    }
};

module.exports = mongoose;
