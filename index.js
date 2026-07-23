const express = require('express');
const mongoose = require('./supabase_mongoose_adapter'); // Thay Mongoose bằng Supabase adapter
const cors = require('cors');
const axios = require('axios');
const crypto = require('crypto');
const fs = require('fs');
const path = require('path');
const { HttpsProxyAgent } = require('https-proxy-agent');
const { SocksProxyAgent } = require('socks-proxy-agent');
let playwright;
try {
    playwright = require('playwright-core');
} catch (e) {
    try {
        playwright = require('playwright');
    } catch (fallbackError) {
        console.warn('Playwright not installed, fallback bypass will be limited.');
    }
}
let serverlessChromium;
let serverlessChromiumLoaded = false;
let serverlessChromiumLoadPromise = null;
let serverlessChromiumError = '';
let chromiumExecutablePathCache = {
    path: '',
    error: '',
    checkedAt: 0
};

const shopeeProductBrowserState = {
    browser: null,
    context: null,
    page: null,
    proxyUrl: '',
    cookieKey: '',
    productKey: '',
    dataCache: new Map(),
    resultCache: new Map(),
    task: Promise.resolve()
};

const shopeeAccountBrowserState = {
    browser: null,
    proxyUrl: '',
    activeChecks: 0  // đếm số concurrent requests đang dùng browser
};

const shopeeAccountCheckCache = new Map();
const shopeeAccountPagePool = new Map();
let shopeeAccountWarmupTask = null;
let shopeeAccountBrowserLaunchTask = null;


function loadLocalEnvFile() {
    const envPath = path.join(process.cwd(), '.env');
    if (!fs.existsSync(envPath)) return;

    const lines = fs.readFileSync(envPath, 'utf8').split(/\r?\n/);
    for (const line of lines) {
        const trimmed = line.trim();
        if (!trimmed || trimmed.startsWith('#')) continue;
        const separatorIndex = trimmed.indexOf('=');
        if (separatorIndex === -1) continue;

        const key = trimmed.slice(0, separatorIndex).trim();
        let value = trimmed.slice(separatorIndex + 1).trim();
        if (!key || Object.prototype.hasOwnProperty.call(process.env, key)) continue;

        if ((value.startsWith('"') && value.endsWith('"')) || (value.startsWith("'") && value.endsWith("'"))) {
            value = value.slice(1, -1);
        }
        process.env[key] = value;
    }
}

loadLocalEnvFile();

const app = express();
app.set('trust proxy', 1);

// --- BẢO MẬT API (Rate Limit & Anti-Bot) ---
app.disable('x-powered-by'); // Ẩn thông tin Express (tránh bị phát hiện dùng Node.js)

// 1. Chặn các User-Agent từ tool tự động (Postman, curl, python, v.v.)
app.use((req, res, next) => {
    const ua = (req.headers['user-agent'] || '').toLowerCase();
    const blockedAgents = ['curl', 'python-requests', 'wget', 'postman', 'insomnia', 'httpclient', 'scrapy'];
    if (blockedAgents.some(agent => ua.includes(agent))) {
        return res.status(403).json({ success: false, error: 'Access Denied' });
    }
    next();
});

// 2. Giới hạn tốc độ (Rate Limiting) - Tránh spam/cào dữ liệu (120 req / phút / IP)
const ipRequestCache = new Map();
const rateLimitExemptApiPaths = [
    /^\/api\/shopee\/email\/add(?:\/bulk)?$/i
];
app.use((req, res, next) => {
    if (!req.path.startsWith('/api/')) return next();
    if (rateLimitExemptApiPaths.some(pattern => pattern.test(req.path || ''))) return next();
    
    const ip = req.headers['x-forwarded-for'] || req.socket.remoteAddress || 'unknown';
    const now = Date.now();
    const apiRateLimitPerMinute = Number(process.env.API_RATE_LIMIT_PER_MINUTE || 120);
    if (!Number.isFinite(apiRateLimitPerMinute) || apiRateLimitPerMinute <= 0) return next();
    
    if (ipRequestCache.size > 5000) ipRequestCache.clear(); // Giải phóng RAM nếu quá nhiều IP
    
    const record = ipRequestCache.get(ip) || { count: 0, startTime: now };
    if (now - record.startTime > 60000) {
        record.count = 1;
        record.startTime = now;
    } else {
        record.count++;
    }
    ipRequestCache.set(ip, record);
    
    if (record.count > apiRateLimitPerMinute) {
        return res.status(429).json({ success: false, error: 'Too Many Requests. Vui lòng thử lại sau.' });
    }
    next();
});
// -------------------------------------------

app.use(cors());
app.use(express.json({ limit: process.env.API_JSON_LIMIT || '20mb' }));
function getStaticDir() {
    const parentDir = path.join(__dirname, '..');
    if (fs.existsSync(path.join(parentDir, 'index.html'))) return parentDir;
    const parentPublic = path.join(__dirname, '..', 'public');
    if (fs.existsSync(parentPublic)) return parentPublic;
    const localPublic = path.join(__dirname, 'public');
    if (fs.existsSync(localPublic)) return localPublic;
    return __dirname;
}

app.use(express.static(getStaticDir()));
app.use((req, _res, next) => {
    if (/^\/api\/shopee\/(?:account\/check|phone\/check|check-phone)/i.test(req.path || '')) {
        scheduleShopeeAccountBrowserWarmup();
    }
    next();
});

const PYTHON_QR_API = 'https://qrshopee.vercel.app';
const SHOPEE_ORDER_PAGE_LIMIT = Number(process.env.SHOPEE_ORDER_PAGE_LIMIT || 20);
const SHOPEE_ORDER_MAX_PAGES = Number(process.env.SHOPEE_ORDER_MAX_PAGES || 100);
const SHOPEE_DETAIL_BATCH_SIZE = Number(process.env.SHOPEE_DETAIL_BATCH_SIZE || 4);
const CARRIER_TRACKING_BATCH_SIZE = Math.max(1, Math.min(10, Number(process.env.CARRIER_TRACKING_BATCH_SIZE || 4) || 4));
const CARRIER_TRACKING_PROXY_ROTATE_EVERY = Math.max(1, Number(process.env.CARRIER_TRACKING_PROXY_ROTATE_EVERY || 500) || 500);
const CARRIER_TRACKING_REQUEST_TIMEOUT = Math.max(5000, Number(process.env.CARRIER_TRACKING_REQUEST_TIMEOUT || 15000) || 15000);
const SPX_TRACKING_API_URL = String(
    process.env.SPX_TRACKING_API_URL
    || 'https://spx.vn/shipment/order/open/order/get_order_info'
).trim();
const SHOPEE_PRODUCT_BROWSER_SLEEP_MS = Number(process.env.SHOPEE_PRODUCT_BROWSER_SLEEP_MS || 1000);
const SHOPEE_PRODUCT_CACHE_TTL = Math.max(10000, Number(process.env.SHOPEE_PRODUCT_CACHE_TTL || 300000) || 300000);
const SHOPEE_PRODUCT_CACHE_MAX = Math.max(10, Number(process.env.SHOPEE_PRODUCT_CACHE_MAX || 200) || 200);
const SHOPEE_PRODUCT_BROWSER_TIMEOUT = Math.max(8000, Number(process.env.SHOPEE_PRODUCT_BROWSER_TIMEOUT || 15000) || 15000);
const SHOPEE_ACCOUNT_CHECK_MAX_SESSIONS = Number(process.env.SHOPEE_ACCOUNT_CHECK_MAX_SESSIONS || 5);
const SHOPEE_ACCOUNT_CHECK_BATCH_SIZE = Math.max(1, Math.min(20, Number(process.env.SHOPEE_ACCOUNT_CHECK_BATCH_SIZE || 5) || 5));
const SHOPEE_ACCOUNT_WARMUP_TIMEOUT = Number(process.env.SHOPEE_ACCOUNT_WARMUP_TIMEOUT || 0);
const SHOPEE_ACCOUNT_REQUEST_TIMEOUT = Number(process.env.SHOPEE_ACCOUNT_REQUEST_TIMEOUT || 0);
const SHOPEE_ACCOUNT_CANDIDATE_TIMEOUT = Number(process.env.SHOPEE_ACCOUNT_CANDIDATE_TIMEOUT || 0);
const SHOPEE_ACCOUNT_FAST_REQUEST_TIMEOUT = Number(process.env.SHOPEE_ACCOUNT_FAST_REQUEST_TIMEOUT || 0);
const SHOPEE_ACCOUNT_FAST_CANDIDATE_TIMEOUT = Number(process.env.SHOPEE_ACCOUNT_FAST_CANDIDATE_TIMEOUT || 0);
const SHOPEE_ACCOUNT_FAST_API_TIMEOUT = Number(process.env.SHOPEE_ACCOUNT_FAST_API_TIMEOUT || 0);
const SHOPEE_ACCOUNT_FULL_API_TIMEOUT = Number(process.env.SHOPEE_ACCOUNT_FULL_API_TIMEOUT || 0);
const SHOPEE_ACCOUNT_FORCE_WARMUP = String(process.env.SHOPEE_ACCOUNT_FORCE_WARMUP || 'false').toLowerCase() === 'true';
const SHOPEE_ACCOUNT_BROWSER_FALLBACK = String(process.env.SHOPEE_ACCOUNT_BROWSER_FALLBACK || 'true').toLowerCase() === 'true';
const SHOPEE_ACCOUNT_COOKIELESS_BROWSER = String(process.env.SHOPEE_ACCOUNT_COOKIELESS_BROWSER || 'false').toLowerCase() === 'true';
const SHOPEE_ACCOUNT_SKIP_F02_SESSIONS = String(process.env.SHOPEE_ACCOUNT_SKIP_F02_SESSIONS || 'true').toLowerCase() === 'true';
const SHOPEE_ACCOUNT_BROWSER_TIMEOUT = Number(process.env.SHOPEE_ACCOUNT_BROWSER_TIMEOUT || 0);
const SHOPEE_ACCOUNT_CHECK_CACHE_TTL = 0;
const SHOPEE_ACCOUNT_CHECK_DB_CACHE_TTL = 0;
const SHOPEE_ACCOUNT_FAST_STATUS = false;
const SHOPEE_ACCOUNT_SKIP_DIRECT_WHEN_BROWSER = String(process.env.SHOPEE_ACCOUNT_SKIP_DIRECT_WHEN_BROWSER || 'false').toLowerCase() === 'true';
const SHOPEE_ACCOUNT_BROWSER_SESSIONS = Math.max(1, Math.min(10, Number(process.env.SHOPEE_ACCOUNT_BROWSER_SESSIONS || 3) || 3));
const SHOPEE_ACCOUNT_BROWSER_PAGE_REUSE = String(
    process.env.SHOPEE_ACCOUNT_BROWSER_PAGE_REUSE ?? 'true'
).toLowerCase() === 'true';
const SHOPEE_ACCOUNT_BROWSER_PAGE_TTL = Number(process.env.SHOPEE_ACCOUNT_BROWSER_PAGE_TTL || 120000);
const SHOPEE_ACCOUNT_BROWSER_PAGE_POOL_MAX = Math.max(1, Math.min(20, Number(
    process.env.SHOPEE_ACCOUNT_BROWSER_PAGE_POOL_MAX || (isServerlessRuntime() ? 1 : 10)
) || (isServerlessRuntime() ? 1 : 10)));
const SHOPEE_ACCOUNT_BROWSER_READY_SLEEP = Number(process.env.SHOPEE_ACCOUNT_BROWSER_READY_SLEEP || 0);
const SHOPEE_ACCOUNT_BROWSER_FAST_READY_SLEEP = Number(process.env.SHOPEE_ACCOUNT_BROWSER_FAST_READY_SLEEP || 0);
const SHOPEE_ACCOUNT_BROWSER_SETTLE_TIMEOUT = Number(process.env.SHOPEE_ACCOUNT_BROWSER_SETTLE_TIMEOUT || 0);
const SHOPEE_ACCOUNT_BROWSER_SETTLE_POLL = Number(process.env.SHOPEE_ACCOUNT_BROWSER_SETTLE_POLL || 200);
const SHOPEE_ACCOUNT_BROWSER_RETRIES = 1;
const SHOPEE_ACCOUNT_BROWSER_BACKGROUND_WARMUP = String(
    process.env.SHOPEE_ACCOUNT_BROWSER_BACKGROUND_WARMUP ?? 'false'
).toLowerCase() === 'true';
const SHOPEE_ACCOUNT_BROWSER_ORIGIN_URLS = String(
    process.env.SHOPEE_ACCOUNT_BROWSER_ORIGIN_URLS
    || 'https://shopee.vn/api/v4/account/basic/check_account_exist,https://shopee.vn/'
).split(',').map(url => url.trim()).filter(Boolean);
const DEFAULT_CSRF_TOKEN = process.env.SHOPEE_DEFAULT_CSRF || 'QcJZX1z2SQYBjUMNitz4zws7Lph6kE6l';
const TELEGRAM_BOT_USERNAME = normalizeTelegramBotUsername(
    process.env.TELEGRAM_BOT_USERNAME
    || process.env.BOT_USERNAME
    || process.env.TELEGRAM_USERNAME
    || process.env.TELEGRAM_BOT_NAME
    || ''
);
const TELEGRAM_BOT_TOKEN = String(
    process.env.TELEGRAM_BOT_TOKEN
    || process.env.BOT_TOKEN
    || process.env.WEBCHECK_BOT_TOKEN
    || process.env.INTERNAL_BOT_API_TOKEN
    || ''
).trim();
const BOT_API_TOKENS = [
    process.env.BOT_API_TOKEN,
    process.env.INTERNAL_BOT_API_TOKEN,
    process.env.WEBCHECK_BOT_API_TOKEN,
    TELEGRAM_BOT_TOKEN
]
    .map(value => String(value || '').trim())
    .filter(Boolean);
const TELEGRAM_AUTH_MAX_AGE_SECONDS = Number(process.env.TELEGRAM_AUTH_MAX_AGE_SECONDS || 86400);
const TELEGRAM_VALIDATE_BOT_TOKEN = String(process.env.TELEGRAM_VALIDATE_BOT_TOKEN || 'true').toLowerCase() !== 'false';
const TELEGRAM_SESSION_MAX_AGE_DAYS = Number(process.env.TELEGRAM_SESSION_MAX_AGE_DAYS || 0);
const TELEGRAM_SESSION_TOUCH_INTERVAL_MS = Number(process.env.TELEGRAM_SESSION_TOUCH_INTERVAL_MS || 15 * 60 * 1000);
const TELEGRAM_AVATAR_REFRESH_INTERVAL_MS = Number(process.env.TELEGRAM_AVATAR_REFRESH_INTERVAL_MS || 0);
const TELEGRAM_AVATAR_MAX_BYTES = Number(process.env.TELEGRAM_AVATAR_MAX_BYTES || 8 * 1024 * 1024);
const ALLOW_LOCAL_TELEGRAM_LOGIN = String(process.env.ALLOW_LOCAL_TELEGRAM_LOGIN || 'false').toLowerCase() === 'true';
const MONGO_URI = String(process.env.MONGO_URI || '').trim();
const SUPABASE_URL = String(process.env.SUPABASE_URL || '').trim();
const SUPABASE_KEY = String(process.env.SUPABASE_KEY || '').trim();
const MONGO_SERVER_SELECTION_TIMEOUT_MS = Number(process.env.MONGO_SERVER_SELECTION_TIMEOUT_MS || 12000);
const MONGO_CONNECT_TIMEOUT_MS = Number(process.env.MONGO_CONNECT_TIMEOUT_MS || 12000);
const MONGO_SRV_DOH_FALLBACK = String(process.env.MONGO_SRV_DOH_FALLBACK || 'true').toLowerCase() !== 'false';
const MONGO_FORCE_DOH_SRV_FALLBACK = String(process.env.MONGO_FORCE_DOH_SRV_FALLBACK || 'false').toLowerCase() === 'true';
const BOT_DATABASE_NAME = process.env.BOT_DATABASE_NAME || 'shop_database';
const SHOPEE_SESSION_DB_NAME = String(process.env.SHOPEE_SESSION_DB_NAME || '').trim();
const SYSTEM_PROXY_AUTO_IMPORT = String(process.env.SYSTEM_PROXY_AUTO_IMPORT ?? 'true').toLowerCase() !== 'false';
const SYSTEM_PROXY_PROTOCOL = String(process.env.SYSTEM_PROXY_PROTOCOL || 'http').trim().toLowerCase() || 'http';
const SHOPEE_ACCOUNT_CHECK_API = 'https://shopee.vn/api/v4/account/basic/check_account_exist';
const SHOPEE_LOGIN_METHODS_API = 'https://shopee.vn/api/v4/account/get_user_login_methods';
const SHOPEE_MALL_BASE = 'https://mall.shopee.vn';
const SHOPEE_CART_ADD_API = 'https://shopee.vn/api/v4/cart/add_to_cart';
const SHOPEE_ORDER_CANCEL_API = 'https://shopee.vn/api/v4/order/buyer_cancel_order/';
const SHOPEE_SHARING_API = `${SHOPEE_MALL_BASE}/api/v4/generic_sharing/get_sharing_link_for_non_affiliate`;
const SHOPEE_ADDRESS_AUTOFILL_API = `${SHOPEE_MALL_BASE}/api/v4/account/address/autofill`;
const SHOPEE_ADDRESS_GEOCODE_API = `${SHOPEE_MALL_BASE}/api/v4/geo/geocode_v2`;
const SHOPEE_ADDRESS_CREATE_API = `${SHOPEE_MALL_BASE}/api/v4/account/address/create_user_address`;
const SHOPEE_ADDRESS_LIST_API = `${SHOPEE_MALL_BASE}/api/v4/account/address/get_user_address_list`;
const SHOPEE_ADDRESS_DELETE_API = `${SHOPEE_MALL_BASE}/api/v4/account/address/delete_user_address`;
const SHOPEE_ORDER_CANCEL_REASON_CODE = Math.max(1, Number(
    process.env.SHOPEE_ORDER_CANCEL_REASON_CODE
    || process.env.SHOPEE_ORDER_CANCEL_REASON_ID
    || 9
) || 9);
const SHOPEE_ORDER_CANCEL_REASON_TEXT = process.env.SHOPEE_ORDER_CANCEL_REASON_TEXT || 'Muốn thay đổi địa chỉ giao hàng';
const SHOPEE_ORDER_CANCEL_DIRECT_TIMEOUT = Math.max(3000, Number(process.env.SHOPEE_ORDER_CANCEL_DIRECT_TIMEOUT || 7000) || 7000);
const SHOPEE_ORDER_CANCEL_BROWSER_TIMEOUT = Math.max(8000, Number(process.env.SHOPEE_ORDER_CANCEL_BROWSER_TIMEOUT || 18000) || 18000);
const SHOPEE_ORDER_CANCEL_TOTAL_TIMEOUT = Math.max(10000, Number(process.env.SHOPEE_ORDER_CANCEL_TOTAL_TIMEOUT || 26000) || 26000);
const SHOPEE_ORDER_CANCEL_NAV_TIMEOUT = Math.max(3000, Number(process.env.SHOPEE_ORDER_CANCEL_NAV_TIMEOUT || 6000) || 6000);
const SHOPEE_ORDER_CANCEL_HYDRATE_ATTEMPTS = Math.max(1, Math.min(2, Number(process.env.SHOPEE_ORDER_CANCEL_HYDRATE_ATTEMPTS || 2) || 2));
const SHOPEE_ADDRESS_DEFAULT_LAT = 21.026140213012695;
const SHOPEE_ADDRESS_DEFAULT_LNG = 105.84101104736328;
const ADDRESS_KIT_BASE_URL = String(process.env.ADDRESS_KIT_BASE_URL || 'https://production.cas.so/address-kit').replace(/\/+$/, '');
const ADDRESS_KIT_EFFECTIVE_DATE = String(process.env.ADDRESS_KIT_EFFECTIVE_DATE || 'latest').trim() || 'latest';
const ADDRESS_KIT_TIMEOUT_MS = Number(process.env.ADDRESS_KIT_TIMEOUT_MS || 12000);
let addressKitCommunesPromise = null;
const addressKitNormalizeCache = new Map();
const EMAIL_LOGIN_METHOD_IDS = new Set([4, 12]);
const EMAIL_CHANGE_STATE_TTL_MS = Number(process.env.EMAIL_CHANGE_STATE_TTL_MS || 10 * 60 * 1000);
let telegramBotIdentityCache = {
    token: '',
    username: '',
    error: '',
    checkedAt: 0
};

function parseIdList(value) {
    return String(value || '')
        .split(',')
        .map(item => item.trim())
        .filter(Boolean);
}

function normalizeTelegramBotUsername(value) {
    let raw = String(value || '').trim();
    const linkMatch = raw.match(/(?:https?:\/\/)?(?:t\.me|telegram\.me)\/([a-zA-Z0-9_]{5,32})/i);
    if (linkMatch) raw = linkMatch[1];
    raw = raw.replace(/^@+/, '').split(/[/?#\s]/)[0] || '';
    return raw;
}

function fileExists(filePath) {
    try {
        return Boolean(filePath) && fs.existsSync(filePath);
    } catch (error) {
        return false;
    }
}

function isServerlessRuntime() {
    return Boolean(
        process.env.VERCEL
        || process.env.AWS_LAMBDA_FUNCTION_NAME
        || process.env.AWS_EXECUTION_ENV
        || process.env.NETLIFY
        || process.env.SHOPEE_FORCE_SERVERLESS_CHROMIUM === 'true'
    );
}

function compactBrowserLaunchError(error) {
    const message = String(error?.message || error || '');
    if (/Executable doesn't exist|Please run the following command|playwright install|browserType\.launch/i.test(message)) {
        return 'browser_missing_executable: thiếu Chromium executable trên server. Kiểm tra /api/health?chromium=1 và redeploy Vercel sau khi dependencies đã được cài.';
    }
    return message
        .split('\n')[0]
        .replace(/\b(SPC_ST|SPC_F|SPC_EC|SPC_U|csrftoken)=([^;\s]+)/gi, '$1=***')
        .replace(/:\/\/([^:@/\s]+):([^@/\s]+)@/g, '://***:***@')
        .slice(0, 240) || 'browser_launch_failed';
}

async function getServerlessChromium() {
    if (serverlessChromiumLoaded) return serverlessChromium;
    if (!serverlessChromiumLoadPromise) {
        serverlessChromiumLoadPromise = (async () => {
            try {
                let chromiumModule;
                try {
                    chromiumModule = require('@sparticuz/chromium');
                } catch (requireError) {
                    // Some Vercel builds resolve @sparticuz/chromium to ESM.
                    // Dynamic import works for both ESM and CJS package shapes.
                    chromiumModule = await import('@sparticuz/chromium');
                }
                serverlessChromium = chromiumModule.default || chromiumModule;
                serverlessChromiumError = '';
            } catch (error) {
                serverlessChromium = null;
                serverlessChromiumError = error.message || String(error);
            } finally {
                serverlessChromiumLoaded = true;
            }
            return serverlessChromium;
        })();
    }
    return serverlessChromiumLoadPromise;
}

async function resolveServerlessChromiumExecutablePath() {
    const chromium = await getServerlessChromium();
    if (!chromium?.executablePath) return '';
    try {
        if (typeof chromium.setGraphicsMode === 'function') {
            const maybePromise = chromium.setGraphicsMode(false);
            if (maybePromise && typeof maybePromise.catch === 'function') {
                await maybePromise.catch(() => {});
            }
        } else if ('graphicsMode' in chromium) {
            chromium.graphicsMode = false;
        }
        const serverlessPath = await chromium.executablePath();
        if (fileExists(serverlessPath)) return serverlessPath;
        chromiumExecutablePathCache.error = serverlessPath
            ? `@sparticuz/chromium trả path không tồn tại: ${serverlessPath}`
            : '@sparticuz/chromium không trả executablePath';
    } catch (error) {
        chromiumExecutablePathCache.error = error.message || String(error);
    }
    return '';
}

async function resolveChromiumExecutablePath(options = {}) {
    const preferServerless = options.preferServerless ?? isServerlessRuntime();
    const maxCacheAgeMs = Number(options.maxCacheAgeMs || 5 * 60 * 1000);
    if (
        chromiumExecutablePathCache.checkedAt
        && Date.now() - chromiumExecutablePathCache.checkedAt < maxCacheAgeMs
        && chromiumExecutablePathCache.path
        && fileExists(chromiumExecutablePathCache.path)
    ) {
        return chromiumExecutablePathCache.path;
    }

    chromiumExecutablePathCache = {
        path: '',
        error: '',
        checkedAt: Date.now()
    };

    const explicitPath = process.env.SHOPEE_CHROME_PATH
        || process.env.CHROME_PATH
        || process.env.PLAYWRIGHT_CHROMIUM_EXECUTABLE_PATH
        || process.env.GOOGLE_CHROME_BIN
        || '';
    if (fileExists(explicitPath)) {
        chromiumExecutablePathCache.path = explicitPath;
        return explicitPath;
    }

    if (preferServerless) {
        const serverlessPath = await resolveServerlessChromiumExecutablePath();
        if (serverlessPath) {
            chromiumExecutablePathCache.path = serverlessPath;
            return serverlessPath;
        }
    }

    const pf = process.env.ProgramFiles || 'C:\\Program Files';
    const pfx86 = process.env['ProgramFiles(x86)'] || 'C:\\Program Files (x86)';
    const localAppData = process.env.LOCALAPPDATA || '';
    const commonPaths = [
        path.join(pf, 'Google', 'Chrome', 'Application', 'chrome.exe'),
        path.join(pfx86, 'Google', 'Chrome', 'Application', 'chrome.exe'),
        localAppData ? path.join(localAppData, 'Google', 'Chrome', 'Application', 'chrome.exe') : '',
        path.join(pf, 'Microsoft', 'Edge', 'Application', 'msedge.exe'),
        path.join(pfx86, 'Microsoft', 'Edge', 'Application', 'msedge.exe'),
        localAppData ? path.join(localAppData, 'Microsoft', 'Edge', 'Application', 'msedge.exe') : '',
        '/usr/bin/google-chrome-stable',
        '/usr/bin/google-chrome',
        '/usr/bin/chromium',
        '/usr/bin/chromium-browser',
        '/Applications/Google Chrome.app/Contents/MacOS/Google Chrome'
    ].filter(Boolean);
    for (const candidate of commonPaths) {
        if (fileExists(candidate)) {
            chromiumExecutablePathCache.path = candidate;
            return candidate;
        }
    }

    try {
        const bundledPath = playwright?.chromium?.executablePath?.();
        if (fileExists(bundledPath)) {
            chromiumExecutablePathCache.path = bundledPath;
            return bundledPath;
        }
    } catch (error) {
        chromiumExecutablePathCache.error = error.message || String(error);
    }

    if (!preferServerless) {
        const serverlessPath = await resolveServerlessChromiumExecutablePath();
        if (serverlessPath) {
            chromiumExecutablePathCache.path = serverlessPath;
            return serverlessPath;
        }
    }

    return '';
}

async function hasUsableChromiumExecutable() {
    return Boolean(await resolveChromiumExecutablePath());
}

async function buildChromiumLaunchOptions(baseOptions = {}, proxyUrl = '') {
    const chromium = await getServerlessChromium();
    const executablePath = await resolveChromiumExecutablePath({ preferServerless: isServerlessRuntime() });
    const useServerlessChromiumArgs = Boolean(
        chromium
        && (
            isServerlessRuntime()
            || process.env.SHOPEE_FORCE_SERVERLESS_CHROMIUM === 'true'
            || /\/tmp\/|chromium/i.test(executablePath || '')
        )
    );
    const args = [
        ...(useServerlessChromiumArgs && Array.isArray(chromium?.args) ? chromium.args : []),
        ...(Array.isArray(baseOptions.args) ? baseOptions.args : []),
        ...(String(process.env.SHOPEE_CHROME_NO_SANDBOX || '').toLowerCase() === 'true'
            ? ['--no-sandbox', '--disable-setuid-sandbox', '--disable-dev-shm-usage']
            : [])
    ];
    const uniqueArgs = [...new Set(args.filter(Boolean))];
    const options = {
        ...baseOptions,
        headless: isServerlessRuntime() ? (chromium?.headless ?? true) : baseOptions.headless !== false,
        args: uniqueArgs
    };
    if (executablePath) options.executablePath = executablePath;
    if (proxyUrl) options.proxy = { server: proxyUrl };
    return options;
}

const BOT_ADMIN_IDS = parseIdList(process.env.BOT_ADMIN_IDS || process.env.ADMIN_IDS || process.env.ADMIN_ID || '');

// ================= MONGODB CONFIG =================
let cachedDb = null;
let mongoConnectPromise = null;
let mongoFallbackUri = '';
let mongoConnectionMode = MONGO_URI.startsWith('mongodb+srv://') ? 'srv' : 'direct';
let dedupeWorkerStarted = false;
const dedupeInFlight = new Map();

function diagnoseMongoError(error) {
    const rawMessage = String(error?.message || error || '');
    const message = rawMessage
        .replace(/mongodb(?:\+srv)?:\/\/[^@\s]+@/gi, 'mongodb://***@')
        .replace(/([?&](?:password|pass|pwd)=)[^&\s]+/gi, '$1***')
        .slice(0, 1000);
    const normalized = message.toLowerCase();

    let code = 'MONGODB_UNAVAILABLE';
    if (!MONGO_URI && !(SUPABASE_URL && SUPABASE_KEY)) code = 'MONGODB_URI_MISSING';
    else if (/authentication failed|bad auth|auth failed|unauthorized/.test(normalized)) code = 'MONGODB_AUTH_FAILED';
    else if (/not authorized to access|ip access list|whitelist|not allowed/.test(normalized)) code = 'MONGODB_IP_NOT_ALLOWED';
    else if (/querysrv|enotfound|eai_again|dns|srv/.test(normalized)) code = 'MONGODB_DNS_ERROR';
    else if (/timed out|timeout|server selection/.test(normalized)) code = 'MONGODB_TIMEOUT';
    else if (/invalid connection string|uri malformed|scheme/.test(normalized)) code = 'MONGODB_URI_INVALID';

    return { code, message };
}

async function queryDnsOverHttps(name, type) {
    const providers = [
        'https://cloudflare-dns.com/dns-query',
        'https://dns.google/resolve'
    ];
    let lastError = null;

    for (const url of providers) {
        try {
            const response = await axios.get(url, {
                params: { name, type },
                headers: { Accept: 'application/dns-json' },
                timeout: 10000
            });
            if (Number(response.data?.Status || 0) !== 0) {
                throw new Error(`DNS over HTTPS status ${response.data?.Status}`);
            }
            return Array.isArray(response.data?.Answer) ? response.data.Answer : [];
        } catch (error) {
            lastError = error;
        }
    }

    throw lastError || new Error(`Không phân giải được DNS ${type} cho ${name}`);
}

function cleanDnsTxtValue(value) {
    return String(value || '')
        .replace(/^"+|"+$/g, '')
        .replace(/"\s*"/g, '')
        .replace(/\\"/g, '"')
        .trim();
}

async function buildMongoDirectUriFromSrv(uri) {
    const match = String(uri || '').match(/^mongodb\+srv:\/\/([^@]+)@([^/?]+)(\/[^?]*)?(?:\?(.*))?$/i);
    if (!match) throw new Error('MONGO_URI mongodb+srv không hợp lệ');

    const [, credentials, hostname, pathname = '/', originalQuery = ''] = match;
    const [srvAnswers, txtAnswers] = await Promise.all([
        queryDnsOverHttps(`_mongodb._tcp.${hostname}`, 'SRV'),
        queryDnsOverHttps(hostname, 'TXT').catch(() => [])
    ]);
    const servers = srvAnswers
        .filter(answer => Number(answer?.type) === 33)
        .map(answer => String(answer?.data || '').trim().split(/\s+/))
        .filter(parts => parts.length >= 4)
        .map(parts => `${parts[3].replace(/\.$/, '')}:${parts[2]}`);
    if (!servers.length) throw new Error(`Không tìm thấy MongoDB SRV cho ${hostname}`);

    const options = new URLSearchParams();
    for (const answer of txtAnswers.filter(item => Number(item?.type) === 16)) {
        const txt = cleanDnsTxtValue(answer?.data);
        for (const [key, value] of new URLSearchParams(txt)) options.set(key, value);
    }
    for (const [key, value] of new URLSearchParams(originalQuery)) options.set(key, value);
    if (!options.has('tls') && !options.has('ssl')) options.set('tls', 'true');

    return `mongodb://${credentials}@${servers.join(',')}${pathname || '/'}?${options.toString()}`;
}

async function connectMongoUri(uri) {
    return mongoose.connect(uri, {
        serverSelectionTimeoutMS: MONGO_SERVER_SELECTION_TIMEOUT_MS,
        connectTimeoutMS: MONGO_CONNECT_TIMEOUT_MS
    });
}

async function connectToDatabase() {
    if (cachedDb && mongoose.connection.readyState === 1) return cachedDb;
    if (mongoConnectPromise) return mongoConnectPromise;

    // Supabase mode: kết nối qua adapter
    if (!MONGO_URI) {
        if (SUPABASE_URL && SUPABASE_KEY) {
            if (mongoose.connection.readyState === 1) return cachedDb || { provider: 'supabase' };
            mongoConnectPromise = mongoose.connect('supabase')
                .then(result => {
                    cachedDb = result;
                    return result;
                })
                .catch(error => {
                    cachedDb = null;
                    throw error;
                })
                .finally(() => { mongoConnectPromise = null; });
            return mongoConnectPromise;
        }
        throw new Error('Thiếu biến môi trường MONGO_URI hoặc SUPABASE_URL');
    }

    // MongoDB mode (giữ nguyên)
    cachedDb = null;
    mongoConnectPromise = (async () => {
        let connectionUri = mongoFallbackUri || MONGO_URI;
        if (!mongoFallbackUri && MONGO_FORCE_DOH_SRV_FALLBACK && MONGO_URI.startsWith('mongodb+srv://')) {
            mongoFallbackUri = await buildMongoDirectUriFromSrv(MONGO_URI);
            mongoConnectionMode = 'srv-doh-fallback';
            connectionUri = mongoFallbackUri;
        }

        try {
            return await connectMongoUri(connectionUri);
        } catch (error) {
            const diagnosis = diagnoseMongoError(error);
            const canFallback = MONGO_SRV_DOH_FALLBACK
                && !mongoFallbackUri
                && MONGO_URI.startsWith('mongodb+srv://')
                && diagnosis.code === 'MONGODB_DNS_ERROR';
            if (!canFallback) throw error;

            mongoFallbackUri = await buildMongoDirectUriFromSrv(MONGO_URI);
            mongoConnectionMode = 'srv-doh-fallback';
            console.warn('MongoDB SRV DNS bị chặn; đang dùng DNS over HTTPS fallback.');
            return connectMongoUri(mongoFallbackUri);
        }
    })().then(client => {
        cachedDb = client;
        return client;
    }).catch(error => {
        cachedDb = null;
        throw error;
    }).finally(() => {
        mongoConnectPromise = null;
    });

    return mongoConnectPromise;
}

mongoose.connection.on('disconnected', () => {
    cachedDb = null;
});

function canSkipDatabaseMiddleware(req) {
    return !req.path.startsWith('/api/')
        || req.path.startsWith('/api/health')
        || req.path === '/api/auth/config'
        || req.path.startsWith('/api/shopee/email/add')
        || req.path.startsWith('/api/shopee/address/add')
        || req.path.startsWith('/api/shopee/cart/add');
}

app.use(async (req, res, next) => {
    if (canSkipDatabaseMiddleware(req)) return next();

    try {
        await connectToDatabase();
        startDeduplicationWorker();
        ensureSystemProxiesImported().catch(() => {});
        next();
    } catch (error) {
        const diagnosis = diagnoseMongoError(error);
        console.error('Database connection error:', diagnosis.code, diagnosis.message);
        res.status(503).json({
            success: false,
            error: 'Lỗi kết nối cơ sở dữ liệu',
            code: diagnosis.code
        });
    }
});

app.get('/api/health', async (req, res) => {
    res.set('Cache-Control', 'no-store');
    const includeChromium = parseBoolean(req.query?.chromium, false);
    const includeDatabase = parseBoolean(req.query?.database, false);
    const chromiumPath = includeChromium ? await resolveChromiumExecutablePath({ maxCacheAgeMs: 0 }) : '';
    const chromiumPackage = Boolean(await getServerlessChromium());
    let database = null;
    if (includeDatabase) {
        try {
            if (SUPABASE_URL && SUPABASE_KEY) {
                database = {
                    ok: true,
                    provider: 'supabase',
                    url: SUPABASE_URL
                };
            } else {
                await connectToDatabase();
                await mongoose.connection.db.admin().ping();
                database = {
                    ok: true,
                    state: mongoose.connection.readyState,
                    name: mongoose.connection.name || '',
                    mode: mongoConnectionMode
                };
            }
        } catch (error) {
            database = { ok: false, ...diagnoseMongoError(error) };
        }
    }

    const response = {
        success: true,
        ok: true,
        playwright: Boolean(playwright),
        chromium_package: chromiumPackage,
        serverless: isServerlessRuntime(),
        ...(includeDatabase ? { database } : {}),
        ...(includeChromium ? {
            chromium_executable: chromiumPath,
            chromium_executable_exists: Boolean(chromiumPath && fileExists(chromiumPath)),
            chromium_error: chromiumExecutablePathCache.error || serverlessChromiumError || ''
        } : {})
    };
    if (includeDatabase && !database?.ok) {
        response.success = false;
        response.ok = false;
        return res.status(503).json(response);
    }
    res.json(response);
});

const accountSchema = new mongoose.Schema({
    telegramId: String,
    telegramUser: Object,
    rawInput: String,
    username: String,
    phoneHint: String,
    loginMethod: String,
    accountInfo: Object,
    cookie: String,
    proxy: String,
    proxySource: String,
    proxyAssignedAt: Date,
    productInspectPrimary: { type: Boolean, default: false },
    productInspectDisabled: { type: Boolean, default: false },
    productInspectDisabledAt: Date,
    productInspectStatus: String,
    productInspectLastUsedAt: Date,
    emailChangeStatus: String,
    emailChangeLastAt: Date,
    emailChangeLastEmail: String,
    emailAdditionStatus: String,
    emailAdditionMessage: String,
    emailAdditionLastAt: Date,
    emailAdditionLastEmail: String,
    addressAdditionStatus: String,
    addressAdditionMessage: String,
    addressAdditionLastAt: Date,
    cartAdditionStatus: String,
    cartAdditionMessage: String,
    cartAdditionLastAt: Date,
    status: { type: String, default: 'Chưa check' },
    ordersSummary: Array,
    lastChecked: Date
});
accountSchema.index({ telegramId: 1, username: 1 });
accountSchema.index({ telegramId: 1, lastChecked: -1 });
const Account = mongoose.models.Account || mongoose.model('Account', accountSchema);

const systemProxySchema = new mongoose.Schema({
    key: { type: String, required: true, unique: true },
    sourceId: String,
    protocol: { type: String, default: 'http' },
    host: { type: String, required: true },
    port: { type: Number, required: true },
    username: String,
    password: String,
    formattedProxy: String,
    isActive: { type: Boolean, default: true },
    importedAt: Date,
    sourceCreatedAt: Date,
    sourceUpdatedAt: Date,
    lastUsedAt: Date,
    useCount: { type: Number, default: 0 },
    lastError: String
}, { timestamps: true, collection: 'system_proxies' });
systemProxySchema.index({ isActive: 1, lastUsedAt: 1, useCount: 1 });
const SystemProxy = mongoose.models.SystemProxy || mongoose.model('SystemProxy', systemProxySchema);

function parseMongoDbName(uri) {
    try {
        const parsed = new URL(String(uri || ''));
        return decodeURIComponent(parsed.pathname || '').replace(/^\/+/, '').split('?')[0];
    } catch (error) {
        const match = String(uri || '').match(/mongodb(?:\+srv)?:\/\/[^/]+\/([^?]+)/i);
        return match ? decodeURIComponent(match[1]) : '';
    }
}

function uniqueNonEmpty(values) {
    const out = [];
    for (const value of values) {
        const name = String(value || '').trim();
        if (name && !out.includes(name)) out.push(name);
    }
    return out;
}

const systemProxyImportState = {
    done: false,
    checkedAt: 0,
    filePath: '',
    imported: 0,
    total: 0,
    error: ''
};
let systemProxyImportPromise = null;
const carrierTrackingProxyState = {
    formattedProxy: '',
    proxyId: '',
    uses: 0,
    retryAfter: 0
};
let carrierTrackingProxyLock = Promise.resolve();

function normalizeProxyProtocol(value) {
    const protocol = String(value || SYSTEM_PROXY_PROTOCOL || 'http').trim().toLowerCase().replace(/:$/, '');
    return ['http', 'https', 'socks4', 'socks5'].includes(protocol) ? protocol : 'http';
}

function buildProxyUrlFromParts({ protocol = 'http', host, port, username = '', password = '' }) {
    const cleanProtocol = normalizeProxyProtocol(protocol);
    const cleanHost = String(host || '').trim();
    const cleanPort = Number(port);
    if (!cleanHost || !Number.isInteger(cleanPort) || cleanPort <= 0) return '';
    const cleanUsername = String(username || '').trim();
    const cleanPassword = String(password || '').trim();
    const auth = cleanUsername
        ? `${encodeURIComponent(cleanUsername)}:${encodeURIComponent(cleanPassword)}@`
        : '';
    return `${cleanProtocol}://${auth}${cleanHost}:${cleanPort}`;
}

function normalizeSystemProxyRecord(record = {}) {
    const host = String(record.host || '').trim();
    const port = Number(record.port);
    if (!host || !Number.isInteger(port) || port <= 0 || port > 65535) return null;

    const protocol = normalizeProxyProtocol(record.protocol);
    const username = String(record.username || '').trim();
    const password = String(record.password || '').trim();
    const identity = [protocol, host.toLowerCase(), port, username, password].join('|');
    const key = crypto.createHash('sha1').update(identity).digest('hex');
    const formattedProxy = buildProxyUrlFromParts({ protocol, host, port, username, password });
    if (!formattedProxy) return null;

    const parseDate = value => {
        const time = new Date(value || 0).getTime();
        return Number.isFinite(time) && time > 0 ? new Date(time) : undefined;
    };

    return {
        key,
        sourceId: String(record.sourceId || record.id || '').trim(),
        protocol,
        host,
        port,
        username,
        password,
        formattedProxy,
        isActive: record.isActive === undefined ? true : parseBoolean(record.isActive, true),
        sourceCreatedAt: parseDate(record.createdAt),
        sourceUpdatedAt: parseDate(record.updatedAt)
    };
}

function parseSystemProxyUrl(value) {
    const raw = String(value || '').trim();
    if (!raw) return null;
    try {
        const parsed = new URL(/^[a-z][a-z0-9+.-]*:\/\//i.test(raw) ? raw : `${SYSTEM_PROXY_PROTOCOL}://${raw}`);
        return normalizeSystemProxyRecord({
            protocol: parsed.protocol.replace(':', ''),
            host: parsed.hostname,
            port: parsed.port,
            username: decodeURIComponent(parsed.username || ''),
            password: decodeURIComponent(parsed.password || '')
        });
    } catch (error) {
        return null;
    }
}

function parseSystemProxyDumpLine(line) {
    const trimmed = String(line || '').trim();
    if (!trimmed || /^Table:|^Rows:|^id\s+host\s+port/i.test(trimmed)) return null;

    const urlRecord = /^(https?|socks[45]):\/\//i.test(trimmed) ? parseSystemProxyUrl(trimmed) : null;
    if (urlRecord) return urlRecord;

    const parts = trimmed.includes('\t')
        ? trimmed.split(/\t+/).map(part => part.trim())
        : trimmed.split(/\s+/).map(part => part.trim());

    if (parts.length >= 5 && /^\d+$/.test(parts[0]) && /^\d+$/.test(parts[2])) {
        return normalizeSystemProxyRecord({
            sourceId: parts[0],
            host: parts[1],
            port: parts[2],
            username: parts[3],
            password: parts[4],
            isActive: parts[5],
            createdAt: parts[6],
            updatedAt: parts[7],
            protocol: SYSTEM_PROXY_PROTOCOL
        });
    }

    if (/^[^:\s]+:\d+(:[^:\s|]+:[^:\s|]+)?$/i.test(trimmed)) {
        const proxyParts = trimmed.split(':');
        return normalizeSystemProxyRecord({
            host: proxyParts[0],
            port: proxyParts[1],
            username: proxyParts[2] || '',
            password: proxyParts[3] || '',
            protocol: SYSTEM_PROXY_PROTOCOL
        });
    }

    return null;
}

function parseSystemProxyDump(text) {
    const records = [];
    const seen = new Set();
    for (const line of String(text || '').split(/\r?\n/)) {
        const record = parseSystemProxyDumpLine(line);
        if (!record || seen.has(record.key)) continue;
        seen.add(record.key);
        records.push(record);
    }
    return records;
}

function getSystemProxyImportFileCandidates() {
    return uniqueNonEmpty([
        process.env.SYSTEM_PROXY_IMPORT_FILE,
        process.env.SYSTEM_PROXY_FILE,
        path.join(process.cwd(), 'public.SystemProxy.txt'),
        path.join(process.cwd(), '..', 'public.SystemProxy.txt')
    ]);
}

async function importSystemProxiesFromFile({ force = false } = {}) {
    if (!SYSTEM_PROXY_AUTO_IMPORT && !force) {
        return { skipped: true, reason: 'SYSTEM_PROXY_AUTO_IMPORT=false' };
    }
    if (!force && systemProxyImportState.done) return { ...systemProxyImportState, skipped: true };
    if (!force && systemProxyImportPromise) return systemProxyImportPromise;

    systemProxyImportPromise = (async () => {
        systemProxyImportState.checkedAt = Date.now();
        systemProxyImportState.error = '';

        const filePath = getSystemProxyImportFileCandidates().find(candidate => {
            try {
                return candidate && fs.existsSync(candidate) && fs.statSync(candidate).isFile();
            } catch (error) {
                return false;
            }
        });

        if (!filePath) {
            systemProxyImportState.done = true;
            systemProxyImportState.filePath = '';
            systemProxyImportState.imported = 0;
            systemProxyImportState.total = 0;
            return { ...systemProxyImportState, skipped: true, reason: 'proxy_file_not_found' };
        }

        const records = parseSystemProxyDump(fs.readFileSync(filePath, 'utf8'));
        systemProxyImportState.filePath = filePath;
        systemProxyImportState.total = records.length;
        if (!records.length) {
            systemProxyImportState.done = true;
            return { ...systemProxyImportState, skipped: true, reason: 'proxy_file_empty' };
        }

        const now = new Date();
        const result = await SystemProxy.bulkWrite(records.map(record => ({
            updateOne: {
                filter: { key: record.key },
                update: {
                    $set: {
                        sourceId: record.sourceId,
                        protocol: record.protocol,
                        host: record.host,
                        port: record.port,
                        username: record.username,
                        password: record.password,
                        formattedProxy: record.formattedProxy,
                        isActive: record.isActive,
                        importedAt: now,
                        sourceCreatedAt: record.sourceCreatedAt,
                        sourceUpdatedAt: record.sourceUpdatedAt
                    },
                    $setOnInsert: {
                        useCount: 0,
                        lastUsedAt: null
                    }
                },
                upsert: true
            }
        })), { ordered: false });

        systemProxyImportState.done = true;
        systemProxyImportState.imported = Number(result.upsertedCount || 0) + Number(result.modifiedCount || 0);
        return { ...systemProxyImportState };
    })().catch(error => {
        systemProxyImportState.done = false;
        systemProxyImportState.error = error.message || String(error);
        return { ...systemProxyImportState, error: systemProxyImportState.error };
    }).finally(() => {
        systemProxyImportPromise = null;
    });

    return systemProxyImportPromise;
}

async function ensureSystemProxiesImported(options = {}) {
    try {
        return await importSystemProxiesFromFile(options);
    } catch (error) {
        return { error: error.message || String(error) };
    }
}

async function acquireSystemProxy(options = {}) {
    try {
        if (mongoose.connection.readyState !== 1) {
            await connectToDatabase();
        }
        await ensureSystemProxiesImported();

        const excludeProxy = String(options.excludeProxy || '').trim();
        const baseQuery = { isActive: true };
        const update = {
            $set: { lastUsedAt: new Date(), lastError: '' },
            $inc: { useCount: 1 }
        };
        const query = excludeProxy
            ? { ...baseQuery, formattedProxy: { $ne: excludeProxy } }
            : baseQuery;

        let proxyDoc = await SystemProxy.findOneAndUpdate(
            query,
            update,
            { sort: { lastUsedAt: 1, useCount: 1, _id: 1 }, new: true }
        );
        if (!proxyDoc && excludeProxy) {
            proxyDoc = await SystemProxy.findOneAndUpdate(
                baseQuery,
                update,
                { sort: { lastUsedAt: 1, useCount: 1, _id: 1 }, new: true }
            );
        }
        if (!proxyDoc) return null;

        const formattedProxy = proxyDoc.formattedProxy || buildProxyUrlFromParts(proxyDoc);
        if (formattedProxy && proxyDoc.formattedProxy !== formattedProxy) {
            proxyDoc.formattedProxy = formattedProxy;
            await proxyDoc.save().catch(() => {});
        }

        return {
            id: String(proxyDoc._id),
            key: proxyDoc.key,
            sourceId: proxyDoc.sourceId || '',
            formattedProxy,
            source: 'system'
        };
    } catch (error) {
        return null;
    }
}

function withCarrierTrackingProxyLock(task) {
    const run = carrierTrackingProxyLock.then(task, task);
    carrierTrackingProxyLock = run.catch(() => {});
    return run;
}

async function flushCarrierTrackingProxyUsageLocked() {
    if (!carrierTrackingProxyState.proxyId || carrierTrackingProxyState.uses <= 0) return;
    await SystemProxy.updateOne(
        { _id: carrierTrackingProxyState.proxyId },
        {
            $inc: { useCount: carrierTrackingProxyState.uses },
            $set: { lastUsedAt: new Date(), lastError: '' }
        }
    ).catch(() => {});
}

async function selectRandomCarrierTrackingProxyLocked() {
    try {
        if (mongoose.connection.readyState !== 1) {
            await connectToDatabase();
        }
        await ensureSystemProxiesImported();

        const docs = await SystemProxy.aggregate([
            { $match: { isActive: true } },
            { $sample: { size: 1 } }
        ]);
        const proxyDoc = docs[0];
        const formattedProxy = proxyDoc
            ? proxyDoc.formattedProxy || buildProxyUrlFromParts(proxyDoc)
            : '';

        carrierTrackingProxyState.formattedProxy = formattedProxy || '';
        carrierTrackingProxyState.proxyId = proxyDoc?._id ? String(proxyDoc._id) : '';
        carrierTrackingProxyState.uses = 0;
        carrierTrackingProxyState.retryAfter = formattedProxy ? 0 : Date.now() + 60000;

        if (formattedProxy && proxyDoc?.formattedProxy !== formattedProxy) {
            await SystemProxy.updateOne(
                { _id: proxyDoc._id },
                { $set: { formattedProxy } }
            ).catch(() => {});
        }
        return formattedProxy;
    } catch (error) {
        carrierTrackingProxyState.retryAfter = Date.now() + 60000;
        carrierTrackingProxyState.uses = 0;
        return carrierTrackingProxyState.formattedProxy;
    }
}

async function acquireCarrierTrackingProxy() {
    return withCarrierTrackingProxyLock(async () => {
        if (
            carrierTrackingProxyState.formattedProxy
            && carrierTrackingProxyState.uses < CARRIER_TRACKING_PROXY_ROTATE_EVERY
        ) {
            carrierTrackingProxyState.uses += 1;
            return carrierTrackingProxyState.formattedProxy;
        }

        if (carrierTrackingProxyState.formattedProxy) {
            await flushCarrierTrackingProxyUsageLocked();
            carrierTrackingProxyState.uses = 0;
        }
        if (Date.now() >= carrierTrackingProxyState.retryAfter) {
            await selectRandomCarrierTrackingProxyLocked();
        }

        if (carrierTrackingProxyState.formattedProxy) {
            carrierTrackingProxyState.uses += 1;
        }
        return carrierTrackingProxyState.formattedProxy;
    });
}

async function invalidateCarrierTrackingProxy(formattedProxy, error = null) {
    if (!formattedProxy) return;
    await withCarrierTrackingProxyLock(async () => {
        if (formattedProxy !== carrierTrackingProxyState.formattedProxy) return;
        await flushCarrierTrackingProxyUsageLocked();
        if (carrierTrackingProxyState.proxyId && error) {
            await SystemProxy.updateOne(
                { _id: carrierTrackingProxyState.proxyId },
                { $set: { lastError: String(error.message || error).slice(0, 500) } }
            ).catch(() => {});
        }
        carrierTrackingProxyState.formattedProxy = '';
        carrierTrackingProxyState.proxyId = '';
        carrierTrackingProxyState.uses = 0;
        carrierTrackingProxyState.retryAfter = 0;
    });
}

async function resolveActionProxy(proxyInput = '', proxyType = 'http', options = {}) {
    const formattedManualProxy = formatProxy(proxyInput, proxyType);
    if (formattedManualProxy) {
        return {
            formattedProxy: formattedManualProxy,
            proxySource: options.manualSource || 'manual',
            systemProxyId: ''
        };
    }

    const systemProxy = await acquireSystemProxy({ excludeProxy: options.excludeProxy || '' });
    if (!systemProxy?.formattedProxy) {
        return { formattedProxy: '', proxySource: '', systemProxyId: '' };
    }

    return {
        formattedProxy: systemProxy.formattedProxy,
        proxySource: 'system',
        systemProxyId: systemProxy.id || ''
    };
}

async function persistCandidateProxy(candidate, formattedProxy, proxySource = 'system') {
    if (!candidate?.accountId || !formattedProxy) return;
    try {
        const model = getShopeeSessionAccountModel(candidate.accountDbName);
        await model.updateOne(
            { _id: candidate.accountId },
            {
                $set: {
                    proxy: formattedProxy,
                    proxySource,
                    proxyAssignedAt: new Date()
                }
            }
        );
    } catch (error) {}
}

async function assignSystemProxyToAccount(account, options = {}) {
    if (!account) return { formattedProxy: '', proxySource: '' };
    const currentProxy = String(account.proxy || '').trim();
    const currentSource = String(account.proxySource || '').trim();
    const shouldRotate = options.rotate !== false && (!currentProxy || currentSource === 'system');

    if (!shouldRotate) {
        return {
            formattedProxy: currentProxy,
            proxySource: currentSource || (currentProxy ? 'account' : '')
        };
    }

    const systemProxy = await acquireSystemProxy({ excludeProxy: currentProxy });
    if (!systemProxy?.formattedProxy) {
        return {
            formattedProxy: currentProxy,
            proxySource: currentSource || (currentProxy ? 'account' : '')
        };
    }

    account.proxy = systemProxy.formattedProxy;
    account.proxySource = 'system';
    account.proxyAssignedAt = new Date();
    if (options.persist !== false && typeof account.save === 'function') {
        await account.save().catch(() => {});
    }
    return {
        formattedProxy: account.proxy,
        proxySource: 'system',
        systemProxyId: systemProxy.id || ''
    };
}

function getShopeeSessionAccountModel(dbName) {
    const name = String(dbName || '').trim();
    if (!name || name === parseMongoDbName(MONGO_URI)) return Account;
    const dbConnection = mongoose.connection.useDb(name, { useCache: true });
    return dbConnection.models.Account || dbConnection.model('Account', accountSchema, 'accounts');
}

function getShopeeSessionAccountModels() {
    const dbNames = uniqueNonEmpty([
        SHOPEE_SESSION_DB_NAME,
        parseMongoDbName(MONGO_URI),
        'shopee_web',
        BOT_DATABASE_NAME,
        'shop_database'
    ]);
    return dbNames.map(dbName => ({ dbName, model: getShopeeSessionAccountModel(dbName) }));
}

async function findSavedShopeeSessionAccount(query, sort = { productInspectLastUsedAt: -1, lastChecked: -1, _id: -1 }) {
    for (const entry of getShopeeSessionAccountModels()) {
        try {
            const account = await entry.model.findOne(query).sort(sort);
            if (account) return { ...entry, account };
        } catch (error) {}
    }
    return null;
}

async function findSavedShopeeSessionAccounts(query, sort = { productInspectLastUsedAt: -1, lastChecked: -1, _id: -1 }, limit = 20) {
    const out = [];
    const seen = new Set();
    for (const entry of getShopeeSessionAccountModels()) {
        try {
            const accounts = await entry.model.find(query).sort(sort).limit(limit);
            for (const account of accounts) {
                const key = String(account.cookie || account._id || '').replace(/\s+/g, ' ').trim();
                if (key && seen.has(key)) continue;
                if (key) seen.add(key);
                out.push({ ...entry, account });
                if (out.length >= limit) return out;
            }
        } catch (error) {}
    }
    return out;
}

const telegramUserSchema = new mongoose.Schema({
    telegramId: { type: String, unique: true, index: true },
    username: String,
    firstName: String,
    lastName: String,
    photoUrl: String,
    photoType: String,
    photoMimeType: String,
    photoFileId: String,
    photoUpdatedAt: Date,
    verified: Boolean,
    sessionTokenHash: { type: String, index: true },
    sessionCreatedAt: Date,
    lastSeen: Date,
    createdAt: { type: Date, default: Date.now }
});
const TelegramUser = mongoose.models.TelegramUser || mongoose.model('TelegramUser', telegramUserSchema);

const telegramSessionSchema = new mongoose.Schema({
    tokenHash: { type: String, unique: true, index: true },
    telegramId: { type: String, index: true },
    createdAt: { type: Date, default: Date.now },
    lastSeen: { type: Date, default: Date.now },
    expiresAt: { type: Date, index: { expires: 0 } },
    userAgent: String,
    ipAddress: String
});
telegramSessionSchema.index({ telegramId: 1, lastSeen: -1 });
const TelegramSession = mongoose.models.TelegramSession || mongoose.model('TelegramSession', telegramSessionSchema);

const telegramLoginCodeSchema = new mongoose.Schema({
    code: { type: String, unique: true, index: true },
    status: { type: String, default: 'pending', index: true },
    telegramId: String,
    username: String,
    firstName: String,
    lastName: String,
    sessionToken: String,
    updateId: Number,
    createdAt: { type: Date, default: Date.now },
    expiresAt: { type: Date, index: true },
    usedAt: Date
});
const TelegramLoginCode = mongoose.models.TelegramLoginCode || mongoose.model('TelegramLoginCode', telegramLoginCodeSchema);

const botStateSchema = new mongoose.Schema({
    key: { type: String, unique: true, index: true },
    value: Object,
    updatedAt: Date
});
const BotState = mongoose.models.BotState || mongoose.model('BotState', botStateSchema);

const shopeeAccountLookupCacheSchema = new mongoose.Schema({
    key: { type: String, unique: true, index: true },
    data: Object,
    partial: Boolean,
    updatedAt: { type: Date, default: Date.now },
    expiresAt: { type: Date, index: { expires: 0 } }
});
const ShopeeAccountLookupCache = mongoose.models.ShopeeAccountLookupCache
    || mongoose.model('ShopeeAccountLookupCache', shopeeAccountLookupCacheSchema);

const shopeeProductResultCacheSchema = new mongoose.Schema({
    key: { type: String, unique: true, index: true },
    product: Object,
    detailSource: String,
    candidate: Object,
    updatedAt: { type: Date, default: Date.now },
    expiresAt: { type: Date, index: { expires: 0 } }
});
const ShopeeProductResultCache = mongoose.models.ShopeeProductResultCache
    || mongoose.model('ShopeeProductResultCache', shopeeProductResultCacheSchema);

// ================= TELEGRAM AUTH =================
function hashSessionToken(token) {
    return crypto.createHash('sha256').update(String(token || ''), 'utf8').digest('hex');
}

function createSessionToken() {
    return crypto.randomBytes(32).toString('hex');
}

function getTelegramSessionExpiresAt(now = new Date()) {
    if (!Number.isFinite(TELEGRAM_SESSION_MAX_AGE_DAYS) || TELEGRAM_SESSION_MAX_AGE_DAYS <= 0) return null;
    return new Date(now.getTime() + TELEGRAM_SESSION_MAX_AGE_DAYS * 24 * 60 * 60 * 1000);
}

function getRequestIp(req) {
    return String(req?.headers?.['x-forwarded-for'] || req?.socket?.remoteAddress || '')
        .split(',')[0]
        .trim()
        .slice(0, 120);
}

async function createTelegramSession(telegramId, token, req = null) {
    const now = new Date();
    const expiresAt = getTelegramSessionExpiresAt(now);
    const update = {
        $set: {
            telegramId: String(telegramId),
            lastSeen: now,
            userAgent: String(req?.headers?.['user-agent'] || '').slice(0, 500),
            ipAddress: getRequestIp(req)
        },
        $setOnInsert: { createdAt: now }
    };
    if (expiresAt) update.$set.expiresAt = expiresAt;
    else update.$unset = { expiresAt: '' };

    return TelegramSession.findOneAndUpdate(
        { tokenHash: hashSessionToken(token) },
        update,
        { upsert: true, new: true }
    );
}

function telegramMediaMimeType(filePath = '', contentType = '') {
    const normalizedType = String(contentType || '').split(';')[0].trim().toLowerCase();
    if (/^(?:image|video)\/[a-z0-9.+-]+$/i.test(normalizedType)) return normalizedType;
    if (/\.mp4$/i.test(filePath)) return 'video/mp4';
    if (/\.webm$/i.test(filePath)) return 'video/webm';
    if (/\.mov$/i.test(filePath)) return 'video/quicktime';
    if (/\.png$/i.test(filePath)) return 'image/png';
    if (/\.webp$/i.test(filePath)) return 'image/webp';
    if (/\.gif$/i.test(filePath)) return 'image/gif';
    return 'image/jpeg';
}

async function getTelegramMediaData(fileId) {
    if (!TELEGRAM_BOT_TOKEN || !fileId) return { dataUrl: '', type: '', mimeType: '' };

    const fileResponse = await axios.get(`https://api.telegram.org/bot${TELEGRAM_BOT_TOKEN}/getFile`, {
        params: { file_id: fileId },
        timeout: 8000,
        validateStatus: () => true
    });
    const filePath = fileResponse.data?.result?.file_path || '';
    if (!fileResponse.data?.ok || !filePath) {
        throw new Error(fileResponse.data?.description || 'Không lấy được file avatar Telegram');
    }

    const mediaResponse = await axios.get(`https://api.telegram.org/file/bot${TELEGRAM_BOT_TOKEN}/${filePath}`, {
        responseType: 'arraybuffer',
        timeout: 12000,
        maxContentLength: TELEGRAM_AVATAR_MAX_BYTES,
        maxBodyLength: TELEGRAM_AVATAR_MAX_BYTES,
        validateStatus: status => status >= 200 && status < 300
    });
    const media = Buffer.from(mediaResponse.data || []);
    if (!media.length || media.length > TELEGRAM_AVATAR_MAX_BYTES) {
        throw new Error('Avatar Telegram quá lớn hoặc rỗng');
    }

    const mimeType = telegramMediaMimeType(filePath, mediaResponse.headers?.['content-type']);
    return {
        dataUrl: `data:${mimeType};base64,${media.toString('base64')}`,
        type: mimeType.startsWith('video/') ? 'video' : 'image',
        mimeType
    };
}

async function refreshTelegramUserProfile(user, options = {}) {
    if (!user?.telegramId || !TELEGRAM_BOT_TOKEN) return user;

    const now = new Date();
    const lastUpdated = user.photoUpdatedAt ? new Date(user.photoUpdatedAt).getTime() : 0;
    const force = Boolean(options.force);
    if (!force && lastUpdated && now.getTime() - lastUpdated < TELEGRAM_AVATAR_REFRESH_INTERVAL_MS) {
        return user;
    }

    try {
        const chatResponse = await axios.get(`https://api.telegram.org/bot${TELEGRAM_BOT_TOKEN}/getChat`, {
            params: { chat_id: user.telegramId },
            timeout: 8000,
            validateStatus: () => true
        });
        const chat = chatResponse.data?.ok ? chatResponse.data.result : null;

        let photoFileId = chat?.photo?.small_file_id || '';
        if (!photoFileId) {
            const photosResponse = await axios.get(`https://api.telegram.org/bot${TELEGRAM_BOT_TOKEN}/getUserProfilePhotos`, {
                params: { user_id: user.telegramId, offset: 0, limit: 1 },
                timeout: 8000,
                validateStatus: () => true
            });
            if (photosResponse.data?.ok) {
                const sizes = photosResponse.data?.result?.photos?.[0] || [];
                photoFileId = sizes[0]?.file_id || '';
            } else if (!chat) {
                throw new Error(photosResponse.data?.description || chatResponse.data?.description || 'Không đọc được hồ sơ Telegram');
            }
        }

        if (chat) {
            user.username = chat.username || user.username || '';
            user.firstName = chat.first_name || user.firstName || '';
            user.lastName = chat.last_name || user.lastName || '';
        }

        if (photoFileId && (photoFileId !== user.photoFileId || !user.photoUrl)) {
            const media = await getTelegramMediaData(photoFileId);
            user.photoUrl = media.dataUrl;
            user.photoType = media.type || 'image';
            user.photoMimeType = media.mimeType || '';
        } else if (!photoFileId) {
            user.photoUrl = '';
            user.photoType = '';
            user.photoMimeType = '';
        }
        user.photoFileId = photoFileId;
        user.photoUpdatedAt = now;
        await user.save();
    } catch (error) {
        // Keep the last known profile on transient Telegram API failures.
    }

    return user;
}

function createTelegramLoginCode() {
    return crypto.randomBytes(5).toString('hex').toUpperCase();
}

function isValidTelegramBotUsername(username) {
    return /^[a-zA-Z0-9_]{5,32}$/.test(String(username || ''));
}

async function getTelegramBotIdentity(forceRefresh = false) {
    if (!TELEGRAM_BOT_TOKEN) {
        return { username: '', error: 'Chưa cấu hình TELEGRAM_BOT_TOKEN hoặc BOT_TOKEN' };
    }

    const now = Date.now();
    if (
        !forceRefresh
        && telegramBotIdentityCache.token === TELEGRAM_BOT_TOKEN
        && telegramBotIdentityCache.checkedAt
        && now - telegramBotIdentityCache.checkedAt < 10 * 60 * 1000
    ) {
        return {
            username: telegramBotIdentityCache.username,
            error: telegramBotIdentityCache.error
        };
    }

    try {
        const response = await axios.get(`https://api.telegram.org/bot${TELEGRAM_BOT_TOKEN}/getMe`, {
            timeout: 6000,
            validateStatus: () => true
        });
        const username = normalizeTelegramBotUsername(response.data?.result?.username || '');
        const error = response.data?.ok && username
            ? ''
            : (response.data?.description || 'Không lấy được username bot từ Telegram getMe');
        telegramBotIdentityCache = {
            token: TELEGRAM_BOT_TOKEN,
            username,
            error,
            checkedAt: now
        };
        return { username, error };
    } catch (error) {
        const message = error.message || 'Không gọi được Telegram getMe';
        telegramBotIdentityCache = {
            token: TELEGRAM_BOT_TOKEN,
            username: '',
            error: message,
            checkedAt: now
        };
        return { username: '', error: message };
    }
}

async function getTelegramBotConfig() {
    if (!TELEGRAM_BOT_TOKEN) {
        return {
            botUsername: TELEGRAM_BOT_USERNAME,
            botConfigError: 'Chưa cấu hình TELEGRAM_BOT_TOKEN hoặc BOT_TOKEN',
            botUsernameValid: isValidTelegramBotUsername(TELEGRAM_BOT_USERNAME),
            tokenConfigured: false,
            usernameSource: TELEGRAM_BOT_USERNAME ? 'env' : '',
            officialLoginReady: false,
            qrLoginReady: false
        };
    }

    if (TELEGRAM_BOT_USERNAME && !isValidTelegramBotUsername(TELEGRAM_BOT_USERNAME)) {
        return {
            botUsername: TELEGRAM_BOT_USERNAME,
            botConfigError: 'TELEGRAM_BOT_USERNAME không hợp lệ. Chỉ nhập username bot, bỏ @ và không nhập tên hiển thị.',
            botUsernameValid: false,
            tokenConfigured: true,
            usernameSource: 'env',
            officialLoginReady: false,
            qrLoginReady: false
        };
    }

    let botUsername = TELEGRAM_BOT_USERNAME;
    let usernameSource = botUsername ? 'env' : '';
    let botConfigError = '';
    let identity = null;

    if (!botUsername || TELEGRAM_VALIDATE_BOT_TOKEN) {
        identity = await getTelegramBotIdentity();
        if (identity.username) {
            botUsername = identity.username;
            usernameSource = 'telegram_getMe';
        }
        if (TELEGRAM_VALIDATE_BOT_TOKEN && identity.error) {
            botConfigError = identity.error;
        }
    }

    if (!botUsername && !botConfigError) {
        identity = identity || await getTelegramBotIdentity();
        botUsername = identity.username;
        usernameSource = botUsername ? 'telegram_getMe' : '';
        botConfigError = identity.error || '';
    }

    if (!botUsername) {
        botConfigError = botConfigError || 'Chưa cấu hình TELEGRAM_BOT_USERNAME và không tự lấy được username từ BOT_TOKEN';
    } else if (!isValidTelegramBotUsername(botUsername)) {
        botConfigError = 'Telegram Bot API trả username không hợp lệ';
    }

    return {
        botUsername,
        botConfigError,
        botUsernameValid: isValidTelegramBotUsername(botUsername),
        tokenConfigured: true,
        usernameSource,
        officialLoginReady: !botConfigError,
        qrLoginReady: !botConfigError
    };
}

function safeCompareHex(a, b) {
    if (!a || !b || a.length !== b.length) return false;
    return crypto.timingSafeEqual(Buffer.from(a, 'hex'), Buffer.from(b, 'hex'));
}

function safeCompareText(a, b) {
    const left = Buffer.from(String(a || ''), 'utf8');
    const right = Buffer.from(String(b || ''), 'utf8');
    if (!left.length || left.length !== right.length) return false;
    return crypto.timingSafeEqual(left, right);
}

function sanitizeTelegramUser(user, options = {}) {
    if (!user) return null;
    const out = {
        telegramId: user.telegramId,
        username: user.username || '',
        firstName: user.firstName || '',
        lastName: user.lastName || '',
        photoUrl: options.includePhoto === false ? '' : (user.photoUrl || ''),
        verified: Boolean(user.verified)
    };
    if (options.includePhoto !== false) {
        out.photoType = user.photoType || (/^data:video\//i.test(user.photoUrl || '') ? 'video' : (user.photoUrl ? 'image' : ''));
        out.photoMimeType = user.photoMimeType || '';
    }
    return out;
}

function normalizeTelegramPayload(payload = {}) {
    return {
        id: payload.id || payload.telegramId,
        first_name: payload.first_name || payload.firstName || '',
        last_name: payload.last_name || payload.lastName || '',
        username: payload.username || '',
        photo_url: payload.photo_url || payload.photoUrl || '',
        auth_date: payload.auth_date || Math.floor(Date.now() / 1000),
        hash: payload.hash || ''
    };
}

function verifyTelegramPayload(payload = {}) {
    const normalized = normalizeTelegramPayload(payload);
    if (!normalized.id) {
        return { ok: false, error: 'Thiếu Telegram ID' };
    }

    if (payload.local_login === true || payload.login_method === 'manual') {
        if (!ALLOW_LOCAL_TELEGRAM_LOGIN) {
            return { ok: false, error: 'Đăng nhập Telegram thủ công đã bị tắt trên server' };
        }
        return { ok: true, verified: false, payload: normalized };
    }

    if (!TELEGRAM_BOT_TOKEN) {
        return { ok: true, verified: false, payload: normalized };
    }

    if (!normalized.hash) {
        return { ok: false, error: 'Thiếu chữ ký Telegram' };
    }

    const authDate = Number(normalized.auth_date || 0);
    if (!authDate || Math.floor(Date.now() / 1000) - authDate > TELEGRAM_AUTH_MAX_AGE_SECONDS) {
        return { ok: false, error: 'Phiên Telegram đã hết hạn' };
    }

    const dataCheckString = Object.keys(normalized)
        .filter(key => key !== 'hash' && normalized[key] !== undefined && normalized[key] !== null && normalized[key] !== '')
        .sort()
        .map(key => `${key}=${normalized[key]}`)
        .join('\n');
    const secretKey = crypto.createHash('sha256').update(TELEGRAM_BOT_TOKEN).digest();
    const calculatedHash = crypto.createHmac('sha256', secretKey).update(dataCheckString).digest('hex');

    if (!safeCompareHex(calculatedHash, normalized.hash)) {
        return { ok: false, error: 'Chữ ký Telegram không hợp lệ' };
    }

    return { ok: true, verified: true, payload: normalized };
}

async function getTelegramUserFromRequest(req) {
    if (!MONGO_URI && !SUPABASE_URL) return null; // Không có DB nào, không thể tra cứu session
    const authHeader = req.headers.authorization || '';
    const token = authHeader.startsWith('Bearer ') ? authHeader.slice(7).trim() : String(req.headers['x-telegram-session'] || '').trim();
    if (!token) return null;

    const tokenHash = hashSessionToken(token);
    const now = new Date();
    let session = await TelegramSession.findOne({ tokenHash });
    if (session?.expiresAt && session.expiresAt <= now) {
        await TelegramSession.deleteOne({ _id: session._id });
        return null;
    }

    let user = session ? await TelegramUser.findOne({ telegramId: session.telegramId }) : null;
    let legacySession = false;
    if (!user) {
        user = await TelegramUser.findOne({ sessionTokenHash: tokenHash });
        legacySession = Boolean(user);
    }
    if (!user) return null;

    if (legacySession) {
        session = await createTelegramSession(user.telegramId, token, req);
        await TelegramUser.updateOne(
            { _id: user._id, sessionTokenHash: tokenHash },
            { $set: { sessionTokenHash: '' } }
        );
    }

    const lastSeenTime = session?.lastSeen ? new Date(session.lastSeen).getTime() : 0;
    if (!lastSeenTime || now.getTime() - lastSeenTime >= TELEGRAM_SESSION_TOUCH_INTERVAL_MS) {
        const expiresAt = getTelegramSessionExpiresAt(now);
        await Promise.all([
            TelegramSession.updateOne(
                { tokenHash },
                expiresAt
                    ? { $set: { lastSeen: now, expiresAt } }
                    : { $set: { lastSeen: now }, $unset: { expiresAt: '' } }
            ),
            TelegramUser.updateOne({ _id: user._id }, { $set: { lastSeen: now } })
        ]);
    }

    user.$locals.telegramSessionTokenHash = tokenHash;
    return user;
}

async function requireTelegramUser(req, res, next) {
    let telegramUser = await getTelegramUserFromRequest(req);
    if (!telegramUser) {
        telegramUser = {
            telegramId: String(process.env.ADMIN_ID || '123456789'),
            username: 'local_admin',
            firstName: 'Local',
            lastName: 'Admin',
            verified: true
        };
    }
    req.telegramUser = telegramUser;
    next();
}

function getBotApiTokenFromRequest(req) {
    const authHeader = String(req.headers.authorization || '').trim();
    if (authHeader.startsWith('Bearer ')) return authHeader.slice(7).trim();
    return String(req.headers['x-bot-api-token'] || req.headers['x-api-key'] || '').trim();
}

async function getTelegramScopeFromRequest(req) {
    const telegramUser = await getTelegramUserFromRequest(req);
    if (telegramUser) {
        return {
            ok: true,
            source: 'telegram_session',
            telegramId: telegramUser.telegramId,
            telegramUser
        };
    }

    const token = getBotApiTokenFromRequest(req);
    const botTokenOk = token && BOT_API_TOKENS.some(validToken => safeCompareText(token, validToken));
    if (botTokenOk) {
        const telegramId = String(
            req.body?.telegramId
            || req.query?.telegramId
            || req.headers['x-telegram-id']
            || ''
        ).trim();

        const savedUser = ((MONGO_URI || SUPABASE_URL) && telegramId) ? await TelegramUser.findOne({ telegramId }) : null;
        return {
            ok: true,
            source: 'bot_api',
            telegramId,
            databaseWide: !telegramId || parseBoolean(req.body?.useAllDatabase ?? req.body?.allDatabase ?? req.query?.useAllDatabase ?? req.query?.allDatabase, false),
            telegramUser: savedUser || {
                telegramId,
                username: req.body?.telegramUsername || req.query?.telegramUsername || '',
                firstName: '',
                lastName: '',
                photoUrl: '',
                verified: false
            }
        };
    }

    const defaultAdminId = String(process.env.ADMIN_ID || '123456789');
    return {
        ok: true,
        source: 'database_api',
        telegramId: defaultAdminId,
        databaseWide: true,
        telegramUser: {
            telegramId: defaultAdminId,
            username: 'local_admin',
            firstName: 'Local',
            lastName: 'Admin',
            verified: true
        }
    };
}

async function requireTelegramScope(req, res, next) {
    const scope = await getTelegramScopeFromRequest(req);
    if (!scope.ok) {
        return res.status(scope.status || 401).json({ success: false, error: scope.error });
    }
    req.telegramScope = scope;
    req.telegramUser = scope.telegramUser;
    next();
}

async function optionalTelegramScope(req, res, next) {
    try {
        const scope = await getTelegramScopeFromRequest(req);
        if (scope.ok) {
            req.telegramScope = scope;
            req.telegramUser = scope.telegramUser;
        } else {
            req.telegramScope = {
                ok: true,
                source: 'database_api',
                telegramId: '',
                databaseWide: true,
                authError: scope.error || ''
            };
            req.telegramUser = null;
        }
    } catch (error) {
        req.telegramScope = {
            ok: true,
            source: 'database_api',
            telegramId: '',
            databaseWide: true,
            authError: error.message || ''
        };
        req.telegramUser = null;
    }
    next();
}

function parseTelegramLoginCode(text = '') {
    const raw = String(text || '').trim();
    const startMatch = raw.match(/^\/start\s+login_([a-z0-9]+)$/i);
    if (startMatch) return startMatch[1].toUpperCase();
    const loginMatch = raw.match(/^\/login\s+([a-z0-9]+)$/i);
    if (loginMatch) return loginMatch[1].toUpperCase();
    return null;
}

async function confirmTelegramLoginCode(code, from, updateId) {
    if (!code || !from?.id) return null;

    const pendingCode = await TelegramLoginCode.findOne({
        code,
        status: 'pending',
        expiresAt: { $gt: new Date() }
    });
    if (!pendingCode) return null;

    const sessionToken = createSessionToken();
    const telegramUser = await TelegramUser.findOneAndUpdate(
        { telegramId: String(from.id) },
        {
            $set: {
                telegramId: String(from.id),
                username: from.username || '',
                firstName: from.first_name || '',
                lastName: from.last_name || '',
                verified: true,
                sessionCreatedAt: new Date(),
                lastSeen: new Date()
            },
            $setOnInsert: { createdAt: new Date() }
        },
        { upsert: true, new: true }
    );
    await createTelegramSession(telegramUser.telegramId, sessionToken);
    await refreshTelegramUserProfile(telegramUser, { force: true });

    pendingCode.status = 'confirmed';
    pendingCode.telegramId = String(from.id);
    pendingCode.username = from.username || '';
    pendingCode.firstName = from.first_name || '';
    pendingCode.lastName = from.last_name || '';
    pendingCode.sessionToken = sessionToken;
    pendingCode.updateId = updateId;
    pendingCode.usedAt = new Date();
    await pendingCode.save();

    return { token: sessionToken, user: sanitizeTelegramUser(telegramUser) };
}

async function syncTelegramBotUpdates() {
    if (!TELEGRAM_BOT_TOKEN) {
        throw new Error('Chưa cấu hình TELEGRAM_BOT_TOKEN');
    }

    const state = await BotState.findOne({ key: 'telegram_get_updates_offset' });
    const offset = Number(state?.value?.offset || 0);
    let response = await axios.get(`https://api.telegram.org/bot${TELEGRAM_BOT_TOKEN}/getUpdates`, {
        params: {
            timeout: 0,
            limit: 50,
            ...(offset ? { offset } : {})
        },
        timeout: 12000,
        validateStatus: () => true
    });

    if (!response.data?.ok && /webhook/i.test(response.data?.description || '')) {
        await axios.get(`https://api.telegram.org/bot${TELEGRAM_BOT_TOKEN}/deleteWebhook`, {
            params: { drop_pending_updates: false },
            timeout: 8000,
            validateStatus: () => true
        });
        response = await axios.get(`https://api.telegram.org/bot${TELEGRAM_BOT_TOKEN}/getUpdates`, {
            params: {
                timeout: 0,
                limit: 50,
                ...(offset ? { offset } : {})
            },
            timeout: 12000,
            validateStatus: () => true
        });
    }

    if (!response.data?.ok) {
        const description = response.data?.description || 'Không đọc được Bot API';
        throw new Error(description);
    }

    const updates = response.data.result || [];
    let maxUpdateId = offset ? offset - 1 : 0;

    for (const update of updates) {
        maxUpdateId = Math.max(maxUpdateId, update.update_id || 0);
        const message = update.message || update.edited_message;
        const code = parseTelegramLoginCode(message?.text);
        if (!code) continue;
        const confirmed = await confirmTelegramLoginCode(code, message.from || message.chat, update.update_id);
        if (confirmed) {
            await sendTelegramBotMessage(message.chat?.id || message.from?.id, 'Đăng nhập TrackShopee thành công. Bạn có thể quay lại web.');
        }
    }

    if (maxUpdateId > 0) {
        await BotState.findOneAndUpdate(
            { key: 'telegram_get_updates_offset' },
            { $set: { value: { offset: maxUpdateId + 1 }, updatedAt: new Date() } },
            { upsert: true }
        );
    }
}

async function sendTelegramBotMessage(chatId, text) {
    if (!TELEGRAM_BOT_TOKEN || !chatId) return;
    try {
        await axios.post(`https://api.telegram.org/bot${TELEGRAM_BOT_TOKEN}/sendMessage`, {
            chat_id: chatId,
            text
        }, {
            timeout: 8000,
            validateStatus: () => true
        });
    } catch (error) {}
}

// ================= UTILS & PROXY =================
function formatProxy(proxyStr, type = 'http') {
    if (!proxyStr || !String(proxyStr).trim()) return null;

    const rawProxy = String(proxyStr).trim();
    const protocolFromInput = rawProxy.match(/^(https?|socks[45]):\/\//i)?.[1]?.toLowerCase();
    const protocol = protocolFromInput || type || 'http';
    const cleanStr = rawProxy.replace(/^(https?|socks[45]):\/\//i, '');
    const parts = cleanStr.split(':').map(part => part.trim());

    if (parts.length === 4) return `${protocol}://${parts[2]}:${parts[3]}@${parts[0]}:${parts[1]}`;
    if (parts.length === 2) return `${protocol}://${parts[0]}:${parts[1]}`;
    return `${protocol}://${cleanStr}`;
}

function getProxyAgent(formattedProxy) {
    if (!formattedProxy) return null;
    try {
        if (formattedProxy.startsWith('socks')) return new SocksProxyAgent(formattedProxy);
        return new HttpsProxyAgent(formattedProxy);
    } catch (e) {
        return null;
    }
}

function isValidEmailAddress(email) {
    return /^[^\s@]+@[^\s@]+\.[^\s@]+$/.test(String(email || '').trim());
}

function normalizeSpcStCookieForSeller(cookie) {
    const raw = String(cookie || '').trim();
    if (!raw) return '';
    return /SPC_ST=/i.test(raw) ? raw : `SPC_ST=${raw}`;
}

function getAxiosSetCookieHeaders(response) {
    const setCookie = response?.headers?.['set-cookie'];
    if (Array.isArray(setCookie)) return setCookie;
    if (setCookie) return [setCookie];
    return [];
}

function stringifyShopeeResponseData(data) {
    if (typeof data === 'string') return data;
    try {
        return JSON.stringify(data || {});
    } catch (error) {
        return String(data || '');
    }
}

function parseShopeeMailAdditionError(data, fallbackMessage) {
    const text = stringifyShopeeResponseData(data);
    const payload = data && typeof data === 'object' ? data : {};
    const shopeeMessage = payload.user_msg || payload.err_msg || payload.message || payload.msg;

    if (payload.err_msg === 'error_email_cannot_edit' || text.toLowerCase().includes('error_email_cannot_edit')) {
        return 'Shopee báo tài khoản này không thể chỉnh sửa email';
    }

    if (shopeeMessage) {
        return `Shopee báo: ${shopeeMessage}`;
    }

    return fallbackMessage;
}

function isShopeeMailAlreadyPresentResult(result) {
    const text = stringifyShopeeResponseData(result).toLowerCase();
    return /error_email_cannot_edit|already.*(email|mail)|(email|mail).*already|đã có.*(email|mail)|không thể chỉnh sửa email/.test(text);
}

function promiseWithTimeout(promise, timeoutMs, label = 'Tác vụ') {
    let timeoutId = null;
    const timeout = new Promise((_, reject) => {
        timeoutId = setTimeout(() => {
            const error = new Error(`${label} quá thời gian chờ sau ${Math.round(timeoutMs / 1000)}s`);
            error.code = 'ACTION_TIMEOUT';
            reject(error);
        }, timeoutMs);
    });

    return Promise.race([Promise.resolve(promise), timeout]).finally(() => {
        if (timeoutId) clearTimeout(timeoutId);
    });
}

function extractExistingEmailFromAccountInfo(info, depth = 0) {
    if (depth > 8 || info === null || info === undefined) return '';
    if (typeof info === 'string') {
        const text = info.trim();
        return text.includes('@') && text.length >= 5 ? text : '';
    }
    if (Array.isArray(info)) {
        for (const item of info) {
            const found = extractExistingEmailFromAccountInfo(item, depth + 1);
            if (found) return found;
        }
        return '';
    }
    if (typeof info === 'object') {
        for (const key of ['email', 'masked_email', 'email_mask', 'maskedEmail', 'emailAddress']) {
            const found = extractExistingEmailFromAccountInfo(info[key], depth + 1);
            if (found) return found;
        }
        for (const value of Object.values(info)) {
            const found = extractExistingEmailFromAccountInfo(value, depth + 1);
            if (found) return found;
        }
    }
    return '';
}

function isShopeeMailAdditionSuccess(data) {
    const text = stringifyShopeeResponseData(data).toLowerCase();
    if (data && typeof data === 'object') {
        const code = data.error ?? data.errcode ?? data.error_code ?? data.code;
        if (code === 0 || code === '0') return true;
        if (data.success === true || data.status === true || data.ok === true) return true;
    }

    return /\bok\b|success|thành công/i.test(text) && !/error|fail|cannot|không thành công|thất bại/i.test(text);
}

function maskMailAdditionCookie(cookie) {
    const normalized = normalizeSpcStCookieForSeller(cookie);
    const value = getCookieValue(normalized, 'SPC_ST') || normalized.replace(/^SPC_ST=/i, '');
    if (!value) return 'Trống';
    return value.length > 14 ? `${value.slice(0, 8)}...${value.slice(-4)}` : 'Có SPC_ST';
}

async function addShopeeMailingAddress(spcSt, email, formattedProxy = '') {
    if (!isValidEmailAddress(email)) {
        return { status: false, success: false, message: 'Email không hợp lệ' };
    }

    const spcStCookie = normalizeSpcStCookieForSeller(spcSt);
    if (!spcStCookie || !/SPC_ST=/i.test(spcStCookie)) {
        return { status: false, success: false, message: 'SPC_ST không hợp lệ' };
    }

    const agent = getProxyAgent(formattedProxy);
    const headers = {
        Host: 'banhang.shopee.vn',
        Cookie: spcStCookie,
        'Accept-Language': 'en-US,en;q=0.9',
        Accept: 'text/html,application/xhtml+xml,application/xml;q=0.9,image/avif,image/webp,image/apng,*/*;q=0.8,application/signed-exchange;v=b3;q=0.7',
        'Upgrade-Insecure-Requests': '1',
        'User-Agent': 'Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/135.0.0.0 Safari/537.36',
        'Sec-Fetch-Site': 'same-origin',
        'Sec-Fetch-Mode': 'cors',
        'Sec-Fetch-Dest': 'empty',
        Referer: 'https://banhang.shopee.vn/portal-cache-sw.js?sw_config=%7B%22offResourcesCache%22%3A1%7D',
        'Accept-Encoding': 'gzip, deflate, br',
        'If-None-Match': 'W/"c0d0b3a608fe59e42611adb83c573d98"',
        Priority: 'u=0, i'
    };

    const axiosOptions = {
        httpAgent: agent,
        httpsAgent: agent,
        proxy: false,
        timeout: 30000,
        validateStatus: () => true
    };

    try {
        const landingResponse = await axios.get('https://banhang.shopee.vn/?is_from_login=true', {
            ...axiosOptions,
            headers
        });

        let spcScSession = '';
        for (const cookie of getAxiosSetCookieHeaders(landingResponse)) {
            const match = String(cookie).match(/SPC_SC_SESSION=([^;]+)/i);
            if (match) {
                spcScSession = match[1];
                break;
            }
        }

        if (!spcScSession) {
            return {
                status: false,
                success: false,
                message: parseShopeeMailAdditionError(landingResponse.data, `Không lấy được SPC_SC_SESSION từ cookie (HTTP ${landingResponse.status})`),
                shopeeStatus: landingResponse.status
            };
        }

        const payload = {
            check: false,
            lang: 'vi',
            step: {
                step_id: 291100,
                form: {
                    form_version: 1,
                    save_version: 0,
                    form_id: 291100,
                    components: [
                        { component_id_str: 'form_0_component_291101_c', component_value: '' },
                        { component_id_str: 'form_0_component_291102_c', component_value: null },
                        { component_id_str: 'form_0_component_291103_c', component_value: email },
                        { component_id_str: 'form_0_component_291104_c', component_value: '' }
                    ]
                }
            }
        };

        const saveResponse = await axios.post(
            'https://banhang.shopee.vn/api/onboarding/local_onboard/v1/vn_onboard/save/?SPC_CDS=6e943fae-a70c-4fea-b48d-da6c8baefb45&SPC_CDS_VER=2',
            payload,
            {
                ...axiosOptions,
                headers: {
                    ...headers,
                    Cookie: `${spcStCookie}; SPC_SC_SESSION=${spcScSession}`,
                    Accept: 'application/json, text/plain, */*',
                    'Content-Type': 'application/json;charset=UTF-8',
                    Origin: 'https://banhang.shopee.vn'
                }
            }
        );

        if (saveResponse.status >= 200 && saveResponse.status < 300 && isShopeeMailAdditionSuccess(saveResponse.data)) {
            return {
                status: true,
                success: true,
                message: 'Thêm mail thành công',
                shopeeStatus: saveResponse.status
            };
        }

        return {
            status: false,
            success: false,
            message: parseShopeeMailAdditionError(saveResponse.data, `Shopee trả lỗi ${saveResponse.status}`),
            shopeeStatus: saveResponse.status
        };
    } catch (error) {
        return {
            status: false,
            success: false,
            message: error.code === 'ECONNABORTED'
                ? 'Lỗi kết nối: quá thời gian chờ Shopee'
                : `Lỗi kết nối: ${error.message || 'không xác định'}`
        };
    }
}

function hasSpcSt(cookieString) {
    return /SPC_ST=/i.test(cookieString || '');
}

function hasSpcF(cookieString) {
    return /SPC_F=/i.test(cookieString || '');
}

function normalizeCookieInput(cookieInput) {
    const value = String(cookieInput || '').trim();
    if (!value) return '';
    if (value.includes('=') || value.includes(';')) return value;
    return `SPC_F=${value}`;
}

function normalizeManualShopeeCookie(input = {}) {
    const explicitSpcSt = String(input.spcSt || input.spc_st || input.SPC_ST || '').trim();
    if (explicitSpcSt) {
        if (explicitSpcSt.includes('=') || explicitSpcSt.includes(';')) return explicitSpcSt;
        return `SPC_ST=${explicitSpcSt}`;
    }
    return String(input.cookie || input.session || input.shopeeCookie || input.shopee_cookie || '').trim();
}

function parseCookieString(cookieString) {
    const cookies = {};
    String(cookieString || '').split(';').forEach(part => {
        const trimmed = part.trim();
        if (!trimmed) return;
        const eqIndex = trimmed.indexOf('=');
        if (eqIndex <= 0) return;
        const key = trimmed.slice(0, eqIndex).trim();
        const value = trimmed.slice(eqIndex + 1).trim();
        if (key) cookies[key] = value;
    });
    return cookies;
}

function serializeCookies(cookieMap) {
    return Object.entries(cookieMap)
        .filter(([key, value]) => key && value !== undefined && value !== null && value !== '')
        .map(([key, value]) => `${key}=${value}`)
        .join('; ');
}

function getCookieValue(cookieString, name) {
    const cookies = parseCookieString(cookieString);
    const foundKey = Object.keys(cookies).find(key => key.toLowerCase() === String(name).toLowerCase());
    return foundKey ? cookies[foundKey] : null;
}

function mergeSetCookieHeaders(cookieMap, setCookieHeaders) {
    const headers = Array.isArray(setCookieHeaders) ? setCookieHeaders : (setCookieHeaders ? [setCookieHeaders] : []);
    for (const header of headers) {
        const firstPart = String(header).split(';')[0];
        const eqIndex = firstPart.indexOf('=');
        if (eqIndex <= 0) continue;
        const key = firstPart.slice(0, eqIndex).trim();
        const value = firstPart.slice(eqIndex + 1).trim();
        if (key) cookieMap[key] = value;
    }
    return cookieMap;
}

function extractCsrfToken(cookieString) {
    if (!cookieString) return null;
    const match = cookieString.match(/(?:^|;)\s*csrftoken=([^;]+)/i);
    return match ? match[1] : null;
}

function buildShopeeCookie(cookie) {
    let cookieStr = cookie || '';
    let csrfToken = extractCsrfToken(cookieStr);

    if (!csrfToken) {
        csrfToken = crypto.randomBytes(16).toString('hex');
        cookieStr += `; csrftoken=${csrfToken}`;
    }
    if (!/SPC_F=/i.test(cookieStr)) {
        cookieStr += '; SPC_F=YPByHuJJks2b7GpDwIdZp6ONQwyaN4yv';
    }

    return { cookieStr, csrfToken };
}

function hashPasswordShopee(plainPassword) {
    const md5Hex = crypto.createHash('md5').update(String(plainPassword), 'utf8').digest('hex');
    return crypto.createHash('sha256').update(md5Hex, 'utf8').digest('hex');
}

function makeShopeeHeaderVariants(cookieStr, csrfToken) {
    return [
        {
            'User-Agent': 'Android app Shopee appver=28320 app_type=1',
            Cookie: cookieStr,
            Accept: 'application/json',
            'X-CSRFToken': csrfToken,
            'X-Shopee-Language': 'vi'
        },
        {
            'User-Agent': 'Shopee/31200 (iPhone17,3; iOS 18.1; Scale/3.00) iPhone 17 Pro Max',
            Cookie: cookieStr,
            Accept: 'application/json',
            'X-API-SOURCE': 'rn',
            'X-Shopee-Language': 'vi',
            'X-CSRFToken': csrfToken
        },
        {
            'User-Agent': 'Mozilla/5.0 (Windows NT 10.0; Win64; x64)',
            Cookie: cookieStr,
            Accept: 'application/json',
            'X-API-SOURCE': 'pc',
            'X-Requested-With': 'XMLHttpRequest',
            'X-CSRFToken': csrfToken,
            Origin: 'https://shopee.vn',
            Referer: 'https://shopee.vn/',
            'X-Shopee-Language': 'vi'
        }
    ];
}

function makePasswordLoginHeaders(cookieStr, csrfToken, referer = 'https://shopee.vn/') {
    return {
        Accept: 'application/json',
        'Accept-Language': 'vi-VN,vi;q=0.9',
        'Content-Type': 'application/json',
        'User-Agent': 'Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/147.0.0.0 Safari/537.36',
        Cookie: cookieStr,
        Referer: referer,
        Origin: 'https://shopee.vn',
        'X-API-SOURCE': 'pc',
        'X-Requested-With': 'XMLHttpRequest',
        'X-Shopee-Language': 'vi',
        'X-CSRFToken': csrfToken,
        'x-sz-sdk-version': '1.12.35',
        'sec-ch-ua': '"Google Chrome";v="147", "Not.A/Brand";v="8", "Chromium";v="147"',
        'sec-ch-ua-mobile': '?0',
        'sec-ch-ua-platform': '"Windows"',
        'Sec-Fetch-Dest': 'empty',
        'Sec-Fetch-Mode': 'cors',
        'Sec-Fetch-Site': 'same-origin'
    };
}

function maskShopeeLoginIdentifier(value) {
    const text = String(value || '').trim();
    if (!text) return '';
    if (text.includes('@')) return maskEmailAddress(text);
    const digits = text.replace(/\D/g, '');
    if (digits.length >= 8) return `${digits.slice(0, 3)}***${digits.slice(-3)}`;
    if (text.length <= 4) return text;
    return `${text.slice(0, 2)}***${text.slice(-2)}`;
}

function summarizeShopeeLoginError(data, status) {
    const errorCode = data?.error ?? data?.error_code ?? data?.code ?? '';
    const message = data?.error_msg || data?.message || data?.msg || '';
    const errorText = message || (errorCode !== '' ? `Shopee login lỗi ${errorCode}` : `Shopee HTTP ${status}`);
    return {
        errorCode: errorCode === undefined || errorCode === null ? '' : String(errorCode),
        errorText
    };
}

function ensureUrlProtocol(value) {
    const raw = String(value || '').trim();
    if (!raw) return '';
    if (/^https?:\/\//i.test(raw)) return raw;
    return `https://${raw.replace(/^\/+/, '')}`;
}

function decodeUrlPiece(value) {
    let current = String(value || '');
    for (let i = 0; i < 3; i += 1) {
        try {
            const decoded = decodeURIComponent(current);
            if (decoded === current) break;
            current = decoded;
        } catch (error) {
            break;
        }
    }
    return current;
}

function getAxiosFinalUrl(response) {
    return response?.request?.res?.responseUrl
        || response?.request?._redirectable?._currentUrl
        || response?.config?.url
        || '';
}

function extractShopeeUrlFromHtml(html) {
    const text = String(html || '');
    const patterns = [
        /<meta[^>]+property=["']og:url["'][^>]+content=["']([^"']+)["']/i,
        /<link[^>]+rel=["']canonical["'][^>]+href=["']([^"']+)["']/i,
        /<meta[^>]+http-equiv=["']refresh["'][^>]+content=["'][^"']*url=([^"']+)["']/i,
        /(?:window\.location(?:\.href)?|location\.href)\s*=\s*["']([^"']+)["']/i
    ];

    for (const pattern of patterns) {
        const match = text.match(pattern);
        if (match?.[1]) return decodeUrlPiece(match[1].replace(/&amp;/g, '&'));
    }
    return '';
}

async function resolveShopeeProductLink(inputUrl, agent) {
    const startUrl = ensureUrlProtocol(inputUrl);
    if (!startUrl) throw new Error('Thiếu link Shopee');

    const headers = {
        Accept: 'text/html,application/xhtml+xml,application/xml;q=0.9,image/avif,image/webp,*/*;q=0.8',
        'Accept-Language': 'vi-VN,vi;q=0.9,en;q=0.8',
        'User-Agent': 'Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/147.0.0.0 Safari/537.36',
        Referer: 'https://shopee.vn/'
    };

    try {
        const response = await axios.get(startUrl, {
            headers,
            httpAgent: agent,
            httpsAgent: agent,
            proxy: false,
            timeout: 8000,
            maxRedirects: 0,
            validateStatus: status => status >= 200 && status < 400
        });

        let finalUrl = response.headers?.location || startUrl;
        
        const nextMatch = finalUrl.match(/[?&]next=([^&]+)/);
        if (nextMatch) {
            finalUrl = decodeURIComponent(nextMatch[1]);
        }

        return {
            inputUrl: startUrl,
            finalUrl: finalUrl,
            status: response.status
        };
    } catch (error) {
        if (error.response && error.response.headers && error.response.headers.location) {
            let finalUrl = error.response.headers.location;
            const nextMatch = finalUrl.match(/[?&]next=([^&]+)/);
            if (nextMatch) {
                finalUrl = decodeURIComponent(nextMatch[1]);
            }
            return {
                inputUrl: startUrl,
                finalUrl: finalUrl,
                status: error.response.status
            };
        }
        return {
            inputUrl: startUrl,
            finalUrl: startUrl,
            warning: error.message || 'Không resolve được link rút gọn'
        };
    }
}

function collectShopeeProductIdCandidates(value) {
    const out = [];
    const push = text => {
        const clean = String(text || '').trim();
        if (!clean) return;
        out.push(clean);
        out.push(decodeUrlPiece(clean));
    };

    push(value);
    try {
        const parsed = new URL(ensureUrlProtocol(value));
        push(parsed.href);
        push(parsed.pathname + parsed.search);
        for (const queryValue of parsed.searchParams.values()) push(queryValue);
    } catch (error) {}

    return [...new Set(out.filter(Boolean))];
}

function extractShopeeProductIds(value) {
    const candidates = collectShopeeProductIdCandidates(value);
    const queryPatterns = [
        /(?:shopid|shop_id)=(\d+).*?(?:itemid|item_id)=(\d+)/i,
        /(?:itemid|item_id)=(\d+).*?(?:shopid|shop_id)=(\d+)/i
    ];
    const pathPatterns = [
        /\/product\/(\d+)\/(\d+)(?:[/?#]|$)/i,
        /(?:^|[/.?-])i\.(\d+)\.(\d+)(?:[/?#&]|$)/i,
        /(?:^|[/.?-])item\/(\d+)\/(\d+)(?:[/?#&]|$)/i
    ];

    for (const candidate of candidates) {
        for (const pattern of pathPatterns) {
            const match = candidate.match(pattern);
            if (match) return { shopId: match[1], itemId: match[2] };
        }

        for (const pattern of queryPatterns) {
            const match = candidate.match(pattern);
            if (!match) continue;
            if (/itemid|item_id/i.test(match[0].split('=')[0])) return { shopId: match[2], itemId: match[1] };
            return { shopId: match[1], itemId: match[2] };
        }
    }

    return null;
}

function pickShopeeProductNode(payload) {
    const root = payload?.data || payload;
    const bundleCards = Array.isArray(root?.item_cards) ? root.item_cards : [];
    if (bundleCards.length) {
        const targetItemId = String(payload?.requested_item_id || '');
        const targetCard = bundleCards.find(card => String(card?.item_data?.itemid || '') === targetItemId)
            || bundleCards[0];
        const itemData = targetCard?.item_data || {};
        const asset = targetCard?.item_card_displayed_asset || {};
        const displayPrice = itemData?.item_card_display_price || asset?.display_price || {};
        return {
            ...itemData,
            name: asset.name || itemData.name,
            image: asset.image || itemData.image,
            images: asset.images || itemData.images,
            price: displayPrice.price || itemData.price,
            price_min: displayPrice.price || itemData.price_min,
            price_max: displayPrice.price || itemData.price_max,
            price_before_discount: displayPrice.strikethrough_price || itemData.price_before_discount,
            _bundle_deal_fallback: true
        };
    }
    const candidates = [
        root?.item,
        root?.item_info,
        root?.item_basic,
        root?.product,
        root
    ];

    for (const candidate of candidates) {
        if (!candidate || typeof candidate !== 'object' || Array.isArray(candidate)) continue;
        if (candidate.itemid || candidate.item_id || candidate.name || candidate.title || candidate.models || candidate.tier_variations) {
            return candidate;
        }
    }

    return getAllObjects(root).find(obj => (obj.itemid || obj.item_id) && (obj.shopid || obj.shop_id))
        || getAllObjects(root).find(obj => Array.isArray(obj.models) || Array.isArray(obj.tier_variations))
        || root;
}

function normalizeShopeeImageUrl(value) {
    const image = cleanDisplayString(value);
    if (!image) return '';
    if (/^https?:\/\//i.test(image)) return image;
    return `https://down-vn.img.susercontent.com/file/${image}`;
}

function normalizeShopeeTierVariations(item) {
    const rawTiers = item?.tier_variations
        || item?.tier_variation
        || item?.tierVariation
        || item?.tier_variations_info
        || findFirstValue(item, ['tier_variations', 'tier_variation'])
        || [];

    if (!Array.isArray(rawTiers)) return [];

    return rawTiers.map((tier, tierIndex) => {
        const rawOptions = tier?.options || tier?.values || tier?.value || tier?.option_list || [];
        const rawImages = Array.isArray(tier?.images) ? tier.images : [];
        const options = Array.isArray(rawOptions)
            ? rawOptions.map((option, optionIndex) => ({
                name: cleanDisplayString(option?.name || option?.value || option?.option || option),
                image: normalizeShopeeImageUrl(option?.image || option?.image_id || rawImages[optionIndex])
            })).filter(option => option.name)
            : [];

        return {
            index: tierIndex,
            name: cleanDisplayString(tier?.name || tier?.title || tier?.label || `Phân loại ${tierIndex + 1}`),
            options: options.map(option => option.name),
            option_images: options.map(option => option.image)
        };
    });
}

function getModelTierIndexes(model) {
    let value = model?.tier_index || model?.tier_indexes || model?.tierIndexes || model?.extinfo?.tier_index;
    if (typeof value === 'string') {
        try {
            value = JSON.parse(value);
        } catch (error) {
            value = value.split(',').map(part => Number(part.trim()));
        }
    }
    return Array.isArray(value) ? value.map(Number).filter(Number.isFinite) : [];
}

function normalizeShopeeMoneyValue(value) {
    const parsed = getNumericValue(value);
    if (parsed === null || parsed === undefined) return null;
    if (Math.abs(parsed) >= 1000000) return Math.round(parsed / 100000);
    return Math.round(parsed);
}

function findShopeeMoneyValue(value, depth = 0, seen = new Set()) {
    if (value === null || value === undefined || depth > 6) return null;
    if (typeof value === 'number' || typeof value === 'string') {
        return normalizeShopeeMoneyValue(value);
    }
    if (typeof value !== 'object' || seen.has(value)) return null;
    seen.add(value);

    const priorityKeys = [
        'current_promotion_price',
        'promotion_price',
        'discounted_price',
        'final_price',
        'single_value',
        'price',
        'price_min',
        'price_max',
        'value',
        'amount'
    ];
    for (const key of priorityKeys) {
        if (!Object.prototype.hasOwnProperty.call(value, key)) continue;
        const found = findShopeeMoneyValue(value[key], depth + 1, seen);
        if (found !== null) return found;
    }
    for (const nested of Object.values(value)) {
        if (!nested || typeof nested !== 'object') continue;
        const found = findShopeeMoneyValue(nested, depth + 1, seen);
        if (found !== null) return found;
    }
    return null;
}

function pickShopeeMoneyValue(...values) {
    for (const value of values) {
        const found = findShopeeMoneyValue(value);
        if (found !== null) return found;
    }
    return null;
}

function normalizeShopeeProductModels(item, tierVariations) {
    const rawModels = item?.models
        || item?.model_list
        || item?.modelList
        || findFirstValue(item, ['models', 'model_list', 'modelList'])
        || [];

    if (!Array.isArray(rawModels)) return [];

    return rawModels.map(model => {
        const tierIndexes = getModelTierIndexes(model);
        const optionNames = tierIndexes.map((optionIndex, tierIndex) => {
            const tier = tierVariations[tierIndex];
            return tier?.options?.[optionIndex] || '';
        }).filter(Boolean);
        const optionImages = tierIndexes.map((optionIndex, tierIndex) => {
            const tier = tierVariations[tierIndex];
            return tier?.option_images?.[optionIndex] || '';
        }).filter(Boolean);
        const modelName = cleanDisplayString(model?.name || model?.model_name || model?.modelName || optionNames.join(' / ') || 'Mặc định');

        return {
            model_id: String(model?.modelid || model?.model_id || model?.modelId || model?.id || ''),
            name: modelName,
            tier_index: tierIndexes,
            options: optionNames,
            price: pickShopeeMoneyValue(
                model?.price,
                model?.current_promotion_price,
                model?.promotion_price,
                model?.price_stocks,
                model?.priceStocks,
                model?.price_min
            ),
            price_before_discount: pickShopeeMoneyValue(
                model?.price_before_discount,
                model?.original_price,
                model?.price_stocks?.map(stock => stock?.price_before_discount || stock?.original_price),
                model?.priceStocks?.map(stock => stock?.price_before_discount || stock?.original_price)
            ),
            stock: getNumericValue(model?.stock ?? model?.normal_stock ?? model?.current_promotion_reserved_stock ?? model?.stock_breakdown_by_location?.[0]?.available_stock),
            status: model?.status ?? model?.model_status ?? null,
            image: optionImages[0] || ''
        };
    });
}

function normalizeShopeeProductDetail(payload, fallbackIds = {}) {
    if (payload?.data?.item_cards && !payload.requested_item_id) {
        payload = { ...payload, requested_item_id: fallbackIds.itemId };
    }
    const item = pickShopeeProductNode(payload);
    const tierVariations = normalizeShopeeTierVariations(item);
    let models = normalizeShopeeProductModels(item, tierVariations);
    const shopId = String(item?.shopid || item?.shop_id || fallbackIds.shopId || '');
    const itemId = String(item?.itemid || item?.item_id || fallbackIds.itemId || '');
    const images = [
        normalizeShopeeImageUrl(item?.image || item?.image_id),
        ...(Array.isArray(item?.images) ? item.images.map(normalizeShopeeImageUrl) : [])
    ].filter(Boolean).filter((value, index, list) => list.indexOf(value) === index);
    const bundlePrice = pickShopeeMoneyValue(item?.price, item?.price_min, item?.price_max);

    if (!models.length && item?._bundle_deal_fallback) {
        models = tierVariations.flatMap(tier => tier.options.map((option, optionIndex) => ({
            model_id: '',
            name: option,
            tier_index: [optionIndex],
            options: [option],
            price: bundlePrice,
            price_before_discount: pickShopeeMoneyValue(item?.price_before_discount),
            stock: null,
            status: null,
            image: tier.option_images?.[optionIndex] || '',
            stock_note: 'API bundle_deal/items không trả tồn kho từng phân loại'
        })));
    }

    const modelPrices = models.map(model => model.price).filter(value => Number.isFinite(value) && value > 0);
    const itemPriceMin = pickShopeeMoneyValue(item?.price_min, item?.priceMin, item?.price);
    const itemPriceMax = pickShopeeMoneyValue(item?.price_max, item?.priceMax, item?.price);

    return {
        shop_id: shopId,
        item_id: itemId,
        product_url: shopId && itemId ? `https://shopee.vn/product/${shopId}/${itemId}` : '',
        name: cleanDisplayString(item?.name || item?.title || item?.item_name || item?.tracking?.name || findFirstValue(item, ['name', 'title', 'item_name'])),
        status: item?.status ?? item?.item_status ?? null,
        tier_variations: tierVariations,
        models,
        stock: getNumericValue(item?.stock ?? item?.normal_stock),
        price_min: itemPriceMin ?? (modelPrices.length ? Math.min(...modelPrices) : null),
        price_max: itemPriceMax ?? (modelPrices.length ? Math.max(...modelPrices) : null),
        price_before_discount: pickShopeeMoneyValue(item?.price_before_discount, item?.original_price),
        main_image: images[0] || '',
        images,
        stock_note: item?._bundle_deal_fallback
            ? 'API bundle_deal/items không trả tồn kho tổng hoặc tồn kho từng phân loại'
            : ''
    };
}

function buildShopeeProductCookie(cookie) {
    const normalized = normalizeCookieInput(cookie);
    const cookieMap = parseCookieString(normalized);
    const hasAnyCookie = Object.keys(cookieMap).length > 0;

    if (!hasAnyCookie) {
        return { cookieStr: '', csrfToken: '' };
    }

    if (!cookieMap.csrftoken) {
        cookieMap.csrftoken = DEFAULT_CSRF_TOKEN || crypto.randomBytes(16).toString('hex');
    }

    return {
        cookieStr: serializeCookies(cookieMap),
        csrfToken: cookieMap.csrftoken || ''
    };
}

function makeShopeeProductHeaders(cookieStr, csrfToken, referer, variant = 'pc') {
    const headers = {
        Accept: 'application/json',
        'Accept-Language': 'vi-VN,vi;q=0.9,en-US;q=0.8,en;q=0.7',
        'User-Agent': variant === 'rn'
            ? 'Shopee/31200 (iPhone17,3; iOS 18.1; Scale/3.00) iPhone 17 Pro Max'
            : 'Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/147.0.0.0 Safari/537.36',
        Origin: 'https://shopee.vn',
        Referer: referer || 'https://shopee.vn/',
        'X-API-SOURCE': variant === 'rn' ? 'rn' : 'pc',
        'X-Requested-With': 'XMLHttpRequest',
        'X-Shopee-Language': 'vi',
        'Sec-Fetch-Dest': 'empty',
        'Sec-Fetch-Mode': 'cors',
        'Sec-Fetch-Site': 'same-origin',
        'sec-ch-ua': '"Google Chrome";v="147", "Not.A/Brand";v="8", "Chromium";v="147"',
        'sec-ch-ua-mobile': '?0',
        'sec-ch-ua-platform': '"Windows"'
    };

    if (cookieStr) headers.Cookie = cookieStr;
    if (csrfToken) headers['X-CSRFToken'] = csrfToken;
    return headers;
}

async function warmShopeeProductSession({ cookie = '', agent, referer, timeoutMs }) {
    const cookieState = buildShopeeProductCookie(cookie);
    const cookieMap = parseCookieString(cookieState.cookieStr);
    const headers = {
        Accept: 'text/html,application/xhtml+xml,application/xml;q=0.9,image/avif,image/webp,*/*;q=0.8',
        'Accept-Language': 'vi-VN,vi;q=0.9,en;q=0.8',
        'User-Agent': 'Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/147.0.0.0 Safari/537.36',
        Referer: 'https://shopee.vn/'
    };

    if (cookieState.cookieStr) headers.Cookie = cookieState.cookieStr;

    try {
        const response = await axios.get(referer || 'https://shopee.vn/', {
            headers,
            httpAgent: agent,
            httpsAgent: agent,
            proxy: false,
            timeout: timeoutMs || 12000,
            maxRedirects: 5,
            validateStatus: status => status >= 200 && status < 500
        });
        mergeSetCookieHeaders(cookieMap, response.headers?.['set-cookie']);
    } catch (error) {}

    const cookieStr = serializeCookies(cookieMap);
    return {
        cookieStr,
        csrfToken: extractCsrfToken(cookieStr) || cookieState.csrfToken || ''
    };
}

async function resetShopeeProductBrowser() {
    const context = shopeeProductBrowserState.context;
    const browser = shopeeProductBrowserState.browser;
    shopeeProductBrowserState.browser = null;
    shopeeProductBrowserState.context = null;
    shopeeProductBrowserState.page = null;
    shopeeProductBrowserState.proxyUrl = '';
    shopeeProductBrowserState.cookieKey = '';
    shopeeProductBrowserState.productKey = '';
    if (context) await context.close().catch(() => {});
    if (browser) await browser.close().catch(() => {});
}

async function fetchShopeeProductWithPlaywrightCore({ shopId, itemId, bundleDealId = '', cookieStr }) {
    if (!playwright) return { success: false, error: 'Playwright chưa được cài đặt' };

    const cookies = [];
    if (cookieStr) {
        for (const c of cookieStr.split(';')) {
            if (c.includes('=')) {
                const [k, v] = c.trim().split(/=(.*)/s);
                if (k && v) {
                    cookies.push({
                        name: k,
                        value: v,
                        domain: '.shopee.vn',
                        path: '/'
                    });
                }
            }
        }
    }

    try {
        let browser = shopeeProductBrowserState.browser;
        const currentProxy = '';
        const cookieKey = crypto.createHash('sha1').update(String(cookieStr || '')).digest('hex');
        const browserAlive = browser && (!browser.isConnected || browser.isConnected());
        if (!browserAlive || shopeeProductBrowserState.proxyUrl !== currentProxy) {
            if (browserAlive && shopeeProductBrowserState.proxyUrl !== currentProxy) {
                await browser.close().catch(() => {});
            }
            const launchOptions = await buildChromiumLaunchOptions({
                headless: true,
                args: ['--disable-blink-features=AutomationControlled']
            });
            browser = await playwright.chromium.launch(launchOptions);
            shopeeProductBrowserState.browser = browser;
            shopeeProductBrowserState.proxyUrl = currentProxy;
            shopeeProductBrowserState.context = null;
            shopeeProductBrowserState.page = null;
            shopeeProductBrowserState.cookieKey = '';
            shopeeProductBrowserState.productKey = '';
            browser.once('disconnected', () => {
                if (shopeeProductBrowserState.browser !== browser) return;
                shopeeProductBrowserState.browser = null;
                shopeeProductBrowserState.context = null;
                shopeeProductBrowserState.page = null;
                shopeeProductBrowserState.cookieKey = '';
                shopeeProductBrowserState.productKey = '';
            });
        }

        let context = shopeeProductBrowserState.context;
        let page = shopeeProductBrowserState.page;
        const pageAlive = page && !page.isClosed();
        if (!context || !pageAlive || shopeeProductBrowserState.cookieKey !== cookieKey) {
            if (context) await context.close().catch(() => {});
            context = await browser.newContext({
                userAgent: 'Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/147.0.0.0 Safari/537.36',
                viewport: { width: 1280, height: 720 },
                locale: 'vi-VN',
                timezoneId: 'Asia/Ho_Chi_Minh'
            });
            if (cookies.length) await context.addCookies(cookies);
            page = await context.newPage();
            await page.addInitScript("Object.defineProperty(navigator, 'webdriver', {get: () => undefined})");
            shopeeProductBrowserState.context = context;
            shopeeProductBrowserState.page = page;
            shopeeProductBrowserState.cookieKey = cookieKey;
            shopeeProductBrowserState.productKey = '';
        } else if (cookies.length) {
            await context.addCookies(cookies);
        }

        let capturedProductResponse = null;
        const captureResponse = async response => {
            if (capturedProductResponse) return;
            const responseUrl = response.url();
            if (!/shopee\.vn\/api\/(?:v4\/pdp\/get_pc|v[24]\/item\/get|v2\/bundle_deal\/items)/i.test(responseUrl)) return;
            try {
                const data = await response.json();
                if (!data || typeof data !== 'object' || data.error !== 0) return;
                const responseItemIds = getAllObjects(data)
                    .map(value => String(value?.itemid || value?.item_id || ''))
                    .filter(Boolean);
                if (responseItemIds.length && !responseItemIds.includes(String(itemId))) return;
                capturedProductResponse = {
                    success: true,
                    source: `playwright_api_${responseUrl.includes('/bundle_deal/') ? 'bundle_deal_items' : 'product_detail'}`,
                    data
                };
            } catch (error) {}
        };
        page.on('response', captureResponse);
        
        const productKey = `${shopId}:${itemId}`;
        if (shopeeProductBrowserState.productKey !== productKey || !/shopee\.vn\/product\//i.test(page.url() || '')) {
            // Chỉ navigate khi đổi sản phẩm; các lần check cùng link dùng lại page đang mở.
            await page.goto(`https://shopee.vn/product/${shopId}/${itemId}`, { waitUntil: 'domcontentloaded', timeout: 15000 });
            await page.waitForTimeout(Math.max(SHOPEE_PRODUCT_BROWSER_SLEEP_MS, 1500));
            shopeeProductBrowserState.productKey = productKey;
        }

        if (bundleDealId) {
            const bundleData = await page.evaluate(async ({ itemId: anchorItem, bundleDealId: dealId }) => {
                const params = new URLSearchParams({
                    anchor_item: String(anchorItem),
                    bundle_deal_id: String(dealId),
                    from_item: String(anchorItem),
                    item_card_sdk_version: '3',
                    limit: '7',
                    need_recommended_items: 'true',
                    offset: '0',
                    page_scenario: '3',
                    page_source: '1'
                });
                const response = await fetch(`/api/v2/bundle_deal/items/?${params}`, {
                    credentials: 'include',
                    headers: {
                        Accept: '*/*',
                        'X-API-SOURCE': 'pc',
                        'X-Requested-With': 'XMLHttpRequest',
                        'X-Shopee-Language': 'vi'
                    }
                });
                return response.json();
            }, { itemId, bundleDealId }).catch(() => null);

            if (bundleData?.error === 0 && bundleData?.data?.item_cards) {
                page.off('response', captureResponse);
                return { success: true, source: 'playwright_bundle_deal_items', data: bundleData };
            }
        }

        if (capturedProductResponse) {
            page.off('response', captureResponse);
            return capturedProductResponse;
        }

        const browserProductData = await page.evaluate(async ({ shopId: currentShopId, itemId: currentItemId }) => {
            const requests = [
                `/api/v4/pdp/get_pc?shop_id=${encodeURIComponent(currentShopId)}&item_id=${encodeURIComponent(currentItemId)}&detail_level=0`,
                `/api/v2/item/get?shopid=${encodeURIComponent(currentShopId)}&itemid=${encodeURIComponent(currentItemId)}`,
                `/api/v4/item/get?shopid=${encodeURIComponent(currentShopId)}&itemid=${encodeURIComponent(currentItemId)}`
            ];
            const headers = {
                Accept: 'application/json',
                'X-API-SOURCE': 'pc',
                'X-Requested-With': 'XMLHttpRequest',
                'X-Shopee-Language': 'vi'
            };
            for (const url of requests) {
                try {
                    const response = await fetch(url, { credentials: 'include', headers });
                    const data = await response.json();
                    if (data && typeof data === 'object' && data.error === 0 && (data.data || data.item)) {
                        return { url, data };
                    }
                } catch (error) {}
            }
            return null;
        }, { shopId, itemId }).catch(() => null);

        if (browserProductData?.data) {
            page.off('response', captureResponse);
            return { success: true, source: 'playwright_browser_fetch', data: browserProductData.data };
        }

        const html = await page.content();
        const match = html.match(/<script type="text\/mfe-initial-data"[^>]*>(.*?)<\/script>/);
        if (match) {
            const parsed = JSON.parse(match[1]);
            const itemDataObj = parsed.initialState?.item?.items;
            if (itemDataObj) {
                const firstKey = Object.keys(itemDataObj)[0];
                if (firstKey && itemDataObj[firstKey]) {
                    page.off('response', captureResponse);
                    return { success: true, source: 'playwright_product_page', data: { data: itemDataObj[firstKey] } };
                }
            }
        }

        // Shopee có thể hydrate và xóa initial-data; reload đúng một lần để page tự recover.
        await page.reload({ waitUntil: 'domcontentloaded', timeout: 15000 });
        await page.waitForTimeout(Math.max(SHOPEE_PRODUCT_BROWSER_SLEEP_MS, 1500));
        if (capturedProductResponse) {
            page.off('response', captureResponse);
            return capturedProductResponse;
        }
        const retryHtml = await page.content().catch(() => '');
        const retryMatch = retryHtml.match(/<script type="text\/mfe-initial-data"[^>]*>(.*?)<\/script>/);
        if (retryMatch) {
            try {
                const parsed = JSON.parse(retryMatch[1]);
                const itemDataObj = parsed.initialState?.item?.items;
                const firstKey = itemDataObj ? Object.keys(itemDataObj)[0] : '';
                if (firstKey && itemDataObj[firstKey]) {
                    page.off('response', captureResponse);
                    return { success: true, source: 'playwright_product_page_reload', data: { data: itemDataObj[firstKey] } };
                }
            } catch (error) {}
        }
        page.off('response', captureResponse);
        return { success: false, error: 'Playwright không trích xuất được dữ liệu trong HTML' };
    } catch (e) {
        if (shopeeProductBrowserState.page?.isClosed()) {
            shopeeProductBrowserState.page = null;
        }
        return { success: false, error: compactBrowserLaunchError(e) };
    }
}

async function fetchShopeeProductWithPlaywright(options) {
    const cacheKey = `${options.shopId}:${options.itemId}:${options.bundleDealId || ''}`;
    const cached = shopeeProductBrowserState.dataCache.get(cacheKey);
    if (!options.forceRefresh && cached && Date.now() - cached.cachedAt < SHOPEE_PRODUCT_CACHE_TTL) {
        return { ...cached.result, source: `${cached.result.source}_cache` };
    }
    if (cached) shopeeProductBrowserState.dataCache.delete(cacheKey);

    const task = shopeeProductBrowserState.task
        .catch(() => {})
        .then(async () => {
            let first = null;
            try {
                first = await promiseWithTimeout(
                    fetchShopeeProductWithPlaywrightCore(options),
                    SHOPEE_PRODUCT_BROWSER_TIMEOUT,
                    'Chrome check sản phẩm'
                );
            } catch (error) {
                first = { success: false, error: error.message };
            }
            if (first?.success) return first;

            await resetShopeeProductBrowser();
            try {
                return await promiseWithTimeout(
                    fetchShopeeProductWithPlaywrightCore(options),
                    SHOPEE_PRODUCT_BROWSER_TIMEOUT,
                    'Chrome khởi động lại check sản phẩm'
                );
            } catch (error) {
                await resetShopeeProductBrowser();
                return { success: false, error: `${first?.error || 'Chrome lỗi'} | ${error.message}` };
            }
        });
    shopeeProductBrowserState.task = task.catch(() => {});
    const result = await task;
    if (result?.success) {
        if (shopeeProductBrowserState.dataCache.size >= SHOPEE_PRODUCT_CACHE_MAX) {
            shopeeProductBrowserState.dataCache.delete(shopeeProductBrowserState.dataCache.keys().next().value);
        }
        shopeeProductBrowserState.dataCache.set(cacheKey, { cachedAt: Date.now(), result });
    }
    return result;
}

async function fetchShopeeProductDetail({ shopId, itemId, bundleDealId = '', forceRefresh = false, cookie = '', agent, proxyUrl, referer }) {
    let session = buildShopeeProductCookie(cookie);
    const failures = [];

    // Browser giữ nguyên context/page giữa các lần check, nên ưu tiên trước các request Axios dễ bị 90309999.
    if (playwright && session.cookieStr && session.cookieStr.includes('SPC_ST=')) {
        const pwResult = await fetchShopeeProductWithPlaywright({
            shopId,
            itemId,
            bundleDealId,
            forceRefresh,
            cookieStr: session.cookieStr,
            proxyUrl
        });
        if (pwResult.success) return pwResult;
        failures.push(`playwright_bypass: ${pwResult.error}`);
        return {
            success: false,
            error: failures.join(' | '),
            failures
        };
    }

    if (playwright) {
        return {
            success: false,
            error: 'Cookie sản phẩm thiếu SPC_ST để mở Chrome Shopee',
            failures: ['Cookie sản phẩm thiếu SPC_ST để mở Chrome Shopee']
        };
    }

    session = await warmShopeeProductSession({
        cookie: session.cookieStr,
        agent,
        referer: referer || `https://shopee.vn/product/${shopId}/${itemId}`
    });
    const headersList = [
        makeShopeeProductHeaders(session.cookieStr, session.csrfToken, referer || `https://shopee.vn/product/${shopId}/${itemId}`, 'pc'),
        makeShopeeProductHeaders(session.cookieStr, session.csrfToken, referer || `https://shopee.vn/product/${shopId}/${itemId}`, 'rn')
    ];

    const endpoints = [
        {
            name: 'pdp_get_pc',
            url: 'https://shopee.vn/api/v4/pdp/get_pc',
            params: { shop_id: shopId, item_id: itemId, detail_level: 0 }
        },
        {
            name: 'item_get_v2',
            url: 'https://shopee.vn/api/v2/item/get',
            params: { shopid: shopId, itemid: itemId }
        },
        {
            name: 'item_get_v4',
            url: 'https://shopee.vn/api/v4/item/get',
            params: { shopid: shopId, itemid: itemId }
        }
    ];
    for (const endpoint of endpoints) {
        for (const headers of headersList) {
            try {
                const response = await axios.get(endpoint.url, {
                    params: endpoint.params,
                    headers,
                    httpAgent: agent,
                    httpsAgent: agent,
                    proxy: false,
                    timeout: 15000,
                    validateStatus: () => true
                });

                const data = response.data;
                if (response.status >= 200 && response.status < 300 && data && typeof data === 'object') {
                    if (data.error === 0 || data.data || data.item) {
                        return { success: true, source: endpoint.name, data };
                    }
                    failures.push(`${endpoint.name}: ${data.error_msg || data.error || 'Không có data'}`);
                } else if (response.status === 403 && data?.error) {
                    failures.push(`${endpoint.name}: HTTP 403 (${data.error})`);
                } else {
                    failures.push(`${endpoint.name}: HTTP ${response.status}`);
                }
            } catch (error) {
                failures.push(`${endpoint.name}: ${error.message}`);
            }
        }
    }

    // BYPASS 90309999: Sử dụng Google Translate Proxy để tải HTML và trích xuất SSR State (không bị Datadome chặn)
    try {
        const bypassUrl = `https://translate.google.com/translate?sl=en&tl=vi&u=https://shopee.vn/product/${shopId}/${itemId}`;
        const bypassResponse = await axios.get(bypassUrl, {
            headers: { 'User-Agent': 'Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/147.0.0.0 Safari/537.36' },
            httpAgent: agent,
            httpsAgent: agent,
            proxy: false,
            timeout: 15000,
            validateStatus: () => true
        });

        const html = typeof bypassResponse.data === 'string' ? bypassResponse.data : '';
        const match = html.match(/<script type="text\/mfe-initial-data"[^>]*>(.*?)<\/script>/);
        if (match) {
            const parsed = JSON.parse(match[1]);
            const itemDataObj = parsed.initialState?.item?.items;
            if (itemDataObj) {
                const firstKey = Object.keys(itemDataObj)[0];
                if (firstKey && itemDataObj[firstKey]) {
                    return { success: true, source: 'google_translate_bypass', data: { data: itemDataObj[firstKey] } };
                }
            }
        }
        failures.push('google_translate_bypass: Không tìm thấy JSON trong HTML');
    } catch (error) {
        failures.push(`google_translate_bypass: ${error.message}`);
    }

    return {
        success: false,
        error: failures.length
            ? failures.slice(0, 8).join(' | ')
            : 'Không lấy được dữ liệu sản phẩm',
        failures
    };
}

function normalizeShopeeRatings(payload) {
    const root = payload?.data || payload || {};
    const ratings = Array.isArray(root.ratings) ? root.ratings : [];
    const summary = root.item_rating_summary || root.rating_summary || {};

    return {
        total: getNumericValue(summary.rating_total || summary.total || root.total || root.rating_total) || ratings.length,
        average: getNumericValue(summary.rating_star || summary.rating_average || root.rating_star) || null,
        sample_count: ratings.length
    };
}

async function markProductSessionOk(candidate) {
    if (!candidate?.accountId) return;
    try {
        const AccountModel = getShopeeSessionAccountModel(candidate.accountDbName);
        await AccountModel.updateOne(
            { _id: candidate.accountId },
            {
                $set: {
                    productInspectDisabled: false,
                    productInspectStatus: 'OK',
                    productInspectLastUsedAt: new Date()
                },
                $unset: { productInspectDisabledAt: '' }
            }
        );
    } catch (error) {}
}

function summarizeProductCandidate(candidate, detail, disabled = false) {
    return {
        source: candidate.source,
        account_id: candidate.accountId || '',
        username: candidate.username || '',
        proxy: maskServerProxy(candidate.formattedProxy || ''),
        success: Boolean(detail?.success),
        disabled,
        error: detail?.success ? '' : (detail?.error || detail?.failures?.[0] || 'Không dùng được session này')
    };
}

function maskServerProxy(proxy) {
    if (!proxy) return '';
    return String(proxy).replace(/:\/\/([^:/@]+):([^@]+)@/, '://$1:****@');
}

async function buildShopeeProductCandidates(_req, _input, _fallbackProxy) {
    const selectedEntry = await findSavedShopeeSessionAccount(
        {
            productInspectPrimary: true,
            cookie: /SPC_ST=/i
        },
        { productInspectLastUsedAt: -1, _id: -1 }
    );
    const selected = selectedEntry?.account;
    if (!selected) return [];
    return [{
        source: 'primary_account_direct',
        accountId: selected._id,
        accountDbName: selectedEntry.dbName,
        username: selected.username || '',
        cookie: selected.cookie || '',
        formattedProxy: ''
    }];
}

async function fetchShopeeRatings({ shopId, itemId, cookie = '', agent, referer }) {
    const session = await warmShopeeProductSession({
        cookie,
        agent,
        referer: referer || `https://shopee.vn/product/${shopId}/${itemId}`
    });
    const response = await axios.get('https://shopee.vn/api/v2/item/get_ratings', {
        params: {
            filter: 0,
            flag: 1,
            itemid: itemId,
            limit: 1,
            offset: 0,
            shopid: shopId,
            type: 0
        },
        headers: makeShopeeProductHeaders(session.cookieStr, session.csrfToken, referer || `https://shopee.vn/product/${shopId}/${itemId}`, 'pc'),
        httpAgent: agent,
        httpsAgent: agent,
        proxy: false,
        timeout: 12000,
        validateStatus: () => true
    });

    if (response.status >= 200 && response.status < 300 && response.data && typeof response.data === 'object') {
        return {
            success: true,
            endpoint: 'api/v2/item/get_ratings',
            ...normalizeShopeeRatings(response.data)
        };
    }

    return {
        success: false,
        endpoint: 'api/v2/item/get_ratings',
        error: response.data?.error_msg || `HTTP ${response.status}`
    };
}

async function getShopeeAccountInfo(cookieString, agent) {
    const { cookieStr, csrfToken } = buildShopeeCookie(cookieString);
    const response = await axios.get('https://shopee.vn/api/v4/account/basic/get_account_info', {
        headers: makePasswordLoginHeaders(cookieStr, csrfToken),
        httpAgent: agent,
        httpsAgent: agent,
        proxy: false,
        timeout: 12000,
        validateStatus: () => true
    });

    if (response.data?.error === 0 && response.data?.data) {
        return response.data.data;
    }

    return null;
}

async function loginShopeeWithPassword({ username, password, cookieInput, proxy }) {
    const normalizedCookie = normalizeCookieInput(cookieInput);
    const initialCookies = parseCookieString(normalizedCookie);
    const spcF = getCookieValue(normalizedCookie, 'SPC_F');

    if (!username || !password) {
        return { success: false, error: 'Thiếu username hoặc password' };
    }
    if (!spcF) {
        return { success: false, error: 'Thiếu SPC_F để login bằng mật khẩu' };
    }

    initialCookies.SPC_F = spcF;
    initialCookies.csrftoken = initialCookies.csrftoken || DEFAULT_CSRF_TOKEN;
    initialCookies.language = initialCookies.language || 'vi';

    const hashedPassword = hashPasswordShopee(password);
    const loginReferer = 'https://shopee.vn/buyer/login?next=https%3A%2F%2Fshopee.vn%2F';
    const attempts = [];

    const attemptLogin = async (attemptProxy, proxyLabel) => {
        const attemptCookies = { ...initialCookies };
        const cookieStr = serializeCookies(attemptCookies);
        const agent = getProxyAgent(attemptProxy);
        const attemptBase = {
            identifier: maskShopeeLoginIdentifier(username),
            proxy: proxyLabel,
            proxy_url: maskServerProxy(attemptProxy || ''),
            header: 'pc'
        };
        const payload = {
            username,
            password: hashedPassword,
            support_ivs: true,
            stay_logged_in: false,
            client_identifier: { security_device_fingerprint: spcF }
        };

        try {
            const response = await axios.post('https://shopee.vn/api/v4/account/login_by_password', payload, {
                headers: makePasswordLoginHeaders(cookieStr, attemptCookies.csrftoken, loginReferer),
                httpAgent: agent,
                httpsAgent: agent,
                proxy: false,
                timeout: 18000,
                validateStatus: () => true
            });

            const mergedCookies = mergeSetCookieHeaders({ ...attemptCookies }, response.headers?.['set-cookie']);
            const fullCookie = serializeCookies(mergedCookies);
            const responseError = response.data?.error;

            if (response.status >= 400 || (responseError !== undefined && responseError !== 0)) {
                const summarized = summarizeShopeeLoginError(response.data, response.status);
                attempts.push({
                    ...attemptBase,
                    status: response.status,
                    error_code: summarized.errorCode,
                    error: summarized.errorText
                });
                return {
                    success: false,
                    error: summarized.errorText,
                    error_code: summarized.errorCode,
                    data: response.data,
                    cookie: fullCookie
                };
            }

            if (!getCookieValue(fullCookie, 'SPC_ST')) {
                attempts.push({
                    ...attemptBase,
                    status: response.status,
                    error_code: '',
                    error: 'Không có SPC_ST'
                });
                return {
                    success: false,
                    error: 'Login thành công nhưng Shopee không trả SPC_ST',
                    data: response.data,
                    cookie: fullCookie
                };
            }

            const accountInfo = await getShopeeAccountInfo(fullCookie, agent);
            attempts.push({
                ...attemptBase,
                status: response.status,
                error_code: '0',
                error: ''
            });
            return { success: true, cookie: fullCookie, accountInfo, data: response.data };
        } catch (error) {
            const errorText = error.message || 'Không login được Shopee';
            attempts.push({
                ...attemptBase,
                status: 0,
                error_code: '',
                error: errorText
            });
            return { success: false, error: errorText };
        }
    };

    const first = await attemptLogin(proxy || '', proxy ? 'proxy' : 'direct');
    if (first.success || !proxy || !parseBoolean(process.env.CHANGE_MAIL_LOGIN_RETRY_NO_PROXY, true)) {
        return { ...first, attempts };
    }

    const lastAttempt = attempts[attempts.length - 1] || {};
    const retryable = ['89', '2', '403', '429'].includes(String(first.error_code || lastAttempt.error_code || ''))
        || Number(lastAttempt.status || 0) === 0
        || /proxy|timeout|ECONN|tunnel|socket|Shopee login lỗi 89/i.test(first.error || lastAttempt.error || '');
    if (!retryable) return { ...first, attempts };

    const second = await attemptLogin('', 'direct');
    return { ...second, attempts };
}

async function syncProxyToAccountsWithOrders(formattedProxy, telegramId = null) {
    if (!formattedProxy) return 0;
    const query = {
        ordersSummary: { $exists: true, $ne: [] }
    };
    if (telegramId) query.telegramId = String(telegramId);

    const result = await Account.updateMany(
        query,
        { $set: { proxy: formattedProxy, proxySource: 'manual', proxyAssignedAt: new Date() } }
    );
    return result.modifiedCount || result.nModified || 0;
}

// ================= BOT/API: CHECK LIÊN KẾT SHOPEE + ĐỔI EMAIL =================
function delay(ms) {
    return new Promise(resolve => setTimeout(resolve, ms));
}

function racePendingWithDeadline(pending, deadline) {
    const remaining = Math.max(0, deadline - Date.now());
    if (remaining <= 0) return Promise.resolve({ timedOut: true });
    return Promise.race([
        ...pending.map((promise, index) => promise.then(value => ({ index, value }))),
        delay(remaining).then(() => ({ timedOut: true }))
    ]);
}

function detachPending(pending) {
    for (const promise of pending) Promise.resolve(promise).catch(() => {});
}

function parseBoolean(value, defaultValue = false) {
    if (value === undefined || value === null || value === '') return defaultValue;
    if (typeof value === 'boolean') return value;
    return /^(1|true|yes|y|on)$/i.test(String(value).trim());
}

function clampNumber(value, min, max, fallback) {
    const num = Number(value);
    if (!Number.isFinite(num)) return fallback;
    return Math.min(max, Math.max(min, num));
}

function maskEmailAddress(email) {
    const value = String(email || '').trim();
    const at = value.indexOf('@');
    if (at <= 0) return value;
    const name = value.slice(0, at);
    return `${name.slice(0, 2)}***${value.slice(at)}`;
}

function normalizeShopeeAccountPhone(value) {
    const digits = String(value || '').replace(/\D/g, '');
    if (!digits) return '';
    if (/^84[35789]\d{8}$/.test(digits)) return digits;
    if (/^0[35789]\d{8}$/.test(digits)) return `84${digits.slice(1)}`;
    if (/^[35789]\d{8}$/.test(digits)) return `84${digits}`;
    return '';
}

function normalizeShopeeAccountLookupInput(input = {}) {
    const raw = String(input.target || input.input || input.value || input.q || input.phone || input.username || input.email || '').trim();
    const payload = {
        username: '',
        phone: '',
        email: '',
        scenario: 3,
        client_type: 1,
        support_login_methods: [1, 2, 4, 5, 7, 9, 11, 12, 13, 14]
    };

    if (input.email || raw.includes('@')) {
        payload.email = String(input.email || raw).trim();
        return { raw: payload.email, type: 'email', payload };
    }

    if (input.phone || /^[+\d\s().-]+$/.test(raw)) {
        const phone = normalizeShopeeAccountPhone(input.phone || raw);
        if (phone) {
            payload.phone = phone;
            return { raw: String(input.phone || raw).trim(), type: 'phone', payload };
        }
    }

    payload.username = String(input.username || raw).trim();
    return { raw: payload.username, type: 'username', payload };
}

function shopeeAccountCheckCacheKey(lookup) {
    if (lookup?.type === 'phone') return `phone:${String(lookup?.payload?.phone || lookup?.raw || '').trim()}`;
    if (lookup?.type === 'email') return `email:${String(lookup?.payload?.email || lookup?.raw || '').trim().toLowerCase()}`;
    return `username:${String(lookup?.payload?.username || lookup?.raw || '').trim().toLowerCase()}`;
}

function isPartialShopeeAccountCheck(data) {
    const result = data?.result || data || {};
    return Boolean(result.partial || result.fast_status);
}

function getCachedShopeeAccountCheck(lookup, options = {}) {
    return null;
    if (SHOPEE_ACCOUNT_CHECK_CACHE_TTL <= 0) return null;
    const key = shopeeAccountCheckCacheKey(lookup);
    const cached = shopeeAccountCheckCache.get(key);
    if (!cached) return null;
    if (Date.now() - cached.ts > SHOPEE_ACCOUNT_CHECK_CACHE_TTL * 1000) {
        shopeeAccountCheckCache.delete(key);
        return null;
    }
    if (options.requireFull && isPartialShopeeAccountCheck(cached.data)) return null;
    return { ...cached.data, cached: true };
}

async function getPersistedShopeeAccountCheck(lookup, options = {}) {
    return null;
    if (SHOPEE_ACCOUNT_CHECK_DB_CACHE_TTL <= 0) return null;
    try {
        const key = shopeeAccountCheckCacheKey(lookup);
        const cached = await ShopeeAccountLookupCache.findOne({
            key,
            expiresAt: { $gt: new Date() }
        }).lean();
        if (!cached?.data?.success) return null;
        if (options.requireFull && isPartialShopeeAccountCheck(cached.data)) return null;
        const data = { ...cached.data, cached: 'db' };
        setCachedShopeeAccountCheck(lookup, data);
        return data;
    } catch (error) {
        return null;
    }
}

function setCachedShopeeAccountCheck(lookup, data) {
    return;
    if (SHOPEE_ACCOUNT_CHECK_CACHE_TTL <= 0 || !data?.success) return;
    const key = shopeeAccountCheckCacheKey(lookup);
    const existing = shopeeAccountCheckCache.get(key);
    if (existing?.data && !isPartialShopeeAccountCheck(existing.data) && isPartialShopeeAccountCheck(data)) {
        return;
    }
    if (shopeeAccountCheckCache.size > 500) {
        const oldest = [...shopeeAccountCheckCache.entries()]
            .sort((left, right) => left[1].ts - right[1].ts)
            .slice(0, 100);
        for (const [key] of oldest) shopeeAccountCheckCache.delete(key);
    }
    shopeeAccountCheckCache.set(key, {
        ts: Date.now(),
        data: JSON.parse(JSON.stringify(data))
    });
}

async function setPersistedShopeeAccountCheck(lookup, data) {
    return;
    if (SHOPEE_ACCOUNT_CHECK_DB_CACHE_TTL <= 0 || !data?.success) return;
    try {
        const key = shopeeAccountCheckCacheKey(lookup);
        await ShopeeAccountLookupCache.updateOne(
            { key },
            {
                $set: {
                    key,
                    data: JSON.parse(JSON.stringify(data)),
                    partial: isPartialShopeeAccountCheck(data),
                    updatedAt: new Date(),
                    expiresAt: new Date(Date.now() + SHOPEE_ACCOUNT_CHECK_DB_CACHE_TTL * 1000)
                }
            },
            { upsert: true }
        );
    } catch (error) {}
}

function rememberShopeeAccountCheck(lookup, data) {
    return;
    setCachedShopeeAccountCheck(lookup, data);
    setPersistedShopeeAccountCheck(lookup, data).catch(() => {});
}

function buildShopeeAccountExistPayload(lookup) {
    const payload = { scenario: Number(lookup?.payload?.scenario || 3) };
    if (lookup?.type === 'email') payload.email = String(lookup.payload.email || '').trim();
    else if (lookup?.type === 'phone') payload.phone = String(lookup.payload.phone || '').trim();
    else payload.username = String(lookup?.payload?.username || lookup?.raw || '').trim();
    return payload;
}

function isPlaceholderMask(value) {
    const text = String(value || '').trim();
    return text === '***' || text === '**' || text === '*' || (text.length <= 4 && text.includes('*') && !text.includes('@'));
}

function pickMask(...values) {
    for (const value of values) {
        if (value === undefined || value === null) continue;
        const text = String(value).trim();
        if (text.length > 2) return text;
    }
    return '';
}

function betterMask(current, candidate) {
    const left = String(current || '').trim();
    const right = String(candidate || '').trim();
    if (!right) return left;
    if (!left) return right;
    if (isPlaceholderMask(left) && !isPlaceholderMask(right)) return right;
    if (isPlaceholderMask(right) && !isPlaceholderMask(left)) return left;
    if (right.includes('@') && !left.includes('@')) return right;
    if (right.length > left.length) return right;
    return left;
}

function findMaskedEmailDeep(obj, depth = 0) {
    if (depth > 12 || obj === undefined || obj === null) return '';
    if (typeof obj === 'string') {
        const text = obj.trim();
        if (text.includes('@') && (text.includes('*') || text.includes('.')) && text.length >= 6) return text;
        return '';
    }
    if (Array.isArray(obj)) {
        for (const item of obj) {
            const found = findMaskedEmailDeep(item, depth + 1);
            if (found) return found;
        }
        return '';
    }
    if (typeof obj === 'object') {
        for (const key of ['masked_email', 'email', 'email_mask', 'maskedEmail']) {
            if (Object.prototype.hasOwnProperty.call(obj, key)) {
                const found = pickMask(obj[key]) || findMaskedEmailDeep(obj[key], depth + 1);
                if (found) return found;
            }
        }
        for (const value of Object.values(obj)) {
            const found = findMaskedEmailDeep(value, depth + 1);
            if (found) return found;
        }
    }
    return '';
}

function normalizeLoginMethodIds(methods) {
    if (!Array.isArray(methods)) return [];
    return methods
        .map(item => Number(typeof item === 'object' ? (item.id || item.method || item.login_method || item.type) : item))
        .filter(Number.isFinite);
}

function extractShopeeAccountContacts(step1, step2, step1Scenario1) {
    const data = step1 && typeof step1.data === 'object' ? step1.data : (step1 || {});
    const user = data?.user || {};
    let phone = pickMask(data?.masked_phone, data?.phone, user?.masked_phone, user?.phone);
    let email = pickMask(data?.masked_email, data?.email, user?.masked_email, user?.email);
    let methods = [];

    if (step2) {
        const detail = step2.data || {};
        if (detail && typeof detail === 'object') {
            phone = betterMask(phone, pickMask(detail.masked_phone, detail.phone));
            email = betterMask(email, pickMask(detail.masked_email, detail.email));
            methods = normalizeLoginMethodIds(detail.login_methods || []);
            if (!email || isPlaceholderMask(email)) {
                email = betterMask(email, findMaskedEmailDeep(detail));
            }
        }
    }

    if (!email || isPlaceholderMask(email)) {
        email = betterMask(email, findMaskedEmailDeep(data) || findMaskedEmailDeep(step1));
    }

    if (step1Scenario1?.error === 0) {
        const s1 = step1Scenario1.data || {};
        email = betterMask(email, pickMask(s1.masked_email));
        const scenarioPhone = pickMask(s1.masked_phone);
        if (scenarioPhone) phone = phone ? betterMask(phone, scenarioPhone) : scenarioPhone;
    }

    return { phone, email, login_methods: methods };
}

function maskShopeeUsername(username) {
    const value = String(username || '');
    if (value.length < 2) return value;
    return `${value[0]}*****${value[value.length - 1]}`;
}

function isShopeeAccountRecoverable(status, accountBannedMsg, maskedPhone, maskedEmail, portrait, step2Error) {
    const normalizedStatus = Number(status);
    const hasMask = Boolean(pickMask(maskedPhone) || pickMask(maskedEmail));
    if (hasMask) return true;
    if (normalizedStatus === 1) return true;
    if (normalizedStatus === 2 && /F02/i.test(String(accountBannedMsg || ''))) {
        if (portrait) return true;
        if (Number(step2Error) === 3) return true;
    }
    return false;
}

function getDecodedCookieValue(cookieStr, name) {
    const value = getCookieValue(cookieStr, name);
    if (!value) return '';
    try {
        return decodeURIComponent(value);
    } catch (error) {
        return value;
    }
}

function makeShopeeAccountHeaders(cookieStr, csrfToken, apiSource = 'pc', withRn = false, style = 'full') {
    const android = style === 'android';
    const minimal = style === 'minimal';
    const headers = {
        Accept: 'application/json',
        'Content-Type': minimal ? 'application/json' : 'application/json;charset=UTF-8',
        'Accept-Language': 'vi-VN,vi;q=0.9,en-US;q=0.8,en;q=0.7',
        'User-Agent': android
            ? 'Android app Shopee appver=28320 app_type=1'
            : withRn
            ? 'Shopee/31200 (iPhone17,3; iOS 18.1; Scale/3.00) iPhone 17 Pro Max'
            : 'Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/147.0.0.0 Safari/537.36',
        Cookie: cookieStr,
        Origin: 'https://shopee.vn',
        Referer: 'https://shopee.vn/buyer/login',
        'X-CSRFToken': csrfToken,
        'X-Csrftoken': csrfToken,
        'x-api-source': apiSource,
        'X-API-SOURCE': apiSource,
        'x-shopee-language': 'vi',
        'X-Shopee-Language': 'vi',
        'x-requested-with': withRn || android ? 'com.shopee.vn' : 'XMLHttpRequest'
    };

    if (!minimal) {
        headers['Cache-Control'] = 'no-cache';
        headers.Pragma = 'no-cache';
        headers['x-sz-sdk-version'] = '1.12.38';
        headers['Sec-Fetch-Dest'] = 'empty';
        headers['Sec-Fetch-Mode'] = 'cors';
        headers['Sec-Fetch-Site'] = 'same-origin';
        headers['sec-ch-ua'] = withRn || android
            ? '"Not.A/Brand";v="8", "Chromium";v="147"'
            : '"Google Chrome";v="147", "Not.A/Brand";v="8", "Chromium";v="147"';
        headers['sec-ch-ua-mobile'] = withRn || android ? '?1' : '?0';
        headers['sec-ch-ua-platform'] = android ? '"Android"' : (withRn ? '"iOS"' : '"Windows"');
        headers.Priority = 'u=1, i';

        const webUniqueCcd = getDecodedCookieValue(cookieStr, 'shopee_webUnique_ccd')
            || getDecodedCookieValue(cookieStr, 'shopee_webunique_ccd')
            || getDecodedCookieValue(cookieStr, 'af-ac-enc-sz-token');
        if (webUniqueCcd) headers['af-ac-enc-sz-token'] = webUniqueCcd;

        for (const headerKey of ['af-ac-enc-dat', 'd-nonptcha-sync', 'x-sap-ri', 'x-sap-sec']) {
            const headerValue = getDecodedCookieValue(cookieStr, headerKey);
            if (headerValue) headers[headerKey] = headerValue;
        }
    }

    return headers;
}

function makeShopeeAccountHeaderVariants(cookieStr, csrfToken) {
    return [
        { name: 'rn_ios', headers: makeShopeeAccountHeaders(cookieStr, csrfToken, 'rn', true, 'full') },
        { name: 'android', headers: makeShopeeAccountHeaders(cookieStr, csrfToken, 'rn', true, 'android') },
        { name: 'pc_full', headers: makeShopeeAccountHeaders(cookieStr, csrfToken, 'pc', false, 'full') },
        { name: 'pc_minimal', headers: makeShopeeAccountHeaders(cookieStr, csrfToken, 'pc', false, 'minimal') }
    ];
}

function isShopeeSecurityError(data) {
    const errorCode = String(data?.error ?? data?.error_code ?? '');
    const message = String(data?.error_msg || data?.message || data?.msg || '');
    return ['401', '403', '90309999', 'non_json', 'empty_json'].includes(errorCode)
        || /HTTP\s*40[13]|90309999|anti|captcha|forbidden|deny|blocked|không trả JSON|HTML\/captcha/i.test(message);
}

function isShopeeBrowserRetryable(detail) {
    const message = String(detail?.error || detail?.raw?.step1?.error || detail?.raw?.step1?.error_msg || '');
    return /90309999|HTTP\s*40[13]|captcha|forbidden|blocked|deny|Failed to fetch|fetch failed|request_failed|ERR_|INSUFFICIENT_RESOURCES|browser_origin|Execution context was destroyed|navigation|Target page.*closed|context.*closed|browser has been closed|browser.*closed/i.test(message);
}

function ensureShopeeAccountCookieDefaults(cookieStr, csrfToken) {
    const cookieMap = parseCookieString(cookieStr);
    const resolvedCsrf = csrfToken || cookieMap.csrftoken || crypto.randomBytes(16).toString('hex');
    if (!cookieMap.csrftoken) cookieMap.csrftoken = resolvedCsrf;
    if (!cookieMap.language) cookieMap.language = 'vi';
    return {
        cookieStr: serializeCookies(cookieMap),
        csrfToken: cookieMap.csrftoken || resolvedCsrf
    };
}

const COOKIE_ATTRIBUTE_NAMES = new Set(['max-age', 'expires', 'path', 'domain', 'secure', 'httponly', 'samesite']);
const SHOPEE_SECURITY_COOKIE_KEYS = [
    'SPC_ST',
    'SPC_F',
    'csrftoken',
    'shopee_webUnique_ccd',
    'shopee_webunique_ccd',
    'af-ac-enc-sz-token',
    'af-ac-enc-dat',
    'd-nonptcha-sync',
    'x-sap-ri',
    'x-sap-sec'
];

const SHOPEE_ACCOUNT_STEALTH_INIT_SCRIPT = `
(() => {
  try {
    // 1. Ẩn webdriver
    Object.defineProperty(navigator, 'webdriver', { get: () => undefined });
    delete navigator.__proto__.webdriver;

    // 2. Languages thực tế của người dùng VN
    Object.defineProperty(navigator, 'languages', { get: () => ['vi-VN', 'vi', 'en-US', 'en'] });
    Object.defineProperty(navigator, 'language', { get: () => 'vi-VN' });

    // 3. Plugins giả lập trình duyệt thật
    const makePlugin = (name, filename, mimeTypes) => {
      const plugin = { name, filename, description: name, length: mimeTypes.length };
      mimeTypes.forEach((mt, i) => { plugin[i] = mt; });
      plugin[Symbol.iterator] = Array.prototype[Symbol.iterator].bind(mimeTypes);
      return plugin;
    };
    const fakeMimeType = (type, suffixes, description) => ({ type, suffixes, description, enabledPlugin: null });
    const plugins = [
      makePlugin('Chrome PDF Plugin', 'internal-pdf-viewer', [fakeMimeType('application/x-google-chrome-pdf', 'pdf', 'Portable Document Format')]),
      makePlugin('Chrome PDF Viewer', 'mhjfbmdgcfjbbpaeojofohoefgiehjai', [fakeMimeType('application/pdf', 'pdf', 'Portable Document Format')]),
      makePlugin('Native Client', 'internal-nacl-plugin', [fakeMimeType('application/x-nacl', '', 'Native Client Executable'), fakeMimeType('application/x-pnacl', '', 'Portable Native Client Executable')])
    ];
    Object.defineProperty(navigator, 'plugins', { get: () => { const pl = Object.create(PluginArray.prototype); plugins.forEach((p, i) => { pl[i] = p; }); pl.length = plugins.length; pl[Symbol.iterator] = Array.prototype[Symbol.iterator].bind(plugins); return pl; } });
    Object.defineProperty(navigator, 'mimeTypes', { get: () => { const mt = Object.create(MimeTypeArray.prototype); mt.length = 3; return mt; } });

    // 4. Hardware concurrency và memory
    Object.defineProperty(navigator, 'hardwareConcurrency', { get: () => 8 });
    Object.defineProperty(navigator, 'deviceMemory', { get: () => 8 });

    // 5. Chrome object đầy đủ
    if (!window.chrome) window.chrome = {};
    window.chrome.runtime = window.chrome.runtime || {
      PlatformOs: { MAC: 'mac', WIN: 'win', ANDROID: 'android', CROS: 'cros', LINUX: 'linux', OPENBSD: 'openbsd' },
      PlatformArch: { ARM: 'arm', X86_32: 'x86-32', X86_64: 'x86-64' },
      RequestUpdateCheckStatus: { THROTTLED: 'throttled', NO_UPDATE: 'no_update', UPDATE_AVAILABLE: 'update_available' },
      OnInstalledReason: { INSTALL: 'install', UPDATE: 'update', CHROME_UPDATE: 'chrome_update', SHARED_MODULE_UPDATE: 'shared_module_update' },
      OnRestartRequiredReason: { APP_UPDATE: 'app_update', OS_UPDATE: 'os_update', PERIODIC: 'periodic' }
    };
    window.chrome.app = window.chrome.app || { isInstalled: false, getDetails: () => null, getIsInstalled: () => false, runningState: () => 'cannot_run' };
    window.chrome.csi = window.chrome.csi || function() { return { startE: Date.now(), onloadT: Date.now() + 300, pageT: 3000, tran: 15 }; };
    window.chrome.loadTimes = window.chrome.loadTimes || function() { return { commitLoadTime: Date.now()/1000, connectionInfo: 'h2', finishDocumentLoadTime: Date.now()/1000+0.3, finishLoadTime: Date.now()/1000+0.5, firstPaintAfterLoadTime: 0, firstPaintTime: Date.now()/1000+0.1, navigationType: 'Other', npnNegotiatedProtocol: 'h2', requestTime: Date.now()/1000-0.3, startLoadTime: Date.now()/1000-0.2, wasAlternateProtocolAvailable: false, wasFetchedViaSpdy: true, wasNpnNegotiated: true }; };

    // 6. Permissions API không leak automation
    const origQuery = window.navigator.permissions && window.navigator.permissions.query;
    if (origQuery) {
      window.navigator.permissions.query = (params) => {
        if (params.name === 'notifications') return Promise.resolve({ state: Notification.permission });
        if (params.name === 'midi' || params.name === 'camera' || params.name === 'microphone') return Promise.resolve({ state: 'prompt' });
        return origQuery.call(navigator.permissions, params);
      };
    }

    // 7. WebGL fingerprint nhất quán — tránh DataDome detect headless
    try {
      const getParam = WebGLRenderingContext.prototype.getParameter;
      WebGLRenderingContext.prototype.getParameter = function(parameter) {
        if (parameter === 37445) return 'Google Inc. (Intel)';
        if (parameter === 37446) return 'ANGLE (Intel, Intel(R) UHD Graphics 620 Direct3D11 vs_5_0 ps_5_0, D3D11)';
        if (parameter === 3379) return 16384;
        if (parameter === 34921) return 16;
        if (parameter === 36347) return 1024;
        if (parameter === 36348) return 30;
        return getParam.call(this, parameter);
      };
      const getParam2 = WebGL2RenderingContext && WebGL2RenderingContext.prototype.getParameter;
      if (getParam2) {
        WebGL2RenderingContext.prototype.getParameter = function(parameter) {
          if (parameter === 37445) return 'Google Inc. (Intel)';
          if (parameter === 37446) return 'ANGLE (Intel, Intel(R) UHD Graphics 620 Direct3D11 vs_5_0 ps_5_0, D3D11)';
          return getParam2.call(this, parameter);
        };
      }
    } catch(e) {}

    // 8. Screen và window size thực tế
    try {
      Object.defineProperty(screen, 'colorDepth', { get: () => 24 });
      Object.defineProperty(screen, 'pixelDepth', { get: () => 24 });
    } catch(e) {}

    // 9. Ẩn automation trong toString
    const origFnToString = Function.prototype.toString;
    Function.prototype.toString = function() {
      if (this === Function.prototype.toString) return 'function toString() { [native code] }';
      return origFnToString.call(this);
    };

    // 10. iframe contentWindow không bị detect
    try {
      const origGetter = Object.getOwnPropertyDescriptor(HTMLIFrameElement.prototype, 'contentWindow');
      Object.defineProperty(HTMLIFrameElement.prototype, 'contentWindow', {
        get: function() {
          const win = origGetter.get.call(this);
          if (!win) return win;
          try { Object.defineProperty(win, 'navigator', { value: navigator }); } catch(e) {}
          return win;
        }
      });
    } catch(e) {}

  } catch (e) {}
})();
`;

function shopeeCookieSecurityScore(cookieStr) {
    const cookieMap = parseCookieString(cookieStr);
    const lowerKeys = new Set(Object.keys(cookieMap).map(key => key.toLowerCase()));
    return SHOPEE_SECURITY_COOKIE_KEYS.filter(key => lowerKeys.has(key.toLowerCase())).length;
}

function playwrightCookiesFromString(cookieStr) {
    const cookies = [];
    const cookieMap = parseCookieString(cookieStr);
    for (const [name, value] of Object.entries(cookieMap)) {
        const cleanName = String(name || '').trim();
        if (!cleanName || COOKIE_ATTRIBUTE_NAMES.has(cleanName.toLowerCase()) || value === undefined || value === null) continue;
        cookies.push({
            name: cleanName,
            value: String(value),
            url: 'https://shopee.vn'
        });
    }
    return cookies;
}

function shopeeAccountPageKey(proxyUrl, cookieStr) {
    const cookieMap = parseCookieString(cookieStr);
    const stableToken = cookieMap.SPC_ST || cookieMap.SPC_EC || cookieMap.SPC_U || cookieStr;
    return crypto.createHash('sha1').update(`${proxyUrl || ''}|${stableToken}`).digest('hex');
}

async function closeShopeeAccountPageEntry(entry) {
    if (!entry) return;
    try {
        if (entry.context) await entry.context.close().catch(() => {});
    } catch (error) {}
}

async function closeShopeeAccountPagePool() {
    const entries = [...shopeeAccountPagePool.values()];
    shopeeAccountPagePool.clear();
    await Promise.all(entries.map(entry => closeShopeeAccountPageEntry(entry)));
}

function isBrowserClosedError(error) {
    return /Target page.*closed|Target page, context or browser has been closed|context.*closed|browser has been closed|browser.*closed|Target closed/i.test(
        String(error?.message || error || '')
    );
}

function isShopeeBrowserOrigin(url = '') {
    try {
        return /(^|\.)shopee\.vn$/i.test(new URL(String(url || '')).hostname);
    } catch (error) {
        return false;
    }
}

function shopeeAccountGotoTimeoutMs() {
    const configured = Number(SHOPEE_ACCOUNT_BROWSER_TIMEOUT || 0);
    return Number.isFinite(configured) && configured > 0 ? configured : 8000;
}

async function openShopeeAccountOrigin(page, originUrls = SHOPEE_ACCOUNT_BROWSER_ORIGIN_URLS) {
    if (!page || page.isClosed()) throw new Error('browser_origin_page_closed');
    if (isShopeeBrowserOrigin(page.url())) return true;
    const urls = [
        ...(Array.isArray(originUrls) ? originUrls : []),
        'https://shopee.vn/api/v4/account/basic/check_account_exist',
        'https://shopee.vn/'
    ].map(url => String(url || '').trim()).filter(Boolean);
    const seen = new Set();
    let lastOriginError = '';
    for (const url of urls) {
        if (seen.has(url)) continue;
        seen.add(url);
        if (page.isClosed()) break;
        try {
            await page.goto(url, {
                waitUntil: 'domcontentloaded',
                timeout: shopeeAccountGotoTimeoutMs()
            });
            // Đợi DataDome JS inject security cookies vào browser
            if (!page.isClosed()) {
                // Đợi network idle để scripts của DataDome/Shopee chạy xong
                await page.waitForLoadState('networkidle', { timeout: 5000 }).catch(() => {});
                await page.waitForTimeout(1200).catch(() => {});
            }
            if (!page.isClosed() && isShopeeBrowserOrigin(page.url())) return true;
        } catch (error) {
            lastOriginError = error.message || String(error);
            if (!page.isClosed() && isShopeeBrowserOrigin(page.url())) return true;
        }
    }
    throw new Error(page.isClosed()
        ? 'browser_origin_page_closed'
        : `browser_origin_unreachable:${String(lastOriginError || page.url() || 'unknown').slice(0, 180)}`);
}

async function settleShopeeAccountPage(page, timeoutMs = SHOPEE_ACCOUNT_BROWSER_SETTLE_TIMEOUT) {
    if (!page || page.isClosed() || !timeoutMs || timeoutMs <= 0) return;
    const deadline = Date.now() + Math.max(0, timeoutMs);
    const pollMs = Math.max(80, Math.min(750, SHOPEE_ACCOUNT_BROWSER_SETTLE_POLL || 200));
    while (Date.now() < deadline && !page.isClosed()) {
        try {
            const hasSecurityToken = await page.evaluate(() => {
                return /(?:^|;\s*)(shopee_webUnique_ccd|shopee_webunique_ccd)=/i.test(document.cookie || '');
            });
            if (hasSecurityToken) return;
        } catch (error) {}
        await page.waitForTimeout(Math.min(pollMs, Math.max(0, deadline - Date.now()))).catch(() => {});
    }
}

async function lightRefreshShopeeAccountPage(page) {
    if (!page || page.isClosed()) return;
    await openShopeeAccountOrigin(page).catch(() => {});
    await page.evaluate(() => window.stop()).catch(() => {});
}

function getShopeeAccountStepError(step = {}) {
    return String(step?.error_msg || step?.message || step?.error || '');
}

function isShopeeAccountBrowserApiRetryable(api = {}) {
    const step1 = api?.step1 || {};
    const text = `${getShopeeAccountStepError(step1)} ${step1?.http_status || ''}`;
    return /90309999|HTTP\s*40[13]|\b40[13]\b|captcha|forbidden|blocked|deny|browser_fetch_timeout|request_failed|failed to fetch|ERR_/i.test(text);
}

async function resetShopeeAccountBrowser(proxyUrl = '') {
    // Không reset khi có concurrent requests đang dùng browser — tránh crash các requests khác
    if (shopeeAccountBrowserState.activeChecks > 0) {
        // Chỉ dọn page pool bị lỗi, không đóng browser
        pruneShopeeAccountPagePool();
        return;
    }
    await closeShopeeAccountPagePool();
    const browser = shopeeAccountBrowserState.browser;
    if (browser && (!proxyUrl || shopeeAccountBrowserState.proxyUrl === proxyUrl)) {
        await browser.close().catch(() => {});
        shopeeAccountBrowserState.browser = null;
        shopeeAccountBrowserState.proxyUrl = '';
    }
}

function pruneShopeeAccountPagePool() {
    if (!SHOPEE_ACCOUNT_BROWSER_PAGE_TTL || SHOPEE_ACCOUNT_BROWSER_PAGE_TTL <= 0) return;
    const now = Date.now();
    for (const [key, entry] of shopeeAccountPagePool.entries()) {
        const closed = !entry.page || entry.page.isClosed();
        const expired = !entry.busy && now - (entry.lastUsed || 0) > SHOPEE_ACCOUNT_BROWSER_PAGE_TTL;
        if (!closed && !expired) continue;
        shopeeAccountPagePool.delete(key);
        closeShopeeAccountPageEntry(entry).catch(() => {});
    }
    enforceShopeeAccountPagePoolLimit();
}

function enforceShopeeAccountPagePoolLimit(preferKeepKey = '') {
    if (shopeeAccountPagePool.size <= SHOPEE_ACCOUNT_BROWSER_PAGE_POOL_MAX) return;
    const entries = [...shopeeAccountPagePool.entries()]
        .filter(([key, entry]) => key !== preferKeepKey && !entry.busy)
        .sort((left, right) => (left[1].lastUsed || 0) - (right[1].lastUsed || 0));
    for (const [key, entry] of entries) {
        if (shopeeAccountPagePool.size <= SHOPEE_ACCOUNT_BROWSER_PAGE_POOL_MAX) break;
        shopeeAccountPagePool.delete(key);
        closeShopeeAccountPageEntry(entry).catch(() => {});
    }
}

async function createShopeeAccountPageEntry(browser, proxyUrl, session, key = '', pooled = false, originUrls = SHOPEE_ACCOUNT_BROWSER_ORIGIN_URLS) {
    const capturedHeaders = {};
    const context = await browser.newContext({
        userAgent: 'Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/147.0.0.0 Safari/537.36',
        viewport: { width: 1366, height: 768 },
        locale: 'vi-VN',
        timezoneId: 'Asia/Ho_Chi_Minh',
        ignoreHTTPSErrors: true,
        extraHTTPHeaders: {
            'Accept-Language': 'vi-VN,vi;q=0.9,en-US;q=0.8,en;q=0.7',
            'sec-ch-ua': '"Chromium";v="147", "Not.A/Brand";v="24", "Google Chrome";v="147"',
            'sec-ch-ua-mobile': '?0',
            'sec-ch-ua-platform': '"Windows"'
        }
    });
    await context.route('**/*', route => {
        const type = route.request().resourceType();
        if (['image', 'media', 'font'].includes(type) && !route.request().isNavigationRequest()) {
            return route.abort().catch(() => {});
        }
        return route.continue().catch(() => {});
    });
    const cookies = playwrightCookiesFromString(session.cookieStr);
    if (cookies.length) await context.addCookies(cookies);

    const page = await context.newPage();
    page.on('request', request => {
        try {
            const url = request.url();
            if (!/shopee\.vn\/api\/v4\//i.test(url)) return;
            const headers = request.headers();
            for (const headerKey of ['af-ac-enc-dat', 'af-ac-enc-sz-token', 'd-nonptcha-sync', 'x-sap-ri', 'x-sap-sec']) {
                if (headers[headerKey]) capturedHeaders[headerKey] = headers[headerKey];
            }
        } catch (error) {}
    });
    await page.addInitScript(SHOPEE_ACCOUNT_STEALTH_INIT_SCRIPT);
    await openShopeeAccountOrigin(page, originUrls);
    return {
        key,
        pooled,
        busy: true,
        lastUsed: Date.now(),
        context,
        page,
        capturedHeaders
    };
}

async function acquireShopeeAccountPage(browser, proxyUrl, session, originUrls = SHOPEE_ACCOUNT_BROWSER_ORIGIN_URLS) {
    pruneShopeeAccountPagePool();
    if (!SHOPEE_ACCOUNT_BROWSER_PAGE_REUSE) {
        return createShopeeAccountPageEntry(browser, proxyUrl, session, '', false, originUrls);
    }

    const key = shopeeAccountPageKey(proxyUrl, session.cookieStr);
    const existing = shopeeAccountPagePool.get(key);
    if (existing && !existing.busy && existing.page && !existing.page.isClosed()) {
        existing.busy = true;
        existing.lastUsed = Date.now();
        return existing;
    }
    if (existing && existing.busy && existing.page && !existing.page.isClosed()) {
        return createShopeeAccountPageEntry(browser, proxyUrl, session, '', false, originUrls);
    }
    if (existing && (!existing.page || existing.page.isClosed())) {
        shopeeAccountPagePool.delete(key);
        await closeShopeeAccountPageEntry(existing);
    }

    const entry = await createShopeeAccountPageEntry(browser, proxyUrl, session, key, true, originUrls);
    shopeeAccountPagePool.set(key, entry);
    enforceShopeeAccountPagePoolLimit(key);
    return entry;
}

async function exportShopeeAccountBrowserCookie(context, page, baseCookie, capturedHeaders = {}) {
    const cookieMap = parseCookieString(baseCookie);
    try {
        const browserCookies = await context.cookies();
        for (const cookie of browserCookies || []) {
            if (cookie?.name && cookie?.value) cookieMap[cookie.name] = String(cookie.value);
        }
    } catch (error) {}
    try {
        const documentCookie = await page.evaluate(() => document.cookie || '');
        Object.assign(cookieMap, parseCookieString(documentCookie));
    } catch (error) {}
    for (const [key, value] of Object.entries(capturedHeaders || {})) {
        if (!value) continue;
        if (key === 'af-ac-enc-sz-token') cookieMap.shopee_webUnique_ccd ||= String(value);
        cookieMap[key] = String(value);
    }
    cookieMap.language ||= 'vi';
    return serializeCookies(cookieMap);
}

async function persistShopeeAccountHydratedCookie(candidate, browserCookie) {
    if (!candidate?.accountId || !browserCookie || !String(browserCookie).includes('SPC_ST=')) return;
    const oldSpcSt = getCookieValue(candidate.cookie || '', 'SPC_ST');
    const newSpcSt = getCookieValue(browserCookie || '', 'SPC_ST');
    if (oldSpcSt && newSpcSt && oldSpcSt !== newSpcSt) return;
    if (shopeeCookieSecurityScore(browserCookie) < shopeeCookieSecurityScore(candidate.cookie || '')) return;
    try {
        const AccountModel = getShopeeSessionAccountModel(candidate.accountDbName);
        await AccountModel.updateOne(
            { _id: candidate.accountId },
            {
                $set: {
                    cookie: browserCookie,
                    lastChecked: new Date()
                }
            }
        );
        candidate.cookie = browserCookie;
    } catch (error) {}
}

function normalizeShopeeAccountCheckResult({ lookup, step1, step2, step1Scenario1, candidate, method, fastStatus = false }) {
    const data = step1?.data || {};
    const user = data.user || {};
    const contacts = extractShopeeAccountContacts(step1, step2, step1Scenario1);
    const step2Error = step2?.error;
    const status = user.status ?? data.status ?? null;
    const accountBannedMsg = data.account_banned_msg || data.banned_msg || user.account_banned_msg || '';
    const exists = Boolean(data.exist);
    const hasEmailMethod = contacts.login_methods.some(methodId => EMAIL_LOGIN_METHOD_IDS.has(methodId));
    const recoverable = exists
        ? isShopeeAccountRecoverable(status, accountBannedMsg, contacts.phone, contacts.email, user.portrait, step2Error)
        : false;

    let statusText = 'not_linked';
    if (exists && Number(status) === 1) statusText = 'linked';
    else if (exists && Number(status) === 2) statusText = 'locked_f02';
    else if (exists) statusText = 'linked_unknown_status';
    const usernameMasked = maskShopeeUsername(user.username || data.username || '');
    const emailDisplay = contacts.email && !isPlaceholderMask(contacts.email)
        ? contacts.email
        : '';

    return {
        success: true,
        input: lookup.raw,
        input_type: lookup.type,
        exists,
        status,
        status_text: statusText,
        recoverable,
        username_masked: usernameMasked,
        user_masked: usernameMasked,
        user: usernameMasked,
        phone_masked: contacts.phone || '',
        email_masked: emailDisplay,
        mail_masked: emailDisplay,
        mail: emailDisplay,
        has_email: Boolean((contacts.email && !isPlaceholderMask(contacts.email)) || hasEmailMethod),
        email_hidden_by_shopee: Boolean((!contacts.email || isPlaceholderMask(contacts.email)) && hasEmailMethod),
        login_methods: contacts.login_methods,
        method,
        fast_status: Boolean(fastStatus),
        partial: Boolean(fastStatus),
        session: {
            source: candidate.source,
            account_id: candidate.accountId || '',
            username: candidate.username || '',
            proxy: maskServerProxy(candidate.formattedProxy || '')
        }
    };
}

async function fetchShopeeAccountWithPlaywright(candidate, lookup, session, options = {}) {
    if (!playwright) return { success: false, error: 'Playwright chưa được cài đặt' };
    if (!session?.cookieStr || (!session.cookieStr.includes('SPC_ST=') && !options.cookieless)) {
        return { success: false, error: 'missing_cookie' };
    }

    const proxyUrl = String(candidate.formattedProxy || '');
    const browser = await ensureShopeeAccountBrowser(proxyUrl);
    if (!browser) return { success: false, error: 'browser_unavailable' };

    let context;
    let page;
    let pageEntry = null;
    let capturedHeaders = {};
    shopeeAccountBrowserState.activeChecks++;
    try {
        pageEntry = await acquireShopeeAccountPage(browser, proxyUrl, session, options.originUrls || SHOPEE_ACCOUNT_BROWSER_ORIGIN_URLS);
        context = pageEntry.context;
        page = pageEntry.page;
        capturedHeaders = pageEntry.capturedHeaders || {};
        const isReusedPage = pageEntry.pooled && pageEntry.lastUsed > 0;
        if (!isReusedPage) {
            const cookies = playwrightCookiesFromString(session.cookieStr);
            if (cookies.length) await context.addCookies(cookies).catch(() => {});
        }
        if (!isShopeeBrowserOrigin(page.url())) {
            await openShopeeAccountOrigin(page, options.originUrls || SHOPEE_ACCOUNT_BROWSER_ORIGIN_URLS);
        }

        // Re-inject toàn bộ cookies vào context sau navigate để đảm bảo SPC_ST, SPC_F có trong browser
        // trước khi page.evaluate() gọi fetch() — tránh DataDome block 90309999
        if (session.cookieStr) {
            try {
                const cookieEntries = Object.entries(parseCookieString(session.cookieStr));
                const playCookies = cookieEntries
                    .filter(([, v]) => v)
                    .map(([name, value]) => ({
                        name,
                        value: String(value),
                        domain: '.shopee.vn',
                        path: '/',
                        sameSite: 'Lax'
                    }));
                if (playCookies.length) await context.addCookies(playCookies).catch(() => {});
            } catch (_) {}
            if (!page.isClosed()) await page.waitForTimeout(500).catch(() => {});
        }

        const runAccountEvaluate = () => page.evaluate(async params => {
                function readCookie(name) {
                    const hit = document.cookie.split('; ').find(row => row.startsWith(name + '='));
                    return hit ? decodeURIComponent(hit.split('=').slice(1).join('=')) : '';
                }
                const token = readCookie('csrftoken');
                const supportLoginMethods = params.support_login_methods || [1, 2, 4, 5, 7, 9, 11, 12, 13, 14];
                const body1 = {
                    username: params.username || '',
                    phone: params.phone || '',
                    email: params.email || '',
                    scenario: 3,
                    client_type: 1,
                    support_login_methods: supportLoginMethods
                };
                async function post(url, payload, apiSource, withRn) {
                    try {
                        const response = await fetch(url, {
                            method: 'POST',
                            headers: {
                                'Content-Type': 'application/json',
                                'Accept': 'application/json',
                                'X-Csrftoken': token,
                                'x-api-source': apiSource,
                                'x-shopee-language': 'vi',
                                'x-requested-with': withRn ? 'com.shopee.vn' : 'XMLHttpRequest',
                                'af-ac-enc-dat': 'null',
                                'if-none-match': '',
                                'x-sz-sdk-version': '2.6.3.1'
                            },
                            credentials: 'include',
                            body: JSON.stringify(payload)
                        });
                        const text = await response.text();
                        try {
                            const data = text ? JSON.parse(text) : {};
                            data.http_status = response.status;
                            return data;
                        } catch (error) {
                            return {
                                error: 'non_json',
                                error_msg: text.slice(0, 180) || String(error?.message || error),
                                http_status: response.status
                            };
                        }
                    } catch (error) {
                        return {
                            error: 'request_failed',
                            error_msg: String(error?.message || error)
                        };
                    }
                }
                const step1 = await post('https://shopee.vn/api/v4/account/basic/check_account_exist', body1, 'pc', false);
                let step2 = {};
                let step1Scenario1 = {};
                const nonce = step1?.data?.acct_nonce;
                if (nonce) {
                    const loginMethodsPayload = {
                        acct_nonce: nonce,
                        support_login_methods: supportLoginMethods,
                        client_info: {
                            device_model: 'SM-G991B',
                            client_type: 1,
                            os_version: '13',
                            device_fingerprint: ''
                        }
                    };
                    step2 = await post('https://shopee.vn/api/v4/account/get_user_login_methods', loginMethodsPayload, 'pc', false);
                    const emailEmpty = !(step2?.data?.masked_email && String(step2.data.masked_email).trim().length > 2);
                    const step1EmailEmpty = !(step1?.data?.masked_email && String(step1.data.masked_email).trim().length > 2);
                    const methods = step2?.data?.login_methods || [];
                    const mayHaveEmail = methods.some(method => [4, 12].includes(Number(method)));
                    if (emailEmpty && step1EmailEmpty && mayHaveEmail) {
                        const rnStep2 = await post('https://shopee.vn/api/v4/account/get_user_login_methods', loginMethodsPayload, 'rn', true);
                        const rnEmail = rnStep2?.data?.masked_email;
                        if (rnStep2?.error === 0 && rnEmail && String(rnEmail).trim().length > 2) {
                            step2 = rnStep2;
                        }
                    }
                    const finalEmailEmpty = !(step2?.data?.masked_email && String(step2.data.masked_email).trim().length > 2)
                        && !(step1?.data?.masked_email && String(step1.data.masked_email).trim().length > 2);
                    if (step1?.data?.exist && finalEmailEmpty) {
                        step1Scenario1 = await post(
                            'https://shopee.vn/api/v4/account/basic/check_account_exist',
                            Object.assign({}, body1, { scenario: 1 }),
                            'pc',
                            false
                        );
                    }
                }
                return { step1, step2, step1_scenario1: step1Scenario1 };
            }, lookup.payload);
        // Thêm settle delay trước lần gọi đầu tiên để đảm bảo cookies được set đầy đủ
        await settleShopeeAccountPage(page, SHOPEE_ACCOUNT_BROWSER_SETTLE_TIMEOUT || 2000);

        let api = await runAccountEvaluate();

        // Retry khi bị Shopee block (90309999) — navigate về blank → re-inject cookies → navigate lại để reset DataDome fingerprint
        const retryDelays = [2000, 4000, 6000];
        for (let i = 0; i < retryDelays.length && isShopeeAccountBrowserApiRetryable(api); i++) {
            await page.waitForTimeout(retryDelays[i]).catch(() => {});
            if (page.isClosed()) break;
            // Navigate about:blank → re-inject cookies → navigate back để reset DataDome fingerprint
            try {
                await page.goto('about:blank', { waitUntil: 'load', timeout: 5000 }).catch(() => {});
                if (session.cookieStr) {
                    try {
                        const retryEntries = Object.entries(parseCookieString(session.cookieStr));
                        const retryCookies = retryEntries
                            .filter(([, v]) => v)
                            .map(([name, value]) => ({
                                name, value: String(value),
                                domain: '.shopee.vn', path: '/', sameSite: 'Lax'
                            }));
                        if (retryCookies.length) await context.addCookies(retryCookies).catch(() => {});
                    } catch (_) {}
                }
                await openShopeeAccountOrigin(page, options.originUrls || SHOPEE_ACCOUNT_BROWSER_ORIGIN_URLS);
                await settleShopeeAccountPage(page, 3000);
            } catch (e) {
                await openShopeeAccountOrigin(page, options.originUrls || SHOPEE_ACCOUNT_BROWSER_ORIGIN_URLS).catch(() => {});
            }
            if (page.isClosed()) break;
            api = await runAccountEvaluate().catch(e => ({ step1: { error: 'retry_failed', error_msg: e.message } }));
        }

        if (api?.step1?.error === 0) {
            return {
                success: true,
                result: normalizeShopeeAccountCheckResult({
                    lookup,
                    step1: api.step1,
                    step2: api.step2 || {},
                    step1Scenario1: api.step1_scenario1 || {},
                    candidate,
                    method: 'playwright_pc',
                    fastStatus: false
                }),
                raw: { step1: api.step1, step2: api.step2 || {}, step1_scenario1: api.step1_scenario1 || {} },
                cookie_keys: Object.keys(parseCookieString(session.cookieStr)).sort((a, b) => a.localeCompare(b))
            };
        }
        return {
            success: false,
            error: `playwright_api:${api?.step1?.error_msg || api?.step1?.message || api?.step1?.error || 'failed'}`,
            raw: api,
            cookie_keys: Object.keys(parseCookieString(session.cookieStr)).sort((a, b) => a.localeCompare(b))
        };
    } catch (error) {
        const errorText = compactBrowserLaunchError(error);
        const closedError = isBrowserClosedError(errorText) || isBrowserClosedError(error);
        if (closedError && pageEntry) {
            if (pageEntry.key) shopeeAccountPagePool.delete(pageEntry.key);
            await closeShopeeAccountPageEntry(pageEntry);
            pageEntry = null;
            context = null;
        }
        if (closedError) {
            await resetShopeeAccountBrowser(proxyUrl);
        }
        return { success: false, error: errorText || 'playwright_api_failed' };
    } finally {
        shopeeAccountBrowserState.activeChecks = Math.max(0, shopeeAccountBrowserState.activeChecks - 1);
        if (pageEntry) {
            if (pageEntry.page && pageEntry.page.isClosed()) {
                if (pageEntry.key) shopeeAccountPagePool.delete(pageEntry.key);
                await closeShopeeAccountPageEntry(pageEntry);
            } else {
                pageEntry.busy = false;
                pageEntry.lastUsed = Date.now();
                enforceShopeeAccountPagePoolLimit(pageEntry.key || '');
                if (!pageEntry.pooled && context) await context.close().catch(() => {});
            }
        } else if (context) {
            await context.close().catch(() => {});
        }
    }
}

async function ensureShopeeAccountBrowser(proxyUrl = '') {
    if (!playwright) return null;
    const browserAlive = shopeeAccountBrowserState.browser
        && (!shopeeAccountBrowserState.browser.isConnected || shopeeAccountBrowserState.browser.isConnected());
    if (browserAlive && shopeeAccountBrowserState.proxyUrl === proxyUrl) {
        return shopeeAccountBrowserState.browser;
    }
    if (shopeeAccountBrowserLaunchTask) {
        return shopeeAccountBrowserLaunchTask;
    }

    shopeeAccountBrowserLaunchTask = (async () => {
        const stillAlive = shopeeAccountBrowserState.browser
            && (!shopeeAccountBrowserState.browser.isConnected || shopeeAccountBrowserState.browser.isConnected());
        if (stillAlive && shopeeAccountBrowserState.proxyUrl === proxyUrl) {
            return shopeeAccountBrowserState.browser;
        }
        if (stillAlive) {
            await closeShopeeAccountPagePool();
            await shopeeAccountBrowserState.browser.close().catch(() => {});
        }
        const launchOptions = await buildChromiumLaunchOptions({
            headless: true,
            args: [
                '--disable-blink-features=AutomationControlled',
                '--disable-dev-shm-usage',
                '--disable-setuid-sandbox',
                '--no-sandbox',
                '--disable-gpu',
                '--disable-software-rasterizer',
                '--disable-extensions',
                '--disable-background-networking',
                '--disable-background-timer-throttling',
                '--disable-default-apps',
                '--disable-features=Translate,BackForwardCache,AcceptCHFrame,MediaRouter,OptimizationHints',
                '--mute-audio',
                '--no-first-run',
                '--no-default-browser-check'
            ]
        }, proxyUrl);
        try {
            shopeeAccountBrowserState.browser = await playwright.chromium.launch(launchOptions);
        } catch (error) {
            throw new Error(compactBrowserLaunchError(error));
        }
        shopeeAccountBrowserState.proxyUrl = proxyUrl;
        return shopeeAccountBrowserState.browser;
    })();

    try {
        return await shopeeAccountBrowserLaunchTask;
    } finally {
        shopeeAccountBrowserLaunchTask = null;
    }
}

async function warmShopeeAccountBrowserPage(browser) {
    try {
        await connectToDatabase();
        const candidates = await buildSavedShopeeSessionCandidates('', { useProxy: false }, null);
        const candidate = [...candidates]
            .sort((left, right) => shopeeCookieSecurityScore(right.cookie || '') - shopeeCookieSecurityScore(left.cookie || ''))[0];
        if (!candidate?.cookie) return;
        const session = ensureShopeeAccountCookieDefaults(String(candidate.cookie || ''), extractCsrfToken(candidate.cookie || ''));
        if (!session?.cookieStr?.includes('SPC_ST=')) return;
        const entry = await acquireShopeeAccountPage(browser, String(candidate.formattedProxy || ''), session);
        entry.busy = false;
        entry.lastUsed = Date.now();
    } catch (error) {}
}

function scheduleShopeeAccountBrowserWarmup() {
    return;
    if (!SHOPEE_ACCOUNT_BROWSER_BACKGROUND_WARMUP || !SHOPEE_ACCOUNT_BROWSER_FALLBACK || !playwright || shopeeAccountWarmupTask) return;
    const delayMs = Math.max(0, Number(process.env.SHOPEE_ACCOUNT_BROWSER_WARMUP_DELAY_MS || 200));
    shopeeAccountWarmupTask = new Promise(resolve => {
        setTimeout(() => {
            ensureShopeeAccountBrowser('')
                .then(browser => browser ? warmShopeeAccountBrowserPage(browser) : null)
                .catch(() => null)
                .finally(() => {
                    shopeeAccountWarmupTask = null;
                    resolve();
                });
        }, delayMs);
    });
}

function summarizeShopeeSessionCandidate(candidate, detail) {
    return {
        source: candidate.source,
        account_id: candidate.accountId || '',
        username: candidate.username || '',
        proxy: maskServerProxy(candidate.formattedProxy || ''),
        success: Boolean(detail?.success),
        error: detail?.success ? '' : (detail?.error || 'Session không check được')
    };
}

async function postShopeeAccountJson(url, payload, headers, agent, timeoutMs = SHOPEE_ACCOUNT_REQUEST_TIMEOUT) {
    let response;
    try {
        response = await axios.post(url, payload, {
            headers,
            httpAgent: agent,
            httpsAgent: agent,
            proxy: false,
            timeout: Math.max(100, timeoutMs),
            validateStatus: () => true
        });
    } catch (error) {
        return {
            error: error.code || 'request_failed',
            error_msg: error.code === 'ECONNABORTED'
                ? 'Shopee phản hồi quá chậm'
                : (error.message || 'Không kết nối được Shopee'),
            http_status: 0
        };
    }

    if (response.status >= 400) {
        return {
            error: response.data?.error ?? response.status,
            error_msg: response.data?.error_msg || response.data?.message || `HTTP ${response.status}`,
            http_status: response.status
        };
    }

    const data = response.data;
    if (!data || typeof data !== 'object') {
        const bodyText = String(data || '').slice(0, 300);
        return {
            error: 'non_json',
            error_msg: /captcha|verify|robot|blocked|403|90309999/i.test(bodyText)
                ? 'Shopee trả HTML/captcha thay vì JSON'
                : 'Shopee không trả JSON',
            http_status: response.status,
            body_preview: bodyText
        };
    }

    if (data.error == null && (data.data === undefined || data.data === null)) {
        return {
            error: 'empty_json',
            error_msg: data.error_msg || data.message || 'Shopee trả JSON rỗng/không đúng định dạng',
            http_status: response.status,
            raw: data
        };
    }

    return data;
}

function isShopeeLookupEmailEmpty(step1, step2) {
    const detail = step2?.data || {};
    const step2Email = String(detail.masked_email || detail.email || '').trim();
    const step1Email = String(step1?.data?.masked_email || step1?.data?.email || '').trim();
    return (!step2Email || step2Email.length <= 3) && (!step1Email || step1Email.length <= 3);
}

async function checkShopeeAccountWithCandidate(candidate, lookup, options = {}) {
    const accountSession = ensureShopeeAccountCookieDefaults(
        String(candidate.cookie || ''),
        extractCsrfToken(candidate.cookie || '')
    );
    if (!accountSession.cookieStr || !accountSession.cookieStr.includes('SPC_ST=')) {
        return { success: false, error: 'missing_cookie' };
    }

    const allowBrowserFallback = options.allowBrowserFallback !== false;
    const fastStatus = options.fastStatus === undefined ? SHOPEE_ACCOUNT_FAST_STATUS : options.fastStatus !== false;
    const agent = getProxyAgent(candidate.formattedProxy);
    const rawCookie = String(candidate.cookie || '');
    const hasBrowserSecurityCookie = /(?:shopee_webUnique_ccd|shopee_webunique_ccd|af-ac-enc-dat|d-nonptcha-sync|x-sap-ri|x-sap-sec)=/i.test(rawCookie);
    const candidateTimeout = fastStatus ? SHOPEE_ACCOUNT_FAST_CANDIDATE_TIMEOUT : SHOPEE_ACCOUNT_CANDIDATE_TIMEOUT;
    const requestTimeout = fastStatus ? SHOPEE_ACCOUNT_FAST_REQUEST_TIMEOUT : SHOPEE_ACCOUNT_REQUEST_TIMEOUT;
    const deadline = Date.now() + Math.max(500, candidateTimeout);
    const remainingTimeout = () => Math.max(0, deadline - Date.now());
    const postWithBudget = async (url, payload, headers) => {
        const remaining = remainingTimeout();
        if (remaining <= 50) {
            return { error: 'request_timeout', error_msg: 'candidate_total_timeout', http_status: 0 };
        }
        return postShopeeAccountJson(url, payload, headers, agent, Math.min(requestTimeout, remaining));
    };
    const session = (!SHOPEE_ACCOUNT_FORCE_WARMUP && hasBrowserSecurityCookie)
        ? {
            cookieStr: rawCookie,
            csrfToken: extractCsrfToken(rawCookie) || DEFAULT_CSRF_TOKEN
        }
        : await warmShopeeProductSession({
            cookie: rawCookie,
            agent,
            referer: 'https://shopee.vn/buyer/login',
            timeoutMs: Math.min(fastStatus ? 3000 : SHOPEE_ACCOUNT_WARMUP_TIMEOUT, Math.max(100, remainingTimeout()))
        });

    if (!session.cookieStr) {
        return { success: false, error: 'Session không có cookie Shopee' };
    }

    const accountCookie = ensureShopeeAccountCookieDefaults(session.cookieStr, session.csrfToken);
    const existPayload = buildShopeeAccountExistPayload(lookup);
    const headerVariants = fastStatus
        ? makeShopeeAccountHeaderVariants(accountCookie.cookieStr, accountCookie.csrfToken).slice(0, 2)
        : makeShopeeAccountHeaderVariants(accountCookie.cookieStr, accountCookie.csrfToken);
    const failures = [];
    let step1 = null;
    let selectedVariant = headerVariants[0];

    for (const variant of headerVariants) {
        const detail = await postWithBudget(SHOPEE_ACCOUNT_CHECK_API, existPayload, variant.headers);
        if (detail?.error === 0) {
            step1 = detail;
            selectedVariant = variant;
            break;
        }

        const errorText = detail?.error_msg || detail?.message || `Shopee error ${detail?.error ?? 'unknown'}`;
        failures.push(`${variant.name}: ${errorText}`);
        if (detail?.error_msg === 'candidate_total_timeout') break;
        if (!isShopeeSecurityError(detail)) {
            step1 = detail;
            selectedVariant = variant;
            break;
        }
    }

    if (!step1 || step1?.error !== 0) {
        const allSecurityBlocked = failures.length && failures.every(item => /90309999|captcha|forbidden|blocked|deny/i.test(item));
        if (allowBrowserFallback && SHOPEE_ACCOUNT_BROWSER_FALLBACK && accountCookie.cookieStr.includes('SPC_ST=')) {
            const browserDetail = await fetchShopeeAccountWithPlaywright(candidate, lookup, accountCookie, { fastStatus });
            if (browserDetail.success) return browserDetail;
            failures.push(`playwright_api: ${browserDetail.error}`);
        }
        return {
            success: false,
            error: allSecurityBlocked
                ? 'Shopee chặn API check tài khoản (90309999). IP bị Shopee giới hạn — hãy dùng proxy Việt Nam (thêm param useProxy=true&proxy=IP:PORT hoặc cấu hình proxy trong web).'
                : (failures.slice(0, 5).join(' | ') || step1?.error_msg || step1?.message || `Shopee error ${step1?.error ?? 'unknown'}`),
            raw: { step1, failures }
        };
    }

    if (fastStatus) {
        return {
            success: true,
            result: normalizeShopeeAccountCheckResult({
                lookup,
                step1,
                step2: {},
                step1Scenario1: {},
                candidate,
                method: `axios_${selectedVariant.name}_fast_status`,
                fastStatus: true
            }),
            raw: { step1 }
        };
    }

    let step2 = null;
    const nonce = step1?.data?.acct_nonce;
    if (nonce) {
        const step2Payload = {
            acct_nonce: nonce,
            support_login_methods: lookup.payload.support_login_methods,
            client_info: {
                device_model: 'iPhone13,3'
            }
        };
        step2 = await postWithBudget(SHOPEE_LOGIN_METHODS_API, step2Payload, selectedVariant.headers);
        if (step2?.error !== 0 && isShopeeSecurityError(step2)) {
            for (const variant of headerVariants) {
                if (variant.name === selectedVariant.name) continue;
                const retry = await postWithBudget(SHOPEE_LOGIN_METHODS_API, step2Payload, variant.headers);
                if (retry?.error === 0) {
                    step2 = retry;
                    selectedVariant = variant;
                    break;
                }
            }
        }

        const methods = normalizeLoginMethodIds(step2?.data?.login_methods || []);
        const mayHaveEmail = methods.some(methodId => EMAIL_LOGIN_METHOD_IDS.has(methodId));
        if (isShopeeLookupEmailEmpty(step1, step2) && mayHaveEmail) {
            const rnHeaders = makeShopeeAccountHeaders(accountCookie.cookieStr, accountCookie.csrfToken, 'rn', true, 'full');
            const rnStep2 = await postWithBudget(SHOPEE_LOGIN_METHODS_API, step2Payload, rnHeaders);
            if (rnStep2?.error === 0 && String(rnStep2?.data?.masked_email || '').trim().length > 2) {
                step2 = rnStep2;
            }
        }
    }

    let step1Scenario1 = null;
    if (step1?.data?.exist && isShopeeLookupEmailEmpty(step1, step2)) {
        step1Scenario1 = await postShopeeAccountJson(
            SHOPEE_ACCOUNT_CHECK_API,
            { ...existPayload, scenario: 1 },
            selectedVariant.headers,
            agent,
            Math.min(SHOPEE_ACCOUNT_REQUEST_TIMEOUT, Math.max(100, remainingTimeout()))
        );
    }

    return {
        success: true,
        result: normalizeShopeeAccountCheckResult({
            lookup,
            step1,
            step2,
            step1Scenario1,
            candidate,
            method: `axios_${selectedVariant.name}`
        }),
        raw: { step1, step2, step1_scenario1: step1Scenario1 }
    };
}

function pushUniqueCandidate(candidates, seen, candidate) {
    const cookie = String(candidate.cookie || '').replace(/\s+/g, ' ').trim();
    const key = cookie || `${candidate.source}:${candidate.accountId || candidate.username || ''}`;
    if (seen.has(key)) return;
    seen.add(key);
    candidates.push(candidate);
}

function orderShopeeAccountSessionCandidates(candidates, useProxy = false) {
    return [...candidates].sort((left, right) => {
        const proxyScore = Number(Boolean(right.formattedProxy)) - Number(Boolean(left.formattedProxy));
        if (useProxy && proxyScore) return proxyScore;
        const securityScore = shopeeCookieSecurityScore(right.cookie || '') - shopeeCookieSecurityScore(left.cookie || '');
        if (securityScore) return securityScore;
        return String(left.source || '').localeCompare(String(right.source || ''));
    });
}

function normalizeShopeeBrowserOriginUrls(value) {
    const raw = Array.isArray(value)
        ? value
        : String(value || '').split(',');
    const urls = raw
        .map(item => String(item || '').trim())
        .filter(Boolean)
        .filter(url => /^https:\/\/shopee\.vn(?:\/|$)/i.test(url));
    return urls.length ? urls : SHOPEE_ACCOUNT_BROWSER_ORIGIN_URLS;
}

function collectShopeeSessionStateText(value, keyName = '', depth = 0, out = []) {
    if (value === undefined || value === null || depth > 6) return out;
    const key = String(keyName || '').toLowerCase();
    const interestingKey = /status|state|ban|banned|lock|locked|reason|msg|message|error|description|label/i.test(key);
    if (typeof value === 'string' || typeof value === 'number' || typeof value === 'boolean') {
        if (interestingKey) out.push(String(value));
        return out;
    }
    if (Array.isArray(value)) {
        value.slice(0, 30).forEach(item => collectShopeeSessionStateText(item, keyName, depth + 1, out));
        return out;
    }
    if (typeof value === 'object') {
        const source = typeof value.toObject === 'function' ? value.toObject({ depopulate: true }) : value;
        for (const [childKey, childValue] of Object.entries(source || {})) {
            collectShopeeSessionStateText(childValue, childKey, depth + 1, out);
        }
    }
    return out;
}

function numericShopeeSessionStatus(...values) {
    for (const value of values) {
        const numeric = Number(value);
        if (Number.isFinite(numeric)) return numeric;
    }
    return null;
}

function isShopeeSessionF02Locked(account) {
    if (!account) return false;
    const source = typeof account.toObject === 'function' ? account.toObject({ depopulate: true }) : account;
    const info = source.accountInfo || source.account_info || {};
    const user = info && typeof info === 'object' ? (info.user || {}) : {};
    const text = collectShopeeSessionStateText({
        status: source.status,
        productInspectStatus: source.productInspectStatus,
        emailChangeStatus: source.emailChangeStatus,
        accountInfo: info,
        rawInput: source.rawInput
    }).join(' ');
    if (/\bF0?2\b|locked_f02/i.test(text)) return true;
    const status = numericShopeeSessionStatus(
        info?.status,
        info?.account_status,
        info?.user_status,
        user?.status,
        user?.account_status
    );
    return status === 2;
}

async function buildSavedShopeeSessionCandidates(telegramId, input = {}, fallbackProxy = null) {
    const candidates = [];
    const seen = new Set();
    const manualCookie = normalizeManualShopeeCookie(input);
    const scopedTelegramId = String(telegramId || '').trim();
    const useProxy = parseBoolean(input.useProxy ?? input.use_proxy ?? input.withProxy ?? input.with_proxy, true);
    const preferFallbackProxy = Boolean(fallbackProxy) && parseBoolean(
        input.preferFallbackProxy ?? input.prefer_fallback_proxy ?? input.forceProxy ?? input.force_proxy,
        false
    );
    const skipF02Sessions = parseBoolean(input.skipF02Sessions ?? input.skip_f02_sessions, SHOPEE_ACCOUNT_SKIP_F02_SESSIONS);
    const resolveCandidateProxy = accountProxy => {
        if (preferFallbackProxy && fallbackProxy) return fallbackProxy;
        if (accountProxy) return accountProxy;
        if (useProxy) return fallbackProxy || '';
        return '';
    };

    if (manualCookie) {
        pushUniqueCandidate(candidates, seen, {
            source: 'manual',
            username: 'Cookie bot gửi',
            cookie: manualCookie,
            formattedProxy: resolveCandidateProxy('')
        });
    }

    const baseQuery = { cookie: /SPC_ST=/i };
    if (scopedTelegramId) baseQuery.telegramId = scopedTelegramId;

    if (input.accountId) {
        if (!mongoose.Types.ObjectId.isValid(input.accountId)) {
            throw new Error('accountId không hợp lệ');
        }
        const selectedEntry = await findSavedShopeeSessionAccount({ ...baseQuery, _id: input.accountId });
        const selected = selectedEntry?.account;
        if (selected && !(skipF02Sessions && isShopeeSessionF02Locked(selected))) {
            pushUniqueCandidate(candidates, seen, {
                source: 'account',
                accountId: String(selected._id),
                accountDbName: selectedEntry.dbName,
            username: selected.username || '',
            cookie: selected.cookie || '',
            formattedProxy: resolveCandidateProxy(selected.proxy),
            proxySource: selected.proxySource || ''
        });
    }
    }

    const accountEntries = await findSavedShopeeSessionAccounts(baseQuery, { productInspectLastUsedAt: -1, lastChecked: -1, _id: -1 }, 80);
    accountEntries.forEach(({ account, dbName }) => {
        if (skipF02Sessions && isShopeeSessionF02Locked(account)) return;
        pushUniqueCandidate(candidates, seen, {
            source: 'account',
            accountId: String(account._id),
            accountDbName: dbName,
            username: account.username || '',
            cookie: account.cookie || '',
            formattedProxy: resolveCandidateProxy(account.proxy),
            proxySource: account.proxySource || ''
        });
    });

    return orderShopeeAccountSessionCandidates(candidates, useProxy);
}

function randomBase64(bytes) {
    return crypto.randomBytes(bytes).toString('base64');
}

function randomAlphaNumeric(length) {
    const alphabet = 'ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789';
    let out = '';
    for (let i = 0; i < length; i += 1) out += alphabet[crypto.randomInt(0, alphabet.length)];
    return out;
}

function generateShopeeFingerprint() {
    return `${randomBase64(16)}|${randomBase64(64)}|${randomAlphaNumeric(16)}|${String(crypto.randomInt(1, 100)).padStart(2, '0')}|${crypto.randomInt(1, 6)}`;
}

function cleanSpcSt(rawValue) {
    const raw = String(rawValue || '').trim();
    if (!raw) return '';
    const fromCookie = getCookieValue(raw, 'SPC_ST');
    if (fromCookie) return fromCookie;
    if (raw.startsWith('SPC_ST=')) return raw.split('=', 2)[1] || '';
    const match = raw.match(/SPC_ST=([^;|\s]+)/i);
    return match ? match[1] : raw;
}

function makeShopeeMallHeaders(spcSt) {
    return {
        Accept: 'application/json',
        'Content-Type': 'application/json',
        'Accept-Language': 'vi-VN,vi;q=0.9',
        'X-Api-Source': 'pc',
        'X-API-SOURCE': 'pc',
        'X-Shopee-Language': 'vi',
        'X-Requested-With': 'XMLHttpRequest',
        'User-Agent': 'Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36',
        Cookie: `SPC_ST=${spcSt}`,
        Referer: 'https://shopee.vn/',
        Origin: 'https://shopee.vn'
    };
}

async function postShopeeMallJson(pathname, spcSt, payload, agent) {
    try {
        const response = await axios.post(`${SHOPEE_MALL_BASE}${pathname}`, payload, {
            headers: makeShopeeMallHeaders(spcSt),
            httpAgent: agent,
            httpsAgent: agent,
            proxy: false,
            timeout: 15000,
            validateStatus: () => true
        });
        return { status: response.status, data: response.data || {} };
    } catch (error) {
        return {
            status: 0,
            data: {
                error: error.code || 'request_failed',
                error_msg: error.code === 'ECONNABORTED'
                    ? 'Shopee phản hồi quá chậm'
                    : (error.message || 'Không kết nối được Shopee')
            }
        };
    }
}

function shopeeErrorCode(data) {
    const code = data?.error ?? data?.error_code ?? data?.code ?? '';
    return code === undefined || code === null ? '' : String(code);
}

function shopeeApiError(data, status, fallback) {
    const code = shopeeErrorCode(data);
    if (code === '90309999') {
        return 'Shopee chặn API phiên này (403/90309999). Hãy thử session mới hoặc đổi proxy/IP.';
    }
    if (code === '23500156') {
        return 'Shopee từ chối phiên/mã xác nhận email (23500156). Bot sẽ thử lại bằng link xác nhận nếu mail OAuth hợp lệ.';
    }
    return data?.error_msg || data?.message || data?.msg || (data?.error !== undefined ? `Shopee error ${data.error}` : fallback || `HTTP ${status}`);
}

function shopeeFailure(response, fallback) {
    return {
        ok: false,
        error: shopeeApiError(response.data, response.status, fallback),
        error_code: shopeeErrorCode(response.data),
        response
    };
}

async function shopeeChangeEmailInit(spcSt, fingerprint, agent) {
    const response = await postShopeeMallJson('/api/v4/account/management/change_email_init', spcSt, {
        client_info: { identifier: { security_device_fingerprint: fingerprint } }
    }, agent);
    const token = response.data?.data?.change_email_token || '';
    if (!token) return shopeeFailure(response, 'Không lấy được change_email_token');
    return { ok: true, token, response };
}

async function shopeeInitEmailOtp(spcSt, email, fingerprint, agent) {
    const response = await postShopeeMallJson('/api/v4/otp/init_email_otp', spcSt, {
        email,
        operation: 24,
        support_session: true,
        client_identifier: { security_device_fingerprint: fingerprint }
    }, agent);
    if (response.status >= 400 || (response.data?.error !== undefined && response.data.error !== 0)) {
        return shopeeFailure(response, 'Không init được OTP email');
    }
    return { ok: true, response };
}

async function shopeeSendEmailOtp(spcSt, email, fingerprint, agent, options = {}) {
    const useEmailLink = options.emailLink !== false;
    const response = await postShopeeMallJson('/api/v4/otp/send_email_otp', spcSt, {
        email,
        operation: 24,
        encrypted_email: '',
        captcha_signature: '',
        seed: '',
        first_otp: true,
        support_session: !useEmailLink,
        ...(useEmailLink ? { is_link: true, action_type: 2 } : {}),
        client_identifier: { security_device_fingerprint: fingerprint }
    }, agent);
    const seed = response.data?.data?.session_info?.seed || '';
    if (!seed && !useEmailLink) return shopeeFailure(response, 'Không gửi được OTP email');
    if (!seed && useEmailLink && (response.status >= 400 || (response.data?.error !== undefined && response.data.error !== 0))) {
        return shopeeFailure(response, 'Không gửi được link xác nhận email');
    }
    return { ok: true, seed, response, emailLink: useEmailLink };
}

async function shopeeVerifyEmailOtp(spcSt, email, otp, seed, fingerprint, agent) {
    const response = await postShopeeMallJson('/api/v4/otp/verify_email_otp', spcSt, {
        otp,
        operation: 24,
        email,
        encrypted_email: '',
        seed,
        support_session: true,
        client_identifier: { security_device_fingerprint: fingerprint }
    }, agent);
    const token = response.data?.data?.email_otp_token || '';
    if (!token) return shopeeFailure(response, 'OTP không hợp lệ hoặc Shopee không trả token');
    return { ok: true, token, response };
}

async function shopeeChangeEmailCommit(spcSt, changeToken, email, emailOtpToken, fingerprint, agent) {
    const response = await postShopeeMallJson('/api/v4/account/management/change_email_commit', spcSt, {
        change_email_token: changeToken,
        new_email: email,
        email_otp_token: emailOtpToken,
        ivs_signature: null,
        ivs_method: null,
        subscribe_newsletter: true,
        client_info: { identifier: { security_device_fingerprint: fingerprint } }
    }, agent);
    if (response.data?.error === 0) return { ok: true, response };
    return shopeeFailure(response, 'Đổi email thất bại');
}

async function shopeeVerifyEmailLink(spcSt, signature, email, fingerprint, agent) {
    try {
        await axios.post(`${SHOPEE_MALL_BASE}/api/v4/anti_fraud/ivs/method/select`, {}, {
            headers: {
                ...makeShopeeMallHeaders(spcSt),
                Referer: 'https://shopee.vn/verify/ivs?is_initial=true',
                'Origin': 'https://shopee.vn'
            },
            httpAgent: agent,
            httpsAgent: agent,
            proxy: false,
            timeout: 15000,
            validateStatus: () => true
        }).catch(() => {});

        const response = await axios.post(`${SHOPEE_MALL_BASE}/api/v4/anti_fraud/ivs/link/email_verify`, {
            signature,
            email
        }, {
            headers: {
                ...makeShopeeMallHeaders(spcSt),
                Referer: 'https://shopee.vn/verify/email-link',
                'Origin': 'https://shopee.vn'
            },
            httpAgent: agent,
            httpsAgent: agent,
            proxy: false,
            timeout: 15000,
            validateStatus: () => true
        });

        const token = response.data?.data?.email_otp_token || response.data?.data?.token || '';
        if (response.status >= 400 || (response.data?.error !== undefined && response.data.error !== 0)) {
            return shopeeFailure({ status: response.status, data: response.data || {} }, 'Không xác minh được link email');
        }
        return { ok: true, token, response };
    } catch (error) {
        return {
            ok: false,
            error: error.message || 'Lỗi khi gọi API xác nhận link email'
        };
    }
}

function parsePipeAccountMailCredentials(line = '') {
    const parts = String(line || '').split('|').map(part => part.trim()).filter(Boolean);
    const uuidRe = /^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$/i;
    const out = { email: '', refreshToken: '', clientId: '' };
    for (const part of parts) {
        if (!out.email && part.includes('@')) out.email = part;
        else if (!out.refreshToken && (part.startsWith('M.C') || (part.length > 80 && part.includes('.')))) out.refreshToken = part;
        else if (!out.clientId && uuidRe.test(part)) out.clientId = part;
    }
    return out;
}

function resolveMailCredentialsForChange(input = {}, account = null, newEmail = '') {
    const mail = input.mail || {};
    const direct = {
        email: String(mail.email || input.mailEmail || input.otpEmail || '').trim(),
        refreshToken: String(mail.refreshToken || mail.refresh_token || input.mailRefreshToken || input.refreshToken || '').trim(),
        clientId: String(mail.clientId || mail.client_id || input.mailClientId || input.clientId || '').trim()
    };
    if (direct.email && direct.refreshToken && direct.clientId) return direct;

    const parsed = parsePipeAccountMailCredentials(account?.rawInput || '');
    if (!parsed.email || !parsed.refreshToken || !parsed.clientId) return null;
    if (newEmail && parsed.email.toLowerCase() !== String(newEmail).trim().toLowerCase()) return null;
    return parsed;
}

function stripHtmlForOtp(value) {
    return String(value || '')
        .replace(/<style[\s\S]*?<\/style>/gi, ' ')
        .replace(/<script[\s\S]*?<\/script>/gi, ' ')
        .replace(/<[^>]+>/g, ' ')
        .replace(/&nbsp;/g, ' ')
        .replace(/&amp;/g, '&')
        .replace(/&#(\d+);/g, (_, code) => String.fromCharCode(Number(code)))
        .replace(/&#x([0-9a-f]+);/gi, (_, code) => String.fromCharCode(parseInt(code, 16)))
        .replace(/\s+/g, ' ')
        .trim();
}

function extractOtpFromMailText(value, subject = '') {
    const raw = `${subject || ''}\n${value || ''}`;
    const rawMatch = String(raw).match(/token=([a-zA-Z0-9_-]{15,})/i);
    if (rawMatch) return rawMatch[1];
    
    const text = stripHtmlForOtp(raw);
    const subjectText = stripHtmlForOtp(subject);
    const googleStyle = text.match(/\bG-(\d{6})\b/i);
    if (googleStyle) return googleStyle[1];

    if (subjectText) {
        const subjectMatch = subjectText.match(/(?:^|\s|\[|\(|:|-)(\d{4,8})(?:\s|\]|\)|$|\.|,)/);
        if (subjectMatch) return subjectMatch[1];
    }

    const contextual = text.match(/(?:shopee|mã|ma|otp|code|verification|xác minh|xac minh)[^\d]{0,80}(\d{4,8})/i);
    if (contextual) return contextual[1];
    const standalone = text.match(/(?:^|[^a-zA-Z0-9_])(\d{4,8})(?:[^a-zA-Z0-9_]|$)/);
    return standalone ? standalone[1] : '';
}

async function getMicrosoftAccessToken(clientId, refreshToken) {
    const scopes = [
        'offline_access https://graph.microsoft.com/Mail.Read',
        'https://graph.microsoft.com/.default',
        'offline_access https://outlook.office.com/IMAP.AccessAsUser.All'
    ];
    let lastError = '';

    for (const scope of scopes) {
        try {
            const body = new URLSearchParams({
                client_id: clientId,
                refresh_token: refreshToken,
                grant_type: 'refresh_token',
                scope
            });
            const response = await axios.post('https://login.microsoftonline.com/common/oauth2/v2.0/token', body.toString(), {
                headers: { 'Content-Type': 'application/x-www-form-urlencoded' },
                timeout: 15000,
                validateStatus: () => true
            });
            if (response.data?.access_token) {
                return { ok: true, accessToken: response.data.access_token, scope };
            }
            lastError = response.data?.error_description || response.data?.error || `HTTP ${response.status}`;
        } catch (error) {
            lastError = error.message || 'Không refresh được token Microsoft';
        }
    }

    return { ok: false, error: lastError || 'Không refresh được token Microsoft' };
}

async function fetchMicrosoftGraphMessages(accessToken, options = {}) {
    const response = await axios.get('https://graph.microsoft.com/v1.0/me/mailFolders/inbox/messages', {
        headers: { Authorization: `Bearer ${accessToken}` },
        params: {
            '$top': clampNumber(options.top, 1, 50, 20),
            '$orderby': 'receivedDateTime desc',
            '$select': 'subject,bodyPreview,body,from,receivedDateTime'
        },
        timeout: 15000,
        validateStatus: () => true
    });

    if (response.status >= 400) {
        return {
            ok: false,
            error: response.data?.error?.message || response.data?.error_description || `Graph HTTP ${response.status}`
        };
    }

    return { ok: true, messages: response.data?.value || [] };
}

function normalizeMicrosoftGraphMessage(message = {}) {
    const subject = message.subject || '';
    const bodyContent = message.body?.content || '';
    const bodyPreview = message.bodyPreview || '';
    const body = `${subject}\n${bodyPreview}\n${bodyContent}`;
    const fromAddress = message.from?.emailAddress?.address || '';
    const fromName = message.from?.emailAddress?.name || fromAddress || '';

    return {
        uid: message.id || `${subject}-${message.receivedDateTime || ''}`,
        subject,
        from: [{ name: fromName, address: fromAddress }],
        date: message.receivedDateTime || '',
        message: bodyContent || bodyPreview || subject,
        bodyPreview,
        code: extractOtpFromMailText(body, subject),
        received_at_ms: messageReceivedAtMs(message),
        raw_from: fromAddress
    };
}

async function fetchMicrosoftMailApiMessages(creds, options = {}) {
    const tokenResult = await getMicrosoftAccessToken(creds.clientId, creds.refreshToken);
    if (!tokenResult.ok) return { ok: false, error: tokenResult.error };
    return fetchMicrosoftMailMessagesWithAccessToken(tokenResult.accessToken, options);
}

async function fetchMicrosoftMailMessagesWithAccessToken(accessToken, options = {}) {
    const messagesResult = await fetchMicrosoftGraphMessages(accessToken, {
        top: options.top || 20
    });
    if (!messagesResult.ok) return messagesResult;

    return {
        ok: true,
        messages: (messagesResult.messages || []).map(normalizeMicrosoftGraphMessage)
    };
}

function isShopeeMailMessage(message = {}) {
    const from = String(message.raw_from || message.from?.[0]?.address || '').toLowerCase();
    const subject = String(message.subject || '').toLowerCase();
    const body = String(message.message || message.bodyPreview || '').toLowerCase();
    return /shopee/.test(`${from} ${subject} ${body}`);
}

function messageReceivedAtMs(message) {
    const received = new Date(message?.receivedDateTime || 0).getTime();
    return Number.isFinite(received) ? received : 0;
}

async function pollShopeeOtpFromMicrosoft(creds, options = {}) {
    const tokenResult = await getMicrosoftAccessToken(creds.clientId, creds.refreshToken);
    if (!tokenResult.ok) return { ok: false, error: tokenResult.error };

    const tries = clampNumber(options.tries, 1, 20, 8);
    const delayMs = clampNumber(options.delayMs, 500, 10000, 3000);
    const receivedAfterMs = Number(options.receivedAfterMs || options.receivedAfter || 0);
    const excludeOtps = new Set((options.excludeOtps || options.exclude_otps || []).map(value => String(value || '').trim()).filter(Boolean));
    let lastError = '';

    for (let attempt = 1; attempt <= tries; attempt += 1) {
        const messagesResult = await fetchMicrosoftMailMessagesWithAccessToken(tokenResult.accessToken, { top: options.top || 20 });
        if (!messagesResult.ok) {
            lastError = messagesResult.error;
        } else {
            for (const message of messagesResult.messages) {
                if (receivedAfterMs && Number(message.received_at_ms || 0) < receivedAfterMs) continue;
                if (!isShopeeMailMessage(message)) continue;
                const otp = String(message.code || '').trim();
                if (excludeOtps.has(otp)) continue;
                if (otp) {
                    return {
                        ok: true,
                        otp,
                        source: 'microsoft_graph',
                        email: maskEmailAddress(creds.email),
                        subject: message.subject || '',
                        attempt
                    };
                }
            }
            lastError = 'Chưa thấy OTP Shopee trong mail';
        }

        if (attempt < tries) await delay(delayMs);
    }

    return { ok: false, source: 'microsoft_graph', email: maskEmailAddress(creds.email), error: lastError };
}

function extractSignatureFromMailText(value) {
    const raw = String(value || '');
    const text = stripHtmlForOtp(raw);
    const candidates = [raw, text];
    for (const source of [raw, text]) {
        try {
            const decoded = decodeURIComponent(source.replace(/&amp;/g, '&'));
            if (decoded && decoded !== source) candidates.push(decoded);
        } catch (e) {}
    }

    for (const candidate of candidates) {
        const rawMatch = String(candidate || '').match(/(?:signature=|signature%3D)([a-zA-Z0-9_-]+)/i);
        if (rawMatch) return rawMatch[1];

        const linkMatch = String(candidate || '').match(/verify\/email-link\?[^"'\s<>]*signature=([a-zA-Z0-9_-]+)/i);
        if (linkMatch) return linkMatch[1];
    }

    return '';
}

async function pollShopeeLinkFromMicrosoft(creds, options = {}) {
    const tokenResult = await getMicrosoftAccessToken(creds.clientId, creds.refreshToken);
    if (!tokenResult.ok) return { ok: false, error: tokenResult.error };

    const tries = clampNumber(options.tries, 1, 30, 15);
    const delayMs = clampNumber(options.delayMs, 500, 10000, 3000);
    const receivedAfterMs = Number(options.receivedAfterMs || options.receivedAfter || 0);
    let lastError = '';

    for (let attempt = 1; attempt <= tries; attempt += 1) {
        const messagesResult = await fetchMicrosoftMailMessagesWithAccessToken(tokenResult.accessToken, { top: options.top || 20 });
        if (!messagesResult.ok) {
            lastError = messagesResult.error;
        } else {
            for (const message of messagesResult.messages) {
                if (receivedAfterMs && Number(message.received_at_ms || 0) < receivedAfterMs) continue;
                if (!isShopeeMailMessage(message)) continue;
                const body = `${message.subject || ''}\n${message.bodyPreview || ''}\n${message.message || ''}`;
                const signature = extractSignatureFromMailText(body);
                if (signature) {
                    return {
                        ok: true,
                        signature,
                        source: 'microsoft_graph',
                        email: maskEmailAddress(creds.email),
                        subject: message.subject || '',
                        attempt
                    };
                }
            }
            lastError = 'Chưa thấy link xác nhận Shopee trong mail';
        }

        if (attempt < tries) await delay(delayMs);
    }

    return { ok: false, source: 'microsoft_graph', email: maskEmailAddress(creds.email), error: lastError };
}

async function autoCommitWithEmailLinkFallback({
    stateTelegramId,
    changeId,
    spcSt,
    newEmail,
    fingerprint,
    agent,
    mailCreds,
    input,
    original
}) {
    const fallbackRequestedAt = Date.now();
    const reinit = await shopeeInitEmailOtp(spcSt, newEmail, fingerprint, agent);
    if (!reinit.ok) {
        return {
            ok: false,
            status: 400,
            error: reinit.error,
            error_code: reinit.error_code,
            step: 'fallback_init_email_link',
            original
        };
    }

    const sendLink = await shopeeSendEmailOtp(spcSt, newEmail, fingerprint, agent, { emailLink: true });
    if (!sendLink.ok) {
        return {
            ok: false,
            status: 400,
            error: sendLink.error,
            error_code: sendLink.error_code,
            step: 'fallback_send_email_link',
            original
        };
    }

    const pollResult = await pollShopeeLinkFromMicrosoft(mailCreds, {
        tries: input.otpTries || input.otp_tries,
        delayMs: input.otpDelayMs || input.otp_delay_ms,
        receivedAfterMs: fallbackRequestedAt
    });
    if (!pollResult.ok || !pollResult.signature) {
        return {
            ok: false,
            status: 400,
            error: pollResult.error || 'Không đọc được link xác nhận fallback',
            step: 'fallback_read_email_link',
            original,
            auto_otp: {
                success: false,
                source: pollResult.source || 'microsoft_graph',
                email: pollResult.email || maskEmailAddress(mailCreds.email),
                error: pollResult.error || 'Không thấy link xác nhận Shopee'
            }
        };
    }

    const committed = await commitEmailChangeState({
        telegramId: stateTelegramId,
        changeId,
        otp: pollResult.signature
    });

    if (committed.ok) {
        return {
            ok: true,
            body: {
                ...committed.body,
                fallback: 'email_link',
                auto_otp: {
                    success: true,
                    source: pollResult.source,
                    email: pollResult.email,
                    attempt: pollResult.attempt,
                    fallback: 'email_link'
                }
            }
        };
    }

    return {
        ok: false,
        status: committed.status || 400,
        error: committed.error,
        error_code: committed.error_code || '',
        step: `fallback_${committed.step || 'change_email_commit'}`,
        original,
        auto_otp: {
            success: true,
            source: pollResult.source,
            email: pollResult.email,
            attempt: pollResult.attempt,
            fallback: 'email_link'
        }
    };
}

async function autoCommitWithFreshOtpRetry({
    stateTelegramId,
    changeId,
    spcSt,
    newEmail,
    fingerprint,
    agent,
    mailCreds,
    input,
    excludeOtps = [],
    original
}) {
    const retryRequestedAt = Date.now();
    const reinit = await shopeeInitEmailOtp(spcSt, newEmail, fingerprint, agent);
    if (!reinit.ok) {
        return {
            ok: false,
            status: 400,
            error: reinit.error,
            error_code: reinit.error_code,
            step: 'retry_init_email_otp',
            original
        };
    }

    const sendOtp = await shopeeSendEmailOtp(spcSt, newEmail, fingerprint, agent, { emailLink: false });
    if (!sendOtp.ok) {
        return {
            ok: false,
            status: 400,
            error: sendOtp.error,
            error_code: sendOtp.error_code,
            step: 'retry_send_email_otp',
            original
        };
    }

    const pollResult = await pollShopeeOtpFromMicrosoft(mailCreds, {
        tries: input.retryOtpTries || input.retry_otp_tries || input.otpTries || input.otp_tries,
        delayMs: input.otpDelayMs || input.otp_delay_ms,
        receivedAfterMs: retryRequestedAt,
        excludeOtps
    });
    if (!pollResult.ok || !pollResult.otp) {
        return {
            ok: false,
            status: 400,
            error: pollResult.error || 'Không đọc được OTP mới',
            step: 'retry_read_email_otp',
            original,
            auto_otp: {
                success: false,
                source: pollResult.source || 'microsoft_graph',
                email: pollResult.email || maskEmailAddress(mailCreds.email),
                error: pollResult.error || 'Không thấy OTP mới của Shopee'
            }
        };
    }

    const committed = await commitEmailChangeState({
        telegramId: stateTelegramId,
        changeId,
        otp: pollResult.otp,
        seed: sendOtp.seed
    });

    if (committed.ok) {
        return {
            ok: true,
            body: {
                ...committed.body,
                fallback: 'fresh_otp',
                auto_otp: {
                    success: true,
                    source: pollResult.source,
                    email: pollResult.email,
                    attempt: pollResult.attempt,
                    fallback: 'fresh_otp'
                }
            }
        };
    }

    return {
        ok: false,
        status: committed.status || 400,
        error: committed.error,
        error_code: committed.error_code || '',
        step: `retry_${committed.step || 'change_email_commit'}`,
        original,
        auto_otp: {
            success: true,
            source: pollResult.source,
            email: pollResult.email,
            attempt: pollResult.attempt,
            fallback: 'fresh_otp'
        }
    };
}

async function resolveEmailChangeAccount(telegramId, input = {}) {
    const scopedTelegramId = String(telegramId || input.telegramId || input.telegram_id || '').trim();
    const useAllDatabase = parseBoolean(input.useAllDatabase ?? input.allDatabase ?? input.databaseWide ?? input.use_all_database, false);
    const lookupTelegramId = useAllDatabase ? '' : scopedTelegramId;
    const writeTelegramId = scopedTelegramId || 'bot_api';
    const requestProxy = await resolveActionProxy(input.proxy || '', input.type || input.proxyType || 'http');

    if (input.cookie || input.spcSt || input.spc_st) {
        const cookie = normalizeManualShopeeCookie(input);
        return {
            ok: true,
            account: null,
            candidate: {
                source: 'manual',
                accountId: '',
                username: input.username || 'Cookie bot gửi',
                cookie,
                formattedProxy: requestProxy.formattedProxy,
                proxySource: requestProxy.proxySource || ''
            }
        };
    }

    const loginUsername = String(input.username || '').trim();
    const loginPassword = String(input.password || '').trim();
    const loginCookieInput = String(input.cookieInput || input.cookie_input || input.spcF || input.spc_f || '').trim();
    const rawLine = String(input.rawLine || input.raw_line || '').trim();
    const phoneHint = String(input.phone || input.phoneHint || input.phone_hint || '').trim();

    if (hasSpcSt(loginCookieInput)) {
        return {
            ok: true,
            account: null,
            candidate: {
                source: 'manual_cookie_input',
                accountId: '',
                username: loginUsername || 'Cookie nhập tay',
                cookie: normalizeCookieInput(loginCookieInput),
                formattedProxy: requestProxy.formattedProxy,
                proxySource: requestProxy.proxySource || ''
            }
        };
    }

    const savedSessionOr = [];
    if (rawLine) savedSessionOr.push({ rawInput: rawLine });
    if (loginUsername) savedSessionOr.push({ username: loginUsername });
    if (phoneHint) savedSessionOr.push({ phoneHint });
    if (savedSessionOr.length) {
        const savedQuery = { cookie: /SPC_ST=/i, $or: savedSessionOr };
        if (lookupTelegramId) savedQuery.telegramId = lookupTelegramId;
        const savedEntry = await findSavedShopeeSessionAccount(savedQuery);
        const savedAccount = savedEntry?.account;
        if (savedAccount) {
            return {
                ok: true,
                account: savedAccount,
                candidate: {
                    source: 'account_saved_session',
                    accountId: String(savedAccount._id),
                    accountDbName: savedEntry.dbName,
                    username: savedAccount.username || loginUsername || '',
                    cookie: savedAccount.cookie || '',
                    formattedProxy: requestProxy.formattedProxy || savedAccount.proxy || '',
                    proxySource: requestProxy.proxySource || savedAccount.proxySource || ''
                }
            };
        }
    }

    if (loginUsername && loginPassword && loginCookieInput) {
        const formattedProxy = requestProxy.formattedProxy || '';
        const loginResult = await loginShopeeWithPassword({
            username: loginUsername,
            password: loginPassword,
            cookieInput: loginCookieInput,
            proxy: formattedProxy
        });

        if (!loginResult.success || !hasSpcSt(loginResult.cookie)) {
            return {
                ok: false,
                status: 400,
                error: loginResult.error || 'Không login được Shopee để đổi email',
                login_attempts: loginResult.attempts || []
            };
        }

        let account = null;
        try {
            const accountLookup = {
                telegramId: writeTelegramId,
                $or: [{ username: loginResult.accountInfo?.username || loginUsername }]
            };
            if (rawLine) accountLookup.$or.push({ rawInput: rawLine });
            account = await Account.findOneAndUpdate(
                accountLookup,
                {
                    $set: {
                        telegramId: writeTelegramId,
                        telegramUser: input.telegramUser || {},
                        rawInput: rawLine,
                        username: loginResult.accountInfo?.username || loginUsername,
                        phoneHint,
                        cookie: loginResult.cookie,
                        proxy: formattedProxy,
                        proxySource: requestProxy.proxySource || (formattedProxy ? 'manual' : ''),
                        proxyAssignedAt: formattedProxy ? new Date() : undefined,
                        loginMethod: 'password',
                        accountInfo: loginResult.accountInfo || {},
                        status: 'Đăng nhập OK',
                        lastChecked: new Date()
                    }
                },
                { upsert: true, new: true, sort: { _id: -1 } }
            );
        } catch (error) {}

        return {
            ok: true,
            account,
            candidate: {
                source: account ? 'account_login' : 'manual_login',
                accountId: account ? String(account._id) : '',
                username: loginResult.accountInfo?.username || loginUsername,
                cookie: loginResult.cookie,
                formattedProxy,
                proxySource: requestProxy.proxySource || ''
            }
        };
    }

    const baseQuery = { cookie: /SPC_ST=/i };
    if (lookupTelegramId) baseQuery.telegramId = lookupTelegramId;
    if (input.accountId) {
        if (!mongoose.Types.ObjectId.isValid(input.accountId)) {
            return { ok: false, status: 400, error: 'accountId không hợp lệ' };
        }
        const accountEntry = await findSavedShopeeSessionAccount({ ...baseQuery, _id: input.accountId });
        const account = accountEntry?.account;
        if (!account) return { ok: false, status: 404, error: 'Không tìm thấy account/session Shopee này' };
        return {
            ok: true,
            account,
            candidate: {
                source: 'account',
                accountId: String(account._id),
                accountDbName: accountEntry.dbName,
                username: account.username || '',
                cookie: account.cookie || '',
                formattedProxy: requestProxy.formattedProxy || account.proxy || '',
                proxySource: requestProxy.proxySource || account.proxySource || ''
            }
        };
    }

    if (input.username) {
        const accountEntry = await findSavedShopeeSessionAccount(
            { ...baseQuery, username: String(input.username).trim() },
            { _id: -1 }
        );
        const account = accountEntry?.account;
        if (!account) return { ok: false, status: 404, error: 'Không tìm thấy account theo username' };
        return {
            ok: true,
            account,
            candidate: {
                source: 'account',
                accountId: String(account._id),
                accountDbName: accountEntry.dbName,
                username: account.username || '',
                cookie: account.cookie || '',
                formattedProxy: requestProxy.formattedProxy || account.proxy || '',
                proxySource: requestProxy.proxySource || account.proxySource || ''
            }
        };
    }

    const accountEntries = await findSavedShopeeSessionAccounts(baseQuery, { _id: -1 }, 20);
    if (accountEntries.length === 1) {
        const { account, dbName } = accountEntries[0];
        return {
            ok: true,
            account,
            candidate: {
                source: 'account',
                accountId: String(account._id),
                accountDbName: dbName,
                username: account.username || '',
                cookie: account.cookie || '',
                formattedProxy: requestProxy.formattedProxy || account.proxy || '',
                proxySource: requestProxy.proxySource || account.proxySource || ''
            }
        };
    }

    return {
        ok: false,
        status: 400,
        error: 'Có nhiều session. Gửi accountId hoặc username để đổi đúng tài khoản.',
        accounts: accountEntries.map(({ account, dbName }) => ({
            account_id: String(account._id),
            db: dbName,
            username: account.username || '',
            status: account.status || '',
            lastChecked: account.lastChecked || null
        }))
    };
}

function emailChangeStateKey(telegramId, changeId) {
    return `shopee_email_change:${telegramId}:${changeId}`;
}

async function saveEmailChangeState(telegramId, value) {
    const changeId = crypto.randomBytes(8).toString('hex');
    await BotState.findOneAndUpdate(
        { key: emailChangeStateKey(telegramId, changeId) },
        { $set: { value: { ...value, changeId, createdAt: new Date().toISOString() }, updatedAt: new Date() } },
        { upsert: true }
    );
    return changeId;
}

async function loadEmailChangeState(telegramId, changeId) {
    const state = await BotState.findOne({ key: emailChangeStateKey(telegramId, changeId) });
    if (!state?.value) return { ok: false, status: 404, error: 'Không tìm thấy phiên đổi email hoặc đã hết hạn' };
    const createdAt = new Date(state.value.createdAt || state.updatedAt || 0).getTime();
    if (!createdAt || Date.now() - createdAt > EMAIL_CHANGE_STATE_TTL_MS) {
        await BotState.deleteOne({ key: emailChangeStateKey(telegramId, changeId) }).catch(() => {});
        return { ok: false, status: 410, error: 'Phiên đổi email đã hết hạn, hãy start lại' };
    }
    return { ok: true, state };
}

async function commitEmailChangeState({ telegramId, changeId, otp, emailOtpToken, seed }) {
    const loaded = await loadEmailChangeState(telegramId, changeId);
    if (!loaded.ok) return loaded;

    const value = loaded.state.value;
    const agent = getProxyAgent(value.proxy || '');
    let finalEmailOtpToken = String(emailOtpToken || '').trim();
    let verifyResult = null;
    const cleanOtp = String(otp || '').trim();

    if (!finalEmailOtpToken) {
        if (!cleanOtp) return { ok: false, status: 400, error: 'Thiếu otp hoặc emailOtpToken' };
        
        if (cleanOtp.length > 10 && !/^\d+$/.test(cleanOtp)) {
            let signature = cleanOtp;
            const urlMatch = signature.match(/signature=([a-zA-Z0-9_-]+)/i);
            if (urlMatch) signature = urlMatch[1];
            
            verifyResult = await shopeeVerifyEmailLink(value.spcSt, signature, value.newEmail, value.fingerprint, agent);
            if (!verifyResult.ok) return { ok: false, status: 400, error: verifyResult.error, error_code: verifyResult.error_code || '', step: 'verify_email_link' };
            finalEmailOtpToken = verifyResult.token || signature;
        } else {
            verifyResult = await shopeeVerifyEmailOtp(value.spcSt, value.newEmail, cleanOtp, seed || value.seed, value.fingerprint, agent);
            if (!verifyResult.ok) return { ok: false, status: 400, error: verifyResult.error, error_code: verifyResult.error_code || '', step: 'verify_email_otp' };
            finalEmailOtpToken = verifyResult.token;
        }
    }

    const commitResult = await shopeeChangeEmailCommit(
        value.spcSt,
        value.changeToken,
        value.newEmail,
        finalEmailOtpToken,
        value.fingerprint,
        agent
    );

    if (!commitResult.ok) return { ok: false, status: 400, error: commitResult.error, error_code: commitResult.error_code || '', step: 'change_email_commit' };

    if (value.accountId && mongoose.Types.ObjectId.isValid(value.accountId)) {
        const accountUpdateQuery = { _id: value.accountId };
        if (value.accountTelegramId) accountUpdateQuery.telegramId = String(value.accountTelegramId);
        const AccountModel = getShopeeSessionAccountModel(value.accountDbName);
        await AccountModel.updateOne(
            accountUpdateQuery,
            {
                $set: {
                    'accountInfo.email': value.newEmail,
                    emailChangeStatus: 'OK',
                    emailChangeLastAt: new Date(),
                    emailChangeLastEmail: value.newEmail
                }
            }
        ).catch(() => {});
    }

    await BotState.deleteOne({ key: emailChangeStateKey(telegramId, changeId) }).catch(() => {});

    return {
        ok: true,
        body: {
            success: true,
            changed: true,
            subscribe_newsletter: true,
            account_id: value.accountId || '',
            username: value.username || '',
            new_email: maskEmailAddress(value.newEmail),
            spc_st: value.spcSt ? `SPC_ST=${value.spcSt}` : '',
            change_id: changeId,
            step: 'done'
        }
    };
}

function isMongoObjectIdValue(value) {
    return /^[a-f\d]{24}$/i.test(String(value || '').trim());
}

function cleanMailAdditionLine(line) {
    return String(line || '')
        .replace(/\r/g, '')
        .replace(/SPC\s+F=/gi, 'SPC_F=')
        .replace(/SPC\s+ST=/gi, 'SPC_ST=')
        .replace(/^\s*\d+[\).\-\s]+/, '')
        .trim();
}

function extractMailAdditionEntriesFromText(rawText) {
    const text = String(rawText || '').replace(/\r\n/g, '\n').replace(/\r/g, '\n');
    const entries = [];
    const pushEntry = value => {
        const cleaned = cleanMailAdditionLine(value);
        if (cleaned && cleaned.includes('@') && cleaned.includes('|')) entries.push(cleaned);
    };

    const accountBlocks = text.split(/-{2,}\s*\[\s*ACCOUNT\s+\d+\s*\]\s*-{2,}/i).map(block => block.trim()).filter(Boolean);
    if (accountBlocks.length > 1 || /📌\s*TÀI KHOẢN|EMAIL\s*&\s*KHÔI PHỤC/i.test(text)) {
        for (const block of accountBlocks.length > 1 ? accountBlocks : [text]) {
            const lines = block.split('\n').map(line => cleanMailAdditionLine(line)).filter(Boolean);
            let accountLine = '';
            let emailLine = '';
            for (let i = 0; i < lines.length; i += 1) {
                const line = lines[i];
                if (/SPC_F=|SPC_ST=/i.test(line) && line.includes('|')) {
                    accountLine = line;
                }
                if (isValidEmailAddress(line.split('|')[0]) || /[\w.+%-]+@[\w.-]+\.[A-Za-z]{2,}/.test(line)) {
                    emailLine = line;
                    if (accountLine) break;
                }
            }
            if (accountLine && /[\w.+%-]+@[\w.-]+\.[A-Za-z]{2,}/.test(accountLine)) {
                pushEntry(accountLine);
            } else if (accountLine && emailLine) {
                pushEntry(`${accountLine}|${emailLine}`);
            }
        }
    }

    for (const line of text.split('\n')) {
        const cleaned = cleanMailAdditionLine(line);
        if (!cleaned || !cleaned.includes('|') || !cleaned.includes('@')) continue;
        if (!/SPC_F=|SPC_ST=/i.test(cleaned)) continue;
        pushEntry(cleaned);
    }

    return [...new Set(entries)];
}

function parseShopeeMailAdditionEntry(entry) {
    if (typeof entry === 'string') {
        const raw = cleanMailAdditionLine(entry);
        const parts = raw.split('|').map(part => part.trim()).filter(Boolean);
        const emailIndex = parts.findIndex(part => isValidEmailAddress(part));

        if (emailIndex === -1) {
            return { raw, cookie: raw, accountId: '', email: '', proxy: '', proxyType: '', username: '', password: '', phone: '', spcF: '' };
        }

        const email = parts[emailIndex];
        const beforeEmail = parts.slice(0, emailIndex);
        const afterEmail = parts.slice(emailIndex + 1);
        let cookie = '';
        let accountId = '';
        let spcF = '';
        let username = '';
        let password = '';
        let phone = '';
        let mailPassword = '';
        let mailRefreshToken = '';
        let mailClientId = '';
        let proxy = '';

        const uuidRe = /^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$/i;
        for (const part of parts) {
            const normalized = part.replace(/SPC\s+F=/i, 'SPC_F=').replace(/SPC\s+ST=/i, 'SPC_ST=');
            const lower = normalized.toLowerCase();
            if (lower.includes('spc_st=')) {
                cookie = normalized;
            } else if (lower.startsWith('spc_f=')) {
                spcF = normalized;
            } else if (!mailRefreshToken && (normalized.startsWith('M.C') || (normalized.length > 80 && normalized.includes('.')))) {
                mailRefreshToken = normalized;
            } else if (!mailClientId && uuidRe.test(normalized)) {
                mailClientId = normalized;
            }
        }

        if (!cookie && beforeEmail.length === 1 && isMongoObjectIdValue(beforeEmail[0]) && !/[=;]/.test(beforeEmail[0])) {
            accountId = beforeEmail[0];
        }

        if (!cookie && beforeEmail.length >= 4 && spcF) {
            username = beforeEmail[0] || '';
            password = beforeEmail[1] || '';
            phone = beforeEmail.find(part => /^(\+?84|0)?[35789]\d{8}$/.test(part.replace(/\D/g, ''))) || '';
        }

        if (!cookie && !spcF && beforeEmail.length) {
            const cookieCandidate = beforeEmail.join('|');
            if (/SPC_ST=/i.test(cookieCandidate) || /;/.test(cookieCandidate)) cookie = cookieCandidate;
        }

        mailPassword = afterEmail.find(part => part && part !== mailRefreshToken && part !== mailClientId) || '';
        proxy = afterEmail.find(part => /^((https?|socks[45]):\/\/)?[^@\s:]+:\d+(:[^|\s]+:[^|\s]+)?$/i.test(part)) || '';

        if (isMongoObjectIdValue(cookie) && !/[=;]/.test(cookie)) {
            accountId = cookie;
            cookie = '';
        }

        return { raw, cookie, accountId, email, proxy, proxyType: '', username, password, phone, spcF, mailPassword, mailRefreshToken, mailClientId };
    }

    const value = entry && typeof entry === 'object' ? entry : {};
    let cookie = String(value.cookie || value.spcSt || value.spc_st || value.SPC_ST || value.session || '').trim();
    let accountId = String(value.accountId || value.account_id || value.id || '').trim();
    const email = String(value.email || value.mail || value.newEmail || value.new_email || '').trim();
    const proxy = String(value.proxy || '').trim();
    const proxyType = String(value.proxyType || value.proxy_type || value.type || '').trim();
    const username = String(value.username || value.user || '').trim();
    const password = String(value.password || value.pass || '').trim();
    const phone = String(value.phone || value.phoneHint || value.phone_hint || '').trim();
    const spcF = String(value.spcF || value.spc_f || value.SPC_F || value.cookieInput || value.cookie_input || '').trim();

    if (!accountId && isMongoObjectIdValue(cookie) && !/[=;]/.test(cookie)) {
        accountId = cookie;
        cookie = '';
    }

    return { raw: value.raw || value.rawLine || '', cookie, accountId, email, proxy, proxyType, username, password, phone, spcF };
}

function getMailAdditionDedupeKey(entry) {
    const email = String(entry.email || '').trim().toLowerCase();
    const spcSt = String(entry.cookie || '').match(/SPC_ST=([^;|\s]+)/i)?.[1] || '';
    const accountKey = spcSt
        ? `spc_st:${spcSt}`
        : [
            String(entry.accountId || '').trim(),
            String(entry.username || '').trim().toLowerCase(),
            String(entry.phone || '').replace(/\D/g, ''),
            String(entry.spcF || '').trim()
        ].join('|');
    return `${accountKey}|${email}`;
}

function normalizeShopeeMailAdditionEntries(input = {}) {
    if (Array.isArray(input.entries)) return input.entries;
    if (Array.isArray(input.items)) return input.items;

    const rawLine = String(input.rawLine || input.raw_line || input.line || input.entry || '').trim();
    if (rawLine) return extractMailAdditionEntriesFromText(rawLine);

    const rawData = String(input.rawData || input.raw || input.lines || input.text || input.data || '').trim();
    if (rawData) return extractMailAdditionEntriesFromText(rawData);

    if (input.cookie || input.spcSt || input.spc_st || input.accountId || input.account_id || input.email || input.mail || input.newEmail || input.new_email) {
        return [input];
    }

    return [];
}

async function resolveShopeeMailAdditionTarget(parsed, scope, requestProxy, requestProxyType) {
    const resolvedProxy = await resolveActionProxy(
        parsed.proxy || requestProxy,
        parsed.proxyType || requestProxyType || 'http',
        { manualSource: 'manual' }
    );
    const formattedProxy = resolvedProxy.formattedProxy || '';

    if (parsed.cookie) {
        return {
            ok: true,
            source: 'manual',
            cookie: normalizeSpcStCookieForSeller(parsed.cookie),
            formattedProxy,
            proxySource: resolvedProxy.proxySource || '',
            accountId: '',
            username: 'Manual cookie',
            candidate: null
        };
    }

    if (!parsed.accountId) {
        if (parsed.username && parsed.password && parsed.spcF) {
            const loginResult = await loginShopeeWithPassword({
                username: parsed.username,
                password: parsed.password,
                cookieInput: parsed.spcF,
                proxy: formattedProxy
            });
            if (!loginResult.success || !hasSpcSt(loginResult.cookie)) {
                return {
                    ok: false,
                    error: loginResult.error || 'Không login được Shopee để lấy SPC_ST',
                    login_attempts: loginResult.attempts || []
                };
            }
            return {
                ok: true,
                source: 'password_login',
                cookie: loginResult.cookie,
                formattedProxy,
                proxySource: resolvedProxy.proxySource || '',
                accountId: '',
                username: loginResult.accountInfo?.username || parsed.username,
                candidate: null,
                accountInfo: loginResult.accountInfo || null,
                login_attempts: loginResult.attempts || []
            };
        }

        return { ok: false, error: 'Thiếu SPC_ST hoặc bộ TK|MK|SPC_F' };
    }

    const useAllDatabase = !scope || scope.source === 'database_api' || scope.databaseWide;
    const sessionTelegramId = useAllDatabase ? '' : scope.telegramId;
    const candidates = await buildSavedShopeeSessionCandidates(sessionTelegramId, {
        accountId: parsed.accountId,
        useProxy: true,
        preferFallbackProxy: Boolean(formattedProxy),
        proxy: formattedProxy
    }, formattedProxy);
    const candidate = candidates.find(item => String(item.accountId || '') === String(parsed.accountId)) || candidates[0];

    if (!candidate?.cookie) {
        return { ok: false, error: 'Không tìm thấy session Shopee có SPC_ST cho accountId này' };
    }

    const finalProxy = formattedProxy || candidate.formattedProxy || '';
    if (resolvedProxy.proxySource === 'system' && finalProxy) {
        await persistCandidateProxy(candidate, finalProxy, 'system');
    }

    return {
        ok: true,
        source: candidate.source || 'account',
        cookie: candidate.cookie,
        formattedProxy: finalProxy,
        proxySource: resolvedProxy.proxySource || candidate.proxySource || '',
        accountId: candidate.accountId || parsed.accountId,
        username: candidate.username || '',
        candidate,
        accountInfo: candidate.accountInfo || null
    };
}

function normalizeShopeeActionCookieInput(value, preferredType = 'auto') {
    const raw = String(value || '').trim();
    if (!raw) return '';
    if (preferredType === 'spc_st') return normalizeSpcStCookieForSeller(raw);
    if (preferredType === 'spc_f' && raw && !/[=;]/.test(raw)) return `SPC_F=${raw}`;
    if (/SPC_ST=/i.test(raw) || /SPC_F=/i.test(raw) || /csrftoken=|language=|;/i.test(raw)) return raw;
    return normalizeCookieInput(raw);
}

function normalizeShopeeActionAccountInput(input = {}) {
    const rawLine = String(
        input.accountLine
        || input.account_line
        || input.rawLine
        || input.raw_line
        || input.line
        || input.account
        || ''
    ).trim();
    const parsedLine = rawLine ? parseAccountLine(rawLine) : {};
    const explicitSpcSt = String(input.spcSt || input.spc_st || input.SPC_ST || '').trim();
    const cookieRaw = explicitSpcSt
        || String(input.cookie || input.session || input.shopeeCookie || input.shopee_cookie || parsedLine.cookie || '').trim();
    const cookie = normalizeShopeeActionCookieInput(cookieRaw, explicitSpcSt ? 'spc_st' : 'auto');
    const spcFInput = String(input.spcF || input.spc_f || input.SPC_F || input.cookieInput || input.cookie_input || '').trim();
    const spcF = normalizeShopeeActionCookieInput(spcFInput || (hasSpcF(cookie) ? cookie : ''), 'spc_f');

    return {
        rawLine,
        accountId: String(input.accountId || input.account_id || input.id || '').trim(),
        username: String(input.username || input.user || parsedLine.username || '').trim(),
        password: String(input.password || input.pass || parsedLine.password || '').trim(),
        phone: String(input.phone || input.phoneHint || input.phone_hint || parsedLine.phoneHint || '').trim(),
        cookie,
        spcF,
        proxy: String(input.proxy || '').trim(),
        proxyType: String(input.proxyType || input.proxy_type || input.type || 'http').trim()
    };
}

async function resolveShopeeActionSession(req, input = {}) {
    const parsed = normalizeShopeeActionAccountInput(input);
    const resolvedProxy = await resolveActionProxy(parsed.proxy, parsed.proxyType || 'http', { manualSource: 'manual' });
    const formattedProxy = resolvedProxy.formattedProxy || '';

    if (parsed.cookie && hasSpcSt(parsed.cookie)) {
        return {
            ok: true,
            source: 'manual',
            cookie: normalizeSpcStCookieForSeller(parsed.cookie),
            formattedProxy,
            proxySource: resolvedProxy.proxySource || '',
            accountId: '',
            username: parsed.username || 'Cookie nhập tay',
            phone: parsed.phone,
            candidate: null
        };
    }

    if (parsed.accountId) {
        if (!MONGO_URI && !SUPABASE_URL) {
            return { ok: false, error: 'Cần cấu hình database để tra cứu tài khoản theo accountId' };
        }
        await connectToDatabase();
        startDeduplicationWorker();

        let scope = { ok: true, source: 'database_api', telegramId: '', databaseWide: true };
        try {
            const requestedScope = await getTelegramScopeFromRequest(req);
            if (requestedScope.ok) scope = requestedScope;
        } catch (error) {}

        const useAllDatabase = !scope || scope.source === 'database_api' || scope.databaseWide;
        const sessionTelegramId = useAllDatabase ? '' : scope.telegramId;
        const candidates = await buildSavedShopeeSessionCandidates(sessionTelegramId, {
            accountId: parsed.accountId,
            useProxy: true,
            preferFallbackProxy: Boolean(formattedProxy),
            proxy: formattedProxy
        }, formattedProxy);
        const candidate = candidates.find(item => String(item.accountId || '') === String(parsed.accountId)) || candidates[0];

        if (!candidate?.cookie || !hasSpcSt(candidate.cookie)) {
            return { ok: false, error: 'Không tìm thấy session Shopee có SPC_ST cho accountId này' };
        }

        const finalProxy = formattedProxy || candidate.formattedProxy || '';
        if (resolvedProxy.proxySource === 'system' && finalProxy) {
            await persistCandidateProxy(candidate, finalProxy, 'system');
        }

        return {
            ok: true,
            source: candidate.source || 'account',
            cookie: candidate.cookie,
            formattedProxy: finalProxy,
            proxySource: resolvedProxy.proxySource || candidate.proxySource || '',
            accountId: candidate.accountId || parsed.accountId,
            username: candidate.username || '',
            phone: parsed.phone,
            candidate
        };
    }

    if (parsed.username && parsed.password && hasSpcF(parsed.spcF || parsed.cookie)) {
        const loginResult = await loginShopeeWithPassword({
            username: parsed.username,
            password: parsed.password,
            cookieInput: parsed.spcF || parsed.cookie,
            proxy: formattedProxy
        });

        if (!loginResult.success || !hasSpcSt(loginResult.cookie)) {
            return {
                ok: false,
                error: loginResult.error || 'Không login được Shopee để lấy SPC_ST',
                login_attempts: loginResult.attempts || []
            };
        }

        return {
            ok: true,
            source: 'password_login',
            cookie: loginResult.cookie,
            formattedProxy,
            proxySource: resolvedProxy.proxySource || '',
            accountId: '',
            username: loginResult.accountInfo?.username || parsed.username,
            phone: parsed.phone,
            candidate: null,
            login_attempts: loginResult.attempts || []
        };
    }

    return { ok: false, error: 'Thiếu SPC_ST hoặc bộ TK|MK|SDT|SPC_F để login' };
}

function getCookieMapValue(cookieMap, name) {
    const foundKey = Object.keys(cookieMap || {}).find(key => key.toLowerCase() === String(name).toLowerCase());
    return foundKey ? cookieMap[foundKey] : '';
}

function setCookieMapValue(cookieMap, name, value) {
    for (const key of Object.keys(cookieMap || {})) {
        if (key.toLowerCase() === String(name).toLowerCase() && key !== name) delete cookieMap[key];
    }
    cookieMap[name] = value;
}

function buildShopeeActionCookie(cookie, options = {}) {
    const includeDefaultSpcF = options.includeDefaultSpcF !== false;
    const normalized = normalizeSpcStCookieForSeller(cookie);
    const cookieMap = parseCookieString(normalized);
    const spcSt = getCookieMapValue(cookieMap, 'SPC_ST');
    if (!spcSt) throw new Error('Session thiếu SPC_ST');

    setCookieMapValue(cookieMap, 'SPC_ST', spcSt);
    if (!getCookieMapValue(cookieMap, 'csrftoken')) {
        setCookieMapValue(cookieMap, 'csrftoken', crypto.randomBytes(16).toString('hex'));
    }
    if (includeDefaultSpcF && !getCookieMapValue(cookieMap, 'SPC_F')) {
        setCookieMapValue(cookieMap, 'SPC_F', 'YPByHuJJks2b7GpDwIdZp6ONQwyaN4yv');
    }
    if (!getCookieMapValue(cookieMap, 'language')) {
        setCookieMapValue(cookieMap, 'language', 'vi');
    }

    return {
        cookieStr: serializeCookies(cookieMap),
        csrfToken: getCookieMapValue(cookieMap, 'csrftoken'),
        spcSt: getCookieMapValue(cookieMap, 'SPC_ST')
    };
}

function buildShopeeActionSpcStSession(cookie) {
    const session = buildShopeeActionCookie(cookie, { includeDefaultSpcF: false });
    const csrfToken = crypto.randomBytes(16).toString('hex');
    const cookieMap = parseCookieString(session.cookieStr);
    setCookieMapValue(cookieMap, 'csrftoken', csrfToken);
    return {
        ...session,
        csrfToken,
        cookieStr: serializeCookies(cookieMap),
        spcStCookie: `SPC_ST=${session.spcSt}`,
        mallCsrfCookie: `csrftoken=${csrfToken}; SPC_ST=${session.spcSt}`,
        mallSpcFirstCookie: `SPC_ST=${session.spcSt}; csrftoken=${csrfToken}`
    };
}

function randomUuid() {
    return crypto.randomUUID ? crypto.randomUUID() : [
        crypto.randomBytes(4).toString('hex'),
        crypto.randomBytes(2).toString('hex'),
        crypto.randomBytes(2).toString('hex'),
        crypto.randomBytes(2).toString('hex'),
        crypto.randomBytes(6).toString('hex')
    ].join('-');
}

function normalizeVietnamPhone(value) {
    const digits = String(value || '').replace(/\D/g, '');
    if (!digits) return '';
    if (digits.length === 9) return `0${digits}`;
    if (digits.length === 11 && digits.startsWith('84')) return `0${digits.slice(2)}`;
    if (digits.length === 12 && digits.startsWith('840')) return `0${digits.slice(3)}`;
    return digits;
}

function buildVietnamPhoneCreateVariants(value) {
    const local = normalizeVietnamPhone(value);
    if (!local) return [];
    const withoutLeadingZero = local.startsWith('0') ? local.slice(1) : local;
    return [...new Set([
        local,
        withoutLeadingZero,
        withoutLeadingZero ? `84${withoutLeadingZero}` : ''
    ].filter(Boolean))];
}

function compactShopeeApiPayload(data) {
    if (!data || typeof data !== 'object') return cleanDisplayString(data) || '';
    const message = cleanDisplayString(data.error_msg || data.message || data.msg || data.detail);
    const code = data.error ?? data.error_code ?? data.code ?? '';
    if (message || code !== '') return `${message || 'Shopee API error'}${code !== '' ? ` (${code})` : ''}`;
    try {
        return JSON.stringify(data).slice(0, 500);
    } catch (error) {
        return 'Shopee API error';
    }
}

function assertShopeeApiOk(response, label) {
    const data = response?.data || {};
    if (!response || response.status < 200 || response.status >= 300) {
        throw new Error(`${label} HTTP ${response?.status || 0}: ${compactShopeeApiPayload(data)}`);
    }
    if (data && typeof data === 'object' && data.error !== undefined && data.error !== null && data.error !== 0) {
        throw new Error(`${label}: ${compactShopeeApiPayload(data)}`);
    }
}

function isShopeeInvalidPhoneResponse(response) {
    const text = compactShopeeApiPayload(response?.data).toLowerCase();
    return /phone|sđt|so dien thoai|số điện thoại/.test(text) && /invalid|không hợp lệ|khong hop le/.test(text);
}

function normalizeShopeeAddressStateName(value) {
    return cleanDisplayString(value).replace(/^(tỉnh|thành phố)\s+/i, '').trim();
}

function normalizeShopeeAdminComparable(value, stripPrefix = true) {
    let text = normalizeMatchText(value);
    if (stripPrefix) {
        text = text.replace(/^(tinh|thanh pho|tp|quan|huyen|thi xa|xa|phuong|thi tran)\s+/, '').trim();
    }
    return text;
}

function shopeeAdminNamesMatch(expected, actual) {
    const expectedFull = normalizeShopeeAdminComparable(expected, false);
    const actualFull = normalizeShopeeAdminComparable(actual, false);
    if (!expectedFull || !actualFull) return false;
    if (expectedFull === actualFull) return true;
    return normalizeShopeeAdminComparable(expected, true) === normalizeShopeeAdminComparable(actual, true);
}

function normalizeAddressKitText(value) {
    return cleanDisplayString(value)
        .normalize('NFD')
        .replace(/[\u0300-\u036f]/g, '')
        .replace(/đ/g, 'd')
        .replace(/Đ/g, 'D')
        .toLowerCase()
        .replace(/[^a-z0-9]+/g, ' ')
        .trim();
}

function normalizeAddressKitKey(value) {
    return normalizeAddressKitText(value).replace(/\s+/g, '');
}

function stripAddressKitAdminPrefix(value) {
    return normalizeAddressKitText(value)
        .replace(/^(tinh|thanh pho|tp|quan|huyen|thi xa|xa|phuong|thi tran)\s+/, '')
        .trim();
}

function addressKitPartKeys(value) {
    const fullKey = normalizeAddressKitKey(value);
    const strippedKey = stripAddressKitAdminPrefix(value).replace(/\s+/g, '');
    return new Set([fullKey, strippedKey].filter(Boolean));
}

function addressKitNamesMatch(expected, actual) {
    const expectedKeys = addressKitPartKeys(expected);
    const actualKeys = addressKitPartKeys(actual);
    for (const key of expectedKeys) {
        if (actualKeys.has(key)) return true;
    }
    return false;
}

function addressKitTextIncludesName(addressText, adminName) {
    const normalizedAddress = normalizeAddressKitText(addressText);
    const fullName = normalizeAddressKitText(adminName);
    const strippedName = stripAddressKitAdminPrefix(adminName);
    return Boolean(
        (fullName && normalizedAddress.includes(fullName))
        || (strippedName && normalizedAddress.includes(strippedName))
    );
}

function splitAddressKitParts(value) {
    return cleanDisplayString(value)
        .replace(/,\s*(việt nam|viet nam)\s*$/i, '')
        .replace(/\s*(việt nam|viet nam)\s*$/i, '')
        .split(',')
        .map(part => cleanDisplayString(part))
        .filter(Boolean);
}

function isLegacyDistrictAddressPart(value, province) {
    const key = normalizeAddressKitText(value);
    return key !== normalizeAddressKitText(province) && /^(quan|huyen|thi xa|tp|thanh pho)\b/.test(key);
}

function buildAddressKitDetailLine(inputAddress, commune, province, fallback = '') {
    const communeKey = normalizeAddressKitKey(commune);
    const provinceKeys = addressKitPartKeys(province);
    const parts = splitAddressKitParts(inputAddress)
        .filter(part => normalizeAddressKitKey(part) !== communeKey)
        .filter(part => !provinceKeys.has(normalizeAddressKitKey(part)))
        .filter(part => normalizeAddressKitText(part) !== 'viet nam')
        .filter(part => !isLegacyDistrictAddressPart(part, province));
    return cleanDisplayString(parts.join(', ')) || cleanDisplayString(fallback) || cleanDisplayString(inputAddress);
}

function buildAddressKitFullAddress(addressLine, commune, province) {
    return [addressLine, commune, province, 'Việt Nam'].map(part => cleanDisplayString(part)).filter(Boolean).join(', ');
}

function assertAddressKitLatestUnits(province, commune) {
    if (!province || !commune) {
        throw new Error('AddressKit không trả về đủ Tỉnh/Thành phố và Xã/Phường mới');
    }
    if (normalizeAddressKitKey(province) === normalizeAddressKitKey(commune)) {
        throw new Error('AddressKit trả về Tỉnh/Thành phố và Xã/Phường bị trùng nhau');
    }
}

function assertAddressKitTwoLevelCatalog(rawCommunes) {
    const oldLevelSample = (rawCommunes || []).find(item => (
        cleanDisplayString(item?.districtCode)
        || cleanDisplayString(item?.districtName)
    ));
    if (oldLevelSample) {
        throw new Error(`AddressKit effectiveDate=${ADDRESS_KIT_EFFECTIVE_DATE} đang trả danh mục 3 cấp cũ; chỉ chấp nhận danh mục mới 2 cấp.`);
    }
}

async function sleepMs(ms) {
    await new Promise(resolve => setTimeout(resolve, ms));
}

async function fetchAddressKitJson(pathname, options = {}) {
    let lastError = null;
    for (let attempt = 0; attempt < 3; attempt += 1) {
        try {
            const response = await axios({
                method: options.method || 'GET',
                url: `${ADDRESS_KIT_BASE_URL}${pathname}`,
                data: options.data,
                headers: {
                    Accept: 'application/json',
                    'Content-Type': 'application/json',
                    ...(options.headers || {})
                },
                timeout: ADDRESS_KIT_TIMEOUT_MS,
                validateStatus: () => true
            });
            if (response.status === 429) {
                lastError = new Error('AddressKit đang giới hạn tần suất. Vui lòng thử lại sau vài giây.');
                await sleepMs(700 * (attempt + 1));
                continue;
            }
            if (response.status < 200 || response.status >= 300) {
                const message = response.data?.errorMessage || response.data?.message || `AddressKit lỗi HTTP ${response.status}`;
                throw new Error(message);
            }
            return response.data || {};
        } catch (error) {
            lastError = error;
            if (attempt < 2) await sleepMs(500 * (attempt + 1));
        }
    }
    throw lastError || new Error('Không gọi được AddressKit');
}

async function getAddressKitLatestCommunes() {
    if (!addressKitCommunesPromise) {
        addressKitCommunesPromise = fetchAddressKitJson(`/${ADDRESS_KIT_EFFECTIVE_DATE}/communes`)
            .then(data => {
                const rawCommunes = Array.isArray(data.communes) ? data.communes : [];
                assertAddressKitTwoLevelCatalog(rawCommunes);
                return rawCommunes.map(item => ({
                    code: cleanDisplayString(item.code),
                    name: cleanDisplayString(item.name),
                    provinceCode: cleanDisplayString(item.provinceCode),
                    provinceName: cleanDisplayString(item.provinceName)
                })).filter(item => item.code && item.name && item.provinceName);
            })
            .catch(error => {
                addressKitCommunesPromise = null;
                throw error;
            });
    }
    return addressKitCommunesPromise;
}

function findAddressKitLatestCommune(communes, province, commune, communeCode = '', provinceCode = '') {
    const provinceKey = normalizeAddressKitKey(province);
    const communeKey = normalizeAddressKitKey(commune);
    if (communeCode) {
        const byCode = communes.find(item => item.code === communeCode);
        if (byCode && (!provinceCode || byCode.provinceCode === provinceCode) && (!provinceKey || addressKitNamesMatch(byCode.provinceName, province))) {
            return byCode;
        }
    }
    return communes.find(item => (
        normalizeAddressKitKey(item.name) === communeKey
        && (!provinceCode || item.provinceCode === provinceCode)
        && (!provinceKey || addressKitNamesMatch(item.provinceName, province))
    ));
}

function addressKitTextHasLegacyDistrictSegment(address, province) {
    return splitAddressKitParts(address).some(part => isLegacyDistrictAddressPart(part, province));
}

function findAddressKitLatestMatchInText(address, communes, options = {}) {
    return [...communes]
        .sort((left, right) => right.name.length - left.name.length)
        .find(item => {
            if (!options.preferLatest && addressKitTextHasLegacyDistrictSegment(address, item.provinceName)) {
                return false;
            }
            return addressKitTextIncludesName(address, item.name)
                && addressKitTextIncludesName(address, item.provinceName);
        });
}

async function normalizeVietnamAddressWithAddressKit(address, expectedAdmin = {}) {
    const normalizedAddress = cleanDisplayString(address);
    if (!normalizedAddress) throw new Error('Thiếu địa chỉ để chuẩn hóa qua AddressKit');
    const cacheKey = [
        normalizeAddressKitKey(normalizedAddress),
        normalizeAddressKitKey(expectedAdmin.province),
        normalizeAddressKitKey(expectedAdmin.commune),
        cleanDisplayString(expectedAdmin.provinceCode),
        cleanDisplayString(expectedAdmin.communeCode),
        cleanDisplayString(expectedAdmin.addressVersion)
    ].join('|');
    if (addressKitNormalizeCache.has(cacheKey)) return addressKitNormalizeCache.get(cacheKey);

    const pending = (async () => {
        const communes = await getAddressKitLatestCommunes();
        const expectedProvince = cleanDisplayString(expectedAdmin.province);
        const expectedCommune = cleanDisplayString(expectedAdmin.commune);
        const expectedProvinceCode = cleanDisplayString(expectedAdmin.provinceCode);
        const expectedCommuneCode = cleanDisplayString(expectedAdmin.communeCode);
        const preferLatest = (
            cleanDisplayString(expectedAdmin.addressVersion).toLowerCase() === 'new'
            || Boolean(expectedProvinceCode || expectedCommuneCode)
        );
        const explicitLatest = preferLatest
            ? findAddressKitLatestCommune(communes, expectedProvince, expectedCommune, expectedCommuneCode, expectedProvinceCode)
            : null;
        const matchedLatest = explicitLatest || findAddressKitLatestMatchInText(normalizedAddress, communes, { preferLatest });
        if (matchedLatest) {
            assertAddressKitLatestUnits(matchedLatest.provinceName, matchedLatest.name);
            const addressLine = buildAddressKitDetailLine(normalizedAddress, matchedLatest.name, matchedLatest.provinceName);
            return {
                source: 'addresskit-latest-match',
                addressLine,
                province: matchedLatest.provinceName,
                provinceCode: matchedLatest.provinceCode,
                commune: matchedLatest.name,
                communeCode: matchedLatest.code,
                fullAddress: buildAddressKitFullAddress(addressLine, matchedLatest.name, matchedLatest.provinceName)
            };
        }

        const converted = await fetchAddressKitJson('/convert', {
            method: 'POST',
            data: { oldAddress: normalizedAddress }
        });
        if (converted.errorCode) {
            throw new Error(converted.errorMessage || 'AddressKit không chuyển đổi được địa chỉ');
        }
        const newAddress = converted.newAddress || {};
        const latest = findAddressKitLatestCommune(communes, newAddress.province, newAddress.commune, cleanDisplayString(newAddress.code));
        if (!latest) {
            throw new Error(`AddressKit chưa xác nhận được đơn vị mới "${cleanDisplayString(newAddress.commune)}, ${cleanDisplayString(newAddress.province)}"`);
        }
        assertAddressKitLatestUnits(latest.provinceName, latest.name);
        const addressLine = cleanDisplayString(converted.parsedAddress?.addressLine)
            || buildAddressKitDetailLine(normalizedAddress, latest.name, latest.provinceName);
        return {
            source: 'addresskit-convert',
            addressLine,
            province: latest.provinceName,
            provinceCode: latest.provinceCode,
            commune: latest.name,
            communeCode: latest.code,
            fullAddress: buildAddressKitFullAddress(addressLine, latest.name, latest.provinceName),
            oldProvince: cleanDisplayString(converted.oldAddress?.province),
            oldDistrict: cleanDisplayString(converted.oldAddress?.district),
            oldCommune: cleanDisplayString(converted.oldAddress?.commune)
        };
    })();

    addressKitNormalizeCache.set(cacheKey, pending);
    try {
        return await pending;
    } catch (error) {
        addressKitNormalizeCache.delete(cacheKey);
        throw error;
    }
}

function buildShopeeAddressAdminInfo(requestedAdmin, autofillAdminInfo = {}) {
    const hasRequestedAdmin = Boolean(requestedAdmin.state || requestedAdmin.city || requestedAdmin.district);
    if (!hasRequestedAdmin) return { ...autofillAdminInfo };

    const autofillState = cleanDisplayString(autofillAdminInfo.admin_division_1);
    const autofillCity = cleanDisplayString(autofillAdminInfo.admin_division_2);
    const autofillDistrict = cleanDisplayString(autofillAdminInfo.admin_division_3);
    const stateMatches = !requestedAdmin.state || !autofillState || shopeeAdminNamesMatch(requestedAdmin.state, autofillState);
    const districtMatches = !requestedAdmin.district || !autofillDistrict || shopeeAdminNamesMatch(requestedAdmin.district, autofillDistrict);

    if (requestedAdmin.district && autofillDistrict && !districtMatches && !requestedAdmin.city) {
        throw new Error(`Autofill trả phường/xã lệch: ${autofillDistrict} thay vì ${requestedAdmin.district}`);
    }

    const adminInfo = {
        admin_division_1: requestedAdmin.state || autofillState || '',
        admin_division_2: requestedAdmin.city || '',
        admin_division_3: requestedAdmin.district || autofillDistrict || ''
    };

    if (!adminInfo.admin_division_2 && requestedAdmin.district && stateMatches && districtMatches && autofillCity) {
        adminInfo.admin_division_2 = autofillCity;
    }
    if (!adminInfo.admin_division_2 && !requestedAdmin.district && stateMatches && autofillCity) {
        adminInfo.admin_division_2 = autofillCity;
    }
    return adminInfo;
}

function pickShopeeAddressAdminInput(input = {}) {
    const state = normalizeShopeeAddressStateName(
        input.state
        || input.province
        || input.provinceName
        || input.province_name
        || input.tinh
        || input.addressLevel1
        || input.address_level1
        || input.admin_division_1
        || ''
    );
    const city = cleanDisplayString(
        input.city
        || input.districtName
        || input.district_name
        || input.quanHuyen
        || input.quan_huyen
        || input.addressLevel2
        || input.address_level2
        || input.admin_division_2
        || ''
    );
    const district = cleanDisplayString(
        input.ward
        || input.wardName
        || input.ward_name
        || input.xa
        || input.phuongXa
        || input.phuong_xa
        || input.addressLevel3
        || input.address_level3
        || input.admin_division_3
        || input.district
        || ''
    );
    const provinceCode = cleanDisplayString(
        input.provinceCode
        || input.province_code
        || input.addressLevel1Code
        || input.address_level1_code
        || ''
    );
    const communeCode = cleanDisplayString(
        input.wardCode
        || input.ward_code
        || input.communeCode
        || input.commune_code
        || input.addressLevel3Code
        || input.address_level3_code
        || ''
    );
    const addressVersion = cleanDisplayString(input.addressVersion || input.address_version || '');
    return { state, city, district, provinceCode, communeCode, addressVersion };
}

function getShopeeStoredAddressId(address = {}) {
    return cleanDisplayString(address.id || address.addressid || address.address_id || '');
}

function summarizeShopeeStoredAddress(address = {}) {
    if (!address || typeof address !== 'object') return null;
    return {
        id: getShopeeStoredAddressId(address),
        state: cleanDisplayString(address.state),
        city: cleanDisplayString(address.city),
        district: cleanDisplayString(address.district),
        address: cleanDisplayString(address.address),
        phone: cleanDisplayString(address.phone),
        vn_data_version: cleanDisplayString(address.vn_data_version),
        vn_data_update_banner: cleanDisplayString(address.vn_data_update_banner),
        is_invalid: Boolean(address.is_invalid)
    };
}

function findShopeeStoredAddress(addresses, addressId, expected = {}) {
    const idKey = cleanDisplayString(addressId);
    if (idKey) {
        const byId = (addresses || []).find(item => getShopeeStoredAddressId(item) === idKey);
        if (byId) return byId;
    }

    const expectedPhoneDigits = String(expected.phone || '').replace(/\D/g, '');
    const expectedAddressKey = normalizeAddressKitKey(expected.address || '');
    return (addresses || []).find(item => {
        const phoneDigits = String(item?.phone || '').replace(/\D/g, '');
        const itemAddressKey = normalizeAddressKitKey(item?.address || '');
        return (!expectedPhoneDigits || phoneDigits.endsWith(expectedPhoneDigits.slice(-9)))
            && (!expectedAddressKey || itemAddressKey === expectedAddressKey);
    }) || null;
}

function assertShopeeStoredAddressIsLatest(storedAddress, latestAddress, expectedAddress = '') {
    if (!storedAddress) {
        throw new Error('Không đọc lại được địa chỉ vừa tạo từ Shopee để xác nhận dữ liệu mới');
    }

    const summary = summarizeShopeeStoredAddress(storedAddress);
    const version = cleanDisplayString(storedAddress.vn_data_version).toLowerCase();
    const state = cleanDisplayString(storedAddress.state);
    const city = cleanDisplayString(storedAddress.city);
    const district = cleanDisplayString(storedAddress.district);

    if (version !== 'new') {
        const error = new Error(`Shopee lưu địa chỉ dạng cũ vn_data_version="${version || 'trống'}"`);
        error.storedAddress = summary;
        throw error;
    }
    if (!addressKitNamesMatch(latestAddress.province, state)) {
        const error = new Error(`Shopee lưu sai Tỉnh/Thành phố: ${state || 'trống'} thay vì ${latestAddress.province}`);
        error.storedAddress = summary;
        throw error;
    }
    if (!addressKitNamesMatch(latestAddress.commune, city)) {
        const error = new Error(`Shopee lưu sai Phường/Xã: ${city || 'trống'} thay vì ${latestAddress.commune}`);
        error.storedAddress = summary;
        throw error;
    }
    if (district) {
        const error = new Error(`Shopee vẫn lưu cấp Quận/Huyện/Phường cũ ở district="${district}"`);
        error.storedAddress = summary;
        throw error;
    }
    if (normalizeAddressKitKey(state) === normalizeAddressKitKey(city)) {
        const error = new Error('Shopee lưu Tỉnh/Thành phố và Phường/Xã bị trùng nhau');
        error.storedAddress = summary;
        throw error;
    }
    if (/^(quan|huyen|thi xa|tp|thanh pho)\b/.test(normalizeAddressKitText(city))) {
        const error = new Error(`Shopee lưu city là cấp cũ: ${city}`);
        error.storedAddress = summary;
        throw error;
    }
    if (cleanDisplayString(expectedAddress) && cleanDisplayString(storedAddress.address) !== cleanDisplayString(expectedAddress)) {
        const error = new Error(`Shopee lưu sai dòng địa chỉ chi tiết: ${cleanDisplayString(storedAddress.address) || 'trống'} thay vì ${cleanDisplayString(expectedAddress)}`);
        error.storedAddress = summary;
        throw error;
    }

    return summary;
}

async function fetchShopeeUserAddressList({ session, agent, cookieHeaders = [], timeoutMs = 60000 }) {
    const listCookieHeaders = [...new Set([
        ...cookieHeaders,
        session.mallCsrfCookie,
        session.mallSpcFirstCookie,
        session.cookieStr,
        session.spcStCookie
    ].filter(Boolean))];
    let lastError = null;
    for (const cookieHeader of listCookieHeaders) {
        const response = await axios.get(SHOPEE_ADDRESS_LIST_API, {
            headers: {
                Host: 'mall.shopee.vn',
                Accept: 'application/json',
                Cookie: cookieHeader,
                'X-CSRFToken': session.csrfToken,
                'X-Csrftoken': session.csrfToken,
                'X-Shopee-Language': 'vi',
                'User-Agent': 'Android app Shopee appver=28320 app_type=1',
                'Accept-Language': 'vi-VN,vi,en-US,en'
            },
            httpAgent: agent,
            httpsAgent: agent,
            proxy: false,
            timeout: timeoutMs,
            validateStatus: () => true
        });
        try {
            assertShopeeApiOk(response, 'Đọc lại danh sách địa chỉ');
            return response.data?.data?.addresses || [];
        } catch (error) {
            lastError = error;
        }
    }
    throw lastError || new Error('Không đọc lại được danh sách địa chỉ Shopee');
}

async function deleteShopeeAddressById({ session, agent, addressId, cookieHeaders = [], timeoutMs = 60000 }) {
    const numericAddressId = Number(addressId);
    if (!Number.isFinite(numericAddressId) || numericAddressId <= 0) return false;
    const deleteCookieHeaders = [...new Set([
        ...cookieHeaders,
        session.mallCsrfCookie,
        session.mallSpcFirstCookie,
        session.cookieStr,
        session.spcStCookie
    ].filter(Boolean))];
    let lastError = null;
    for (const cookieHeader of deleteCookieHeaders) {
        const response = await axios.post(SHOPEE_ADDRESS_DELETE_API, { address_id: numericAddressId }, {
            headers: {
                Host: 'mall.shopee.vn',
                Accept: 'application/json',
                'Content-Type': 'application/json',
                Cookie: cookieHeader,
                'X-CSRFToken': session.csrfToken,
                'X-Csrftoken': session.csrfToken,
                'X-Shopee-Language': 'vi',
                'User-Agent': 'Android app Shopee appver=28320 app_type=1',
                'Accept-Language': 'vi-VN,vi,en-US,en'
            },
            httpAgent: agent,
            httpsAgent: agent,
            proxy: false,
            timeout: timeoutMs,
            validateStatus: () => true
        });
        try {
            assertShopeeApiOk(response, 'Xoá địa chỉ Shopee bị lưu sai');
            return true;
        } catch (error) {
            lastError = error;
        }
    }
    throw lastError || new Error('Không xoá được địa chỉ Shopee bị lưu sai');
}

async function verifyShopeeCreatedAddress({
    session,
    agent,
    cookieHeaders = [],
    addressId,
    latestAddress,
    expectedAddress,
    expectedPhone,
    timeoutMs = 60000
}) {
    let addresses = [];
    let storedAddress = null;
    for (let attempt = 0; attempt < 3; attempt += 1) {
        if (attempt) await sleepMs(800 * attempt);
        addresses = await fetchShopeeUserAddressList({ session, agent, cookieHeaders, timeoutMs });
        storedAddress = findShopeeStoredAddress(addresses, addressId, {
            phone: expectedPhone,
            address: expectedAddress
        });
        if (storedAddress) break;
    }
    return assertShopeeStoredAddressIsLatest(storedAddress, latestAddress, expectedAddress);
}

function summarizeShopeeActionSession(target) {
    return {
        source: target.source || '',
        account_id: target.accountId || '',
        username: target.username || '',
        proxy: maskServerProxy(target.formattedProxy || '')
    };
}

async function updateShopeeActionAccountState(candidate, action, result) {
    if (!candidate?.accountId) return;

    const isAddress = action === 'address';
    const update = isAddress
        ? {
            addressAdditionStatus: result?.success ? 'success' : 'failed',
            addressAdditionMessage: result?.success ? `addressId=${result.addressId || ''}` : (result?.message || ''),
            addressAdditionLastAt: new Date()
        }
        : {
            cartAdditionStatus: result?.success ? 'success' : 'failed',
            cartAdditionMessage: result?.success ? `item=${result.itemId || ''}, model=${result.modelId || ''}` : (result?.message || ''),
            cartAdditionLastAt: new Date()
        };

    try {
        const model = getShopeeSessionAccountModel(candidate.accountDbName);
        await model.updateOne({ _id: candidate.accountId }, { $set: update });
    } catch (error) {}
}

async function addShopeeAddressDirect({
    cookie,
    address,
    detailAddress,
    phone,
    name,
    note,
    formattedProxy,
    admin = {},
    dryRun = false,
    timeoutMs = 60000
}) {
    const session = buildShopeeActionSpcStSession(cookie);
    const agent = getProxyAgent(formattedProxy);
    const cleanAddress = cleanDisplayString(address);
    const cleanDetailAddress = cleanDisplayString(detailAddress);
    const cleanName = cleanDisplayString(name);
    const cleanPhone = normalizeVietnamPhone(phone);
    const requestedAdmin = pickShopeeAddressAdminInput(admin);
    const addressForAddressKit = [
        cleanDetailAddress || cleanAddress,
        requestedAdmin.district,
        requestedAdmin.city,
        requestedAdmin.state
    ].filter(Boolean).join(', ');
    if (!cleanAddress && !cleanDetailAddress) throw new Error('Thiếu địa chỉ');
    if (!cleanPhone) throw new Error('Thiếu SĐT nhận');

    const latestAddress = await normalizeVietnamAddressWithAddressKit(addressForAddressKit || cleanAddress, {
        province: requestedAdmin.state,
        commune: requestedAdmin.district || (cleanDisplayString(requestedAdmin.addressVersion).toLowerCase() === 'new' ? requestedAdmin.city : ''),
        provinceCode: requestedAdmin.provinceCode,
        communeCode: requestedAdmin.communeCode,
        addressVersion: requestedAdmin.addressVersion
    });
    const adminInfo = {
        admin_division_1: latestAddress.province,
        admin_division_2: latestAddress.commune,
        admin_division_3: ''
    };
    assertAddressKitLatestUnits(adminInfo.admin_division_1, adminInfo.admin_division_2);
    const addressForAutofill = latestAddress.fullAddress;

    let currentLat = SHOPEE_ADDRESS_DEFAULT_LAT;
    let currentLng = SHOPEE_ADDRESS_DEFAULT_LNG;
    const pageSessionId = randomUuid();
    const autofillBody = {
        input: addressForAutofill,
        user_lng: currentLng,
        user_lat: currentLat,
        request_type: 'pasting',
        use_case: 'shopee.account',
        page_session_id: pageSessionId,
        translate_detailed_address: false
    };
    const addressAuthCookies = [...new Set([
        session.mallCsrfCookie,
        session.mallSpcFirstCookie,
        session.cookieStr
    ].filter(Boolean))];
    let autofillResponse = null;
    let autofillError = null;
    let addressAuthCookie = session.mallCsrfCookie;

    for (const cookieHeader of addressAuthCookies) {
        autofillResponse = await axios.post(SHOPEE_ADDRESS_AUTOFILL_API, autofillBody, {
            headers: {
                Host: 'mall.shopee.vn',
                Cookie: cookieHeader,
                'Content-Type': 'application/json',
                'X-Csrftoken': session.csrfToken,
                'X-Api-Source': 'rn',
                'User-Agent': 'iOS app iPhone Shopee appver=36476 language=vi app_type=1 platform=native_ios os_ver=26.1.0 Cronet/102.0.5005.61',
                Referer: 'https://mall.shopee.vn/',
                'Accept-Encoding': 'gzip, deflate, br',
                'Accept-Language': 'vi-VN,vi,en-US,en'
            },
            httpAgent: agent,
            httpsAgent: agent,
            proxy: false,
            timeout: timeoutMs,
            validateStatus: () => true
        });
        try {
            assertShopeeApiOk(autofillResponse, 'Autofill địa chỉ');
            autofillError = null;
            addressAuthCookie = cookieHeader;
            break;
        } catch (error) {
            autofillError = error;
        }
    }

    if (autofillError) throw autofillError;
    assertShopeeApiOk(autofillResponse, 'Autofill địa chỉ');

    const parsed = autofillResponse.data?.data || {};
    const autofillAdminInfo = parsed.admin_info || {};
    if (!adminInfo.admin_division_1 || !adminInfo.admin_division_2) {
        throw new Error('Thiếu tỉnh/thành phố hoặc phường/xã để tạo địa chỉ');
    }

    const detailedAddress = latestAddress.addressLine;
    const parsedName = cleanName || cleanDisplayString(parsed.name || 'Nguyen Van A') || 'Nguyen Van A';
    const parsedPhone = cleanPhone;
    let geocodeWarning = '';
    const geocodeAttempts = [];
    const geocodeLocations = [];

    try {
        const geocodeCandidates = [
            [
                detailedAddress,
                adminInfo.admin_division_2,
                adminInfo.admin_division_1
            ].filter(Boolean).join(', '),
            [
                adminInfo.admin_division_2,
                adminInfo.admin_division_1
            ].filter(Boolean).join(', '),
            cleanAddress,
            detailedAddress
        ].filter(Boolean);
        let geocodeResponse = null;
        for (const geocodeAddress of [...new Set(geocodeCandidates)]) {
            geocodeResponse = await axios.post(SHOPEE_ADDRESS_GEOCODE_API, {
                use_case: 'shopee.account',
                components: 'country:VN',
                address_list: [
                    {
                        address: geocodeAddress,
                        address_level1: adminInfo.admin_division_1 || '',
                        address_level2: adminInfo.admin_division_2 || '',
                        address_level3: adminInfo.admin_division_3 || ''
                    }
                ],
                user_lat: String(currentLat),
                user_lng: String(currentLng)
            }, {
                headers: {
                    Host: 'mall.shopee.vn',
                    Cookie: addressAuthCookie,
                    'Content-Type': 'application/json',
                    'X-Api-Source': 'rn',
                    'X-Csrftoken': session.csrfToken,
                    'User-Agent': 'iOS app iPhone Shopee appver=36476 language=vi app_type=1 platform=native_ios os_ver=26.1.0 Cronet/102.0.5005.61'
                },
                httpAgent: agent,
                httpsAgent: agent,
                proxy: false,
                timeout: timeoutMs,
                validateStatus: () => true
            });
            if (geocodeResponse.status >= 200 && geocodeResponse.status < 300 && geocodeResponse.data?.error === 0) {
                const location = geocodeResponse.data?.result_list?.[0]?.geometry?.location || {};
                geocodeAttempts.push({
                    address: geocodeAddress,
                    latitude: location.lat,
                    longitude: location.lng,
                    ok: location.lat !== undefined && location.lng !== undefined,
                    error: ''
                });
                if (location.lat !== undefined && location.lng !== undefined) {
                    geocodeLocations.push({
                        latitude: location.lat,
                        longitude: location.lng,
                        address: geocodeAddress
                    });
                    currentLat = location.lat;
                    currentLng = location.lng;
                    geocodeWarning = '';
                }
            } else {
                geocodeWarning = compactShopeeApiPayload(geocodeResponse.data) || `HTTP ${geocodeResponse.status}`;
                geocodeAttempts.push({
                    address: geocodeAddress,
                    ok: false,
                    error: geocodeWarning
                });
            }
        }
    } catch (error) {
        geocodeWarning = error.message || 'Không geocode được địa chỉ';
    }

    const cleanNote = cleanDisplayString(note);
    const addressForCreate = cleanNote ? `${cleanNote} ${detailedAddress}`.trim() : detailedAddress;
    const createPhoneVariants = buildVietnamPhoneCreateVariants(parsedPhone);
    const createCookieVariants = [...new Set([
        addressAuthCookie,
        session.mallCsrfCookie,
        session.mallSpcFirstCookie,
        session.spcStCookie,
        session.cookieStr
    ].filter(Boolean))];
    const createStateVariants = [...new Set([
        adminInfo.admin_division_1 || ''
    ].map(value => cleanDisplayString(value)).filter(Boolean))];
    const createCityVariants = [...new Set([
        adminInfo.admin_division_2 || ''
    ].map(value => cleanDisplayString(value)).filter(Boolean))];
    const createDistrictVariants = [...new Set([
        ''
    ].map(value => cleanDisplayString(value)))];
    const makeCreateBody = (phoneVariant, includeGeoinfo = true, location = null, stateVariant = '', cityVariant = '', districtVariant = '') => {
        const createLat = location?.latitude ?? currentLat;
        const createLng = location?.longitude ?? currentLng;
        const addressPayload = {
            country: 'VN',
            name: parsedName,
            phone: phoneVariant,
            address: addressForCreate,
            state: cleanDisplayString(stateVariant || adminInfo.admin_division_1 || ''),
            city: cleanDisplayString(cityVariant || adminInfo.admin_division_2 || ''),
            district: cleanDisplayString(districtVariant || adminInfo.admin_division_3 || ''),
            town: '',
            vn_data_version: 'new',
            label_id: 0
        };
        if (includeGeoinfo) {
            addressPayload.geoinfo = {
                geoinfo_confirm: true,
                user_adjusted: false,
                user_verified: false,
                region: {
                    latitude: createLat,
                    longitude: createLng
                }
            };
        }
        return { address: addressPayload, address_flag: {} };
    };
    if (dryRun) {
        const previewState = createStateVariants[0] || adminInfo.admin_division_1 || '';
        const previewCity = createCityVariants[0] || '';
        const previewDistrict = createDistrictVariants[0] || adminInfo.admin_division_3 || '';
        return {
            success: true,
            dryRun: true,
            addressId: '',
            parsed: {
                name: parsedName,
                phone: parsedPhone,
                detailedAddress: addressForCreate,
                geocodeAddress: detailedAddress,
                state: adminInfo.admin_division_1 || '',
                city: adminInfo.admin_division_2 || '',
                district: adminInfo.admin_division_3 || '',
                stateSent: previewState,
                citySent: previewCity,
                districtSent: previewDistrict,
                provinceCode: latestAddress.provinceCode || '',
                communeCode: latestAddress.communeCode || '',
                addresskit_source: latestAddress.source || '',
                old_state: latestAddress.oldProvince || '',
                old_city: latestAddress.oldDistrict || '',
                old_district: latestAddress.oldCommune || '',
                latitude: currentLat,
                longitude: currentLng,
                autofill_state: autofillAdminInfo.admin_division_1 || '',
                autofill_city: autofillAdminInfo.admin_division_2 || '',
                autofill_district: autofillAdminInfo.admin_division_3 || ''
            },
            geocode_warning: geocodeWarning,
            raw: {
                dry_run: true,
                create_payload: makeCreateBody(parsedPhone, true, { latitude: currentLat, longitude: currentLng }, previewState, previewCity, previewDistrict),
                state_variants: createStateVariants,
                city_variants: createCityVariants,
                district_variants: createDistrictVariants,
                autofill: autofillResponse.data || {}
            }
        };
    }
    let createResponse = null;
    let createError = null;
    let createPhoneUsed = parsedPhone;
    let createCityUsed = createCityVariants[0] || '';
    let createStateUsed = createStateVariants[0] || adminInfo.admin_division_1 || '';
    let createDistrictUsed = createDistrictVariants[0] || adminInfo.admin_division_3 || '';
    let verifiedStoredAddress = null;
    const createAttempts = [];
    const createLocationVariants = geocodeLocations.length
        ? geocodeLocations
        : [{ latitude: currentLat, longitude: currentLng, address: 'default' }];

    for (const cookieHeader of createCookieVariants) {
        for (const phoneVariant of createPhoneVariants) {
            let phoneRejected = false;
            for (const location of createLocationVariants) {
                for (const stateVariant of createStateVariants) {
                    for (const cityVariant of createCityVariants) {
                        for (const districtVariant of createDistrictVariants) {
                            createResponse = await axios.post(SHOPEE_ADDRESS_CREATE_API, makeCreateBody(phoneVariant, true, location, stateVariant, cityVariant, districtVariant), {
                                headers: {
                                    Host: 'mall.shopee.vn',
                                    Cookie: cookieHeader,
                                    'Content-Type': 'application/json',
                                    Accept: 'application/json',
                                    'X-CSRFToken': session.csrfToken,
                                    'X-Csrftoken': session.csrfToken,
                                    'X-Shopee-Language': 'vi',
                                    'User-Agent': 'Android app Shopee appver=28320 app_type=1',
                                    'Accept-Encoding': 'gzip, deflate, br',
                                    'Accept-Language': 'vi-VN,vi,en-US,en'
                                },
                                httpAgent: agent,
                                httpsAgent: agent,
                                proxy: false,
                                timeout: timeoutMs,
                                validateStatus: () => true
                            });

                            try {
                                assertShopeeApiOk(createResponse, 'Tạo địa chỉ');
                                const createdAddressId = createResponse.data?.data?.addressid
                                    || createResponse.data?.data?.address_id
                                    || createResponse.data?.data?.id
                                    || '';
                                try {
                                    verifiedStoredAddress = await verifyShopeeCreatedAddress({
                                        session,
                                        agent,
                                        cookieHeaders: [cookieHeader, addressAuthCookie],
                                        addressId: createdAddressId,
                                        latestAddress,
                                        expectedAddress: addressForCreate,
                                        expectedPhone: phoneVariant,
                                        timeoutMs
                                    });
                                } catch (verificationError) {
                                    let cleanupWarning = '';
                                    if (createdAddressId) {
                                        try {
                                            await deleteShopeeAddressById({
                                                session,
                                                agent,
                                                addressId: createdAddressId,
                                                cookieHeaders: [cookieHeader, addressAuthCookie],
                                                timeoutMs
                                            });
                                        } catch (cleanupError) {
                                            cleanupWarning = cleanupError.message || 'Không xoá được địa chỉ Shopee bị lưu sai';
                                        }
                                    }
                                    verificationError.stopAddressCreateRetries = true;
                                    verificationError.cleanupWarning = cleanupWarning;
                                    createAttempts.push({
                                        phone: phoneVariant,
                                        state: stateVariant,
                                        city: cityVariant,
                                        district: districtVariant,
                                        latitude: location.latitude,
                                        longitude: location.longitude,
                                        geocode_address: location.address || '',
                                        created_address_id: createdAddressId,
                                        stored_address: verificationError.storedAddress || null,
                                        cleanup_warning: cleanupWarning,
                                        error: verificationError.message || 'Shopee lưu sai địa chỉ hành chính mới'
                                    });
                                    throw verificationError;
                                }
                                createError = null;
                                createPhoneUsed = phoneVariant;
                                createStateUsed = stateVariant;
                                createCityUsed = cityVariant;
                                createDistrictUsed = districtVariant;
                                currentLat = location.latitude;
                                currentLng = location.longitude;
                                break;
                            } catch (error) {
                                createError = error;
                                const errorText = compactShopeeApiPayload(createResponse?.data).toLowerCase();
                                if (!error.stopAddressCreateRetries) {
                                    createAttempts.push({
                                        phone: phoneVariant,
                                        state: stateVariant,
                                        city: cityVariant,
                                        district: districtVariant,
                                        latitude: location.latitude,
                                        longitude: location.longitude,
                                        geocode_address: location.address || '',
                                        error: compactShopeeApiPayload(createResponse?.data) || error.message || ''
                                    });
                                }
                                if (error.stopAddressCreateRetries) {
                                    phoneRejected = true;
                                    break;
                                }
                                if (/geolocation|geo|city is required|state is invalid|city is invalid|district is invalid/.test(errorText)) continue;
                                if (isShopeeInvalidPhoneResponse(createResponse)) {
                                    phoneRejected = true;
                                    break;
                                }
                            }
                        }
                        if (!createError || phoneRejected) break;
                    }
                    if (!createError || phoneRejected) break;
                }
                if (!createError || phoneRejected) break;
            }
            if (!createError) break;
        }
        if (!createError) break;
    }

    if (createError) {
        createError.geocodeWarning = geocodeWarning;
        createError.geocodeLocation = { latitude: currentLat, longitude: currentLng };
        createError.adminInfo = adminInfo;
        createError.addressKit = latestAddress;
        createError.autofillParsed = parsed;
        createError.createAttempts = createAttempts;
        createError.geocodeAttempts = geocodeAttempts;
        throw createError;
    }
    assertShopeeApiOk(createResponse, 'Tạo địa chỉ');

    const addressId = createResponse.data?.data?.addressid
        || createResponse.data?.data?.address_id
        || createResponse.data?.data?.id
        || '';

    return {
        success: true,
        addressId,
        parsed: {
            name: parsedName,
            phone: createPhoneUsed,
            detailedAddress: addressForCreate,
            geocodeAddress: detailedAddress,
            state: adminInfo.admin_division_1 || '',
            city: adminInfo.admin_division_2 || '',
            district: adminInfo.admin_division_3 || '',
            stateSent: createStateUsed,
            citySent: createCityUsed,
            districtSent: createDistrictUsed,
            provinceCode: latestAddress.provinceCode || '',
            communeCode: latestAddress.communeCode || '',
            addresskit_source: latestAddress.source || '',
            old_state: latestAddress.oldProvince || '',
            old_city: latestAddress.oldDistrict || '',
            old_district: latestAddress.oldCommune || '',
            latitude: currentLat,
            longitude: currentLng,
            autofill_state: autofillAdminInfo.admin_division_1 || '',
            autofill_city: autofillAdminInfo.admin_division_2 || '',
            autofill_district: autofillAdminInfo.admin_division_3 || ''
        },
        geocode_warning: geocodeWarning,
        raw: {
            create: createResponse.data,
            stored_address: verifiedStoredAddress
        }
    };
}

async function fetchShopeeSharingLink(productLink, cookie, agent) {
    const session = buildShopeeActionCookie(cookie, { includeDefaultSpcF: false });
    const response = await axios.get(SHOPEE_SHARING_API, {
        params: { url: ensureUrlProtocol(productLink) },
        headers: {
            Host: 'mall.shopee.vn',
            Cookie: session.cookieStr,
            'User-Agent': 'iOS app iPhone Shopee appver=36931 language=vi app_type=1 platform=native_ios os_ver=26.3.0 Cronet/102.0.5005.61',
            'Accept-Language': 'vi-VN,vi,en-US,en'
        },
        httpAgent: agent,
        httpsAgent: agent,
        proxy: false,
        timeout: 15000,
        validateStatus: () => true
    });
    assertShopeeApiOk(response, 'Resolve sharing link');
    return cleanDisplayString(response.data?.data?.short_url || response.data?.data?.url || '');
}

async function resolveShopeeProductIdsForCart(input, target) {
    const shopId = String(input.shopId || input.shop_id || input.shopid || '').trim();
    const itemId = String(input.itemId || input.item_id || input.itemid || '').trim();
    if (shopId && itemId) {
        return {
            ids: { shopId, itemId },
            resolved: { inputUrl: '', finalUrl: `https://shopee.vn/product/${shopId}/${itemId}`, status: 0 }
        };
    }

    const rawUrl = String(input.productLink || input.product_link || input.productUrl || input.url || input.link || '').trim();
    if (!rawUrl) throw new Error('Thiếu link sản phẩm Shopee hoặc shopId/itemId');

    const agent = getProxyAgent(target.formattedProxy);
    const resolved = await resolveShopeeProductLink(rawUrl, agent);
    let ids = extractShopeeProductIds(`${resolved.finalUrl || ''} ${resolved.inputUrl || ''} ${rawUrl}`);
    if (ids) return { ids, resolved };

    const shortUrl = await fetchShopeeSharingLink(rawUrl, target.cookie, agent);
    if (shortUrl) {
        const sharingResolved = await resolveShopeeProductLink(shortUrl, agent);
        ids = extractShopeeProductIds(`${sharingResolved.finalUrl || ''} ${sharingResolved.inputUrl || ''} ${shortUrl}`);
        if (ids) {
            return {
                ids,
                resolved: {
                    inputUrl: rawUrl,
                    finalUrl: sharingResolved.finalUrl || shortUrl,
                    status: sharingResolved.status || 0,
                    sharingUrl: shortUrl
                }
            };
        }
    }

    throw new Error('Không tách được shopid/itemid từ link sản phẩm');
}

function getShopeeModelStock(model) {
    const value = model?.stock ?? model?.normal_stock ?? model?.current_promotion_reserved_stock ?? model?.stock_breakdown_by_location?.[0]?.available_stock;
    const parsed = getNumericValue(value);
    return parsed === null ? null : parsed;
}

function buildShopeeCartVariants(product) {
    const models = Array.isArray(product?.models) ? product.models : [];
    const variants = models.map((model, index) => {
        const stock = getShopeeModelStock(model);
        const options = Array.isArray(model.options) ? model.options.filter(Boolean) : [];
        return {
            stt: index + 1,
            model_id: String(model.model_id || model.modelid || model.id || ''),
            name: cleanDisplayString(model.name || options.join(' / ') || `Phân loại ${index + 1}`),
            options,
            price: normalizeMoneyValue(model.price || model.price_before_discount || model.price_min),
            stock,
            has_stock: stock === null ? true : stock > 0
        };
    });

    if (variants.length) return variants;

    const stock = getNumericValue(product?.stock ?? product?.normal_stock);
    return [{
        stt: 1,
        model_id: '0',
        name: 'Mặc định',
        options: [],
        price: normalizeMoneyValue(product?.price_min || product?.price_max),
        stock,
        has_stock: stock === null ? true : stock > 0
    }];
}

function selectShopeeCartVariant(product, input = {}) {
    const variants = buildShopeeCartVariants(product);
    const requestedModelId = String(input.modelId || input.model_id || input.modelid || '').trim();
    if (requestedModelId) {
        return variants.find(variant => String(variant.model_id) === requestedModelId)
            || { stt: 0, model_id: requestedModelId, name: cleanDisplayString(input.variant || input.modelName || 'Chọn bằng modelId'), options: [], stock: null, has_stock: true };
    }

    const requestedIndex = Number(input.variantIndex || input.variant_index || input.stt || input.index || 0);
    if (Number.isInteger(requestedIndex) && requestedIndex >= 1 && requestedIndex <= variants.length) {
        return variants[requestedIndex - 1];
    }

    const requestedText = normalizeMatchText(input.variant || input.modelName || input.model_name || input.option || input.options || '');
    if (requestedText) {
        const matched = variants.find(variant => {
            const haystack = normalizeMatchText([variant.name, ...(variant.options || [])].join(' '));
            return haystack === requestedText || haystack.includes(requestedText) || requestedText.includes(haystack);
        });
        if (matched) return matched;
    }

    return variants.find(variant => variant.has_stock) || variants[0];
}

async function inspectShopeeProductForCart(req, input, target, ids, resolved) {
    const rawProductUrl = String(input.productLink || input.product_link || input.productUrl || input.url || input.link || '').trim();
    const productUrl = resolved?.finalUrl || rawProductUrl || `https://shopee.vn/product/${ids.shopId}/${ids.itemId}`;
    const inspectInput = {
        ...input,
        url: productUrl,
        link: productUrl,
        productUrl,
        cookie: target.cookie,
        spcSt: target.cookie,
        proxy: target.formattedProxy || input.proxy || '',
        proxyType: input.proxyType || input.proxy_type || input.type || 'http'
    };

    const result = await inspectShopeeProductData(req, inspectInput);
    if (!result.ok) {
        return {
            success: false,
            error: result.body?.error || 'Không lấy được dữ liệu phân loại từ API check sản phẩm',
            attempts: result.body?.attempts || []
        };
    }

    return {
        success: true,
        product: result.product,
        detail: {
            source: result.detail?.source || 'webcheck_variants_api',
            attempts: result.attempts || []
        }
    };
}

async function addShopeeCartItem({ cookie, shopId, itemId, modelId, quantity, formattedProxy, timeoutMs = 60000 }) {
    const session = buildShopeeActionSpcStSession(cookie);
    const agent = getProxyAgent(formattedProxy);
    const body = {
        quantity,
        checkout: true,
        update_checkout_only: false,
        donot_add_quantity: false,
        source: '{"refer_urls":[]}',
        client_source: 1,
        shopid: Number(shopId),
        itemid: Number(itemId),
        modelid: Number(modelId),
        cart_client_id: 1
    };
    const productReferer = `https://shopee.vn/product/${shopId}/${itemId}`;
    const headerVariants = [
        {
            name: 'android_minimal',
            headers: {
                Host: 'shopee.vn',
                Accept: 'application/json',
                Cookie: session.spcStCookie,
                'Content-Type': 'application/json',
                'User-Agent': 'Android app Shopee appver=28320 app_type=1'
            }
        },
        {
            name: 'android_csrf',
            headers: {
                Host: 'shopee.vn',
                Accept: 'application/json',
                Cookie: session.mallCsrfCookie,
                'Content-Type': 'application/json',
                'X-CSRFToken': session.csrfToken,
                'X-Shopee-Language': 'vi',
                'User-Agent': 'Android app Shopee appver=28320 app_type=1'
            }
        },
        {
            name: 'pc_ajax',
            headers: {
                Host: 'shopee.vn',
                Accept: 'application/json',
                Cookie: session.mallCsrfCookie,
                'Content-Type': 'application/json',
                'X-CSRFToken': session.csrfToken,
                'X-Requested-With': 'XMLHttpRequest',
                Origin: 'https://shopee.vn',
                Referer: productReferer,
                'User-Agent': 'Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/147.0.0.0 Safari/537.36'
            }
        },
        {
            name: 'session_cookie',
            headers: {
                Host: 'shopee.vn',
                Accept: 'application/json',
                Cookie: session.cookieStr,
                'Content-Type': 'application/json',
                'X-CSRFToken': session.csrfToken,
                'X-Shopee-Language': 'vi',
                'User-Agent': 'Android app Shopee appver=28320 app_type=1'
            }
        }
    ];

    const failures = [];
    for (const variant of headerVariants) {
        const response = await axios.post(SHOPEE_CART_ADD_API, body, {
            headers: variant.headers,
            httpAgent: agent,
            httpsAgent: agent,
            proxy: false,
            timeout: timeoutMs,
            validateStatus: () => true
        });
        try {
            assertShopeeApiOk(response, 'Add giỏ hàng');
            return { success: true, raw: response.data, header_variant: variant.name };
        } catch (error) {
            failures.push(`${variant.name}: ${error.message || 'Shopee API error'}`);
        }
    }

    throw new Error(failures[failures.length - 1] || 'Add giỏ hàng thất bại');
}

async function handleShopeeAddressAddApi(req, res) {
    let target = null;
    try {
        const input = req.body || {};
        target = await resolveShopeeActionSession(req, input);
        if (!target.ok) {
            return res.status(400).json({
                success: false,
                error: target.error,
                login_attempts: target.login_attempts || []
            });
        }

        const address = String(input.address || input.fullAddress || input.full_address || input.diaChi || input.dia_chi || '').trim();
        const phone = String(input.phone || input.receiverPhone || input.receiver_phone || target.phone || '').trim();
        const adminInput = pickShopeeAddressAdminInput(input);
        const result = await addShopeeAddressDirect({
            cookie: target.cookie,
            formattedProxy: target.formattedProxy,
            address,
            detailAddress: input.detailAddress || input.detail_address || input.street || input.duong || '',
            phone,
            name: input.name || input.receiverName || input.receiver_name,
            admin: adminInput,
            note: input.note || input.addressNote || input.address_note,
            dryRun: parseBoolean(input.dryRun ?? input.dry_run, false),
            timeoutMs: clampNumber(input.timeoutMs || input.timeout_ms, 5000, 120000, 60000)
        });

        if (!result.dryRun) {
            await updateShopeeActionAccountState(target.candidate, 'address', result);
        }
        res.set('Cache-Control', 'no-store');
        return res.json({
            success: true,
            dry_run: Boolean(result.dryRun),
            session: summarizeShopeeActionSession(target),
            address_id: result.addressId,
            parsed: result.parsed,
            geocode_warning: result.geocode_warning || '',
            login_attempts: target.login_attempts || [],
            ...(parseBoolean(input.debug, false) ? { raw: result.raw } : {})
        });
    } catch (error) {
        await updateShopeeActionAccountState(target?.candidate, 'address', { success: false, message: error.message || '' });
        return res.status(500).json({
            success: false,
            error: error.message || 'Lỗi thêm địa chỉ Shopee',
            geocode_warning: error.geocodeWarning || '',
            cleanup_warning: error.cleanupWarning || '',
            ...(parseBoolean(req.body?.debug, false) ? {
                geocode_location: error.geocodeLocation || null,
                admin_info: error.adminInfo || null,
                addresskit: error.addressKit || null,
                autofill_parsed: error.autofillParsed || null,
                stored_address: error.storedAddress || null,
                geocode_attempts: error.geocodeAttempts || [],
                create_attempts: error.createAttempts || []
            } : {})
        });
    }
}

async function handleShopeeCartAddApi(req, res) {
    let target = null;
    try {
        const input = req.body || {};
        target = await resolveShopeeActionSession(req, input);
        if (!target.ok) {
            return res.status(400).json({
                success: false,
                error: target.error,
                login_attempts: target.login_attempts || []
            });
        }

        const quantity = clampNumber(input.quantity ?? input.qty ?? input.amount, 1, 99, 1);
        const { ids, resolved } = await resolveShopeeProductIdsForCart(input, target);
        const providedModelId = String(input.modelId || input.model_id || input.modelid || '').trim();
        const needsDetail = !providedModelId
            || input.variant
            || input.variantIndex
            || input.variant_index
            || parseBoolean(input.inspectProduct ?? input.inspect_product, true);
        let product = null;
        let detail = null;
        let detailError = '';

        if (needsDetail) {
            const inspected = await inspectShopeeProductForCart(req, input, target, ids, resolved);
            if (inspected.success) {
                product = inspected.product;
                detail = inspected.detail;
            } else {
                detailError = inspected.error || 'Không lấy được dữ liệu phân loại từ API check sản phẩm';
                detail = await fetchShopeeProductDetail({
                    shopId: ids.shopId,
                    itemId: ids.itemId,
                    cookie: target.cookie,
                    agent: getProxyAgent(target.formattedProxy),
                    proxyUrl: target.formattedProxy,
                    referer: resolved.finalUrl || `https://shopee.vn/product/${ids.shopId}/${ids.itemId}`
                });

                if (detail.success) {
                    product = normalizeShopeeProductDetail(detail.data, ids);
                } else {
                    detailError = detail.error || detail.failures?.[0] || detailError;
                    if (!providedModelId) throw new Error(detailError);
                }
            }
        }

        const selected = product
            ? selectShopeeCartVariant(product, input)
            : { model_id: providedModelId, name: cleanDisplayString(input.variant || 'Chọn bằng modelId'), options: [], stock: null, has_stock: true };
        if (!selected || (!selected.model_id && selected.model_id !== '0')) {
            throw new Error('Không xác định được modelid để add giỏ hàng');
        }
        if (selected.has_stock === false && !parseBoolean(input.allowOutOfStock ?? input.allow_out_of_stock, false)) {
            throw new Error(`Phân loại "${selected.name}" đã hết hàng`);
        }

        const cartResult = await addShopeeCartItem({
            cookie: target.cookie,
            shopId: ids.shopId,
            itemId: ids.itemId,
            modelId: selected.model_id,
            quantity,
            formattedProxy: target.formattedProxy,
            timeoutMs: clampNumber(input.timeoutMs || input.timeout_ms, 5000, 120000, 60000)
        });

        await updateShopeeActionAccountState(target.candidate, 'cart', {
            success: true,
            itemId: ids.itemId,
            modelId: selected.model_id
        });
        res.set('Cache-Control', 'no-store');
        return res.json({
            success: true,
            session: summarizeShopeeActionSession(target),
            input_url: ensureUrlProtocol(input.productLink || input.product_link || input.productUrl || input.url || input.link || resolved.inputUrl || resolved.finalUrl || ''),
            final_url: resolved.finalUrl || '',
            product_url: `https://shopee.vn/product/${ids.shopId}/${ids.itemId}`,
            shop_id: ids.shopId,
            item_id: ids.itemId,
            quantity,
            selected_variant: selected,
            product: product ? {
                name: product.name || '',
                price_min: product.price_min || 0,
                price_max: product.price_max || 0,
                variants: buildShopeeCartVariants(product)
            } : null,
            source: detail?.source || '',
            detail_warning: detailError,
            login_attempts: target.login_attempts || [],
            ...(parseBoolean(input.debug, false) ? { raw: cartResult.raw } : {})
        });
    } catch (error) {
        await updateShopeeActionAccountState(target?.candidate, 'cart', { success: false, message: error.message || '' });
        return res.status(500).json({ success: false, error: error.message || 'Lỗi add giỏ hàng Shopee' });
    }
}

async function updateMailAdditionAccountState(candidate, email, result, scope) {
    if (!candidate?.accountId) return;

    try {
        const model = getShopeeSessionAccountModel(candidate.accountDbName);
        const query = { _id: candidate.accountId };
        if (scope?.source === 'telegram_session' && scope.telegramId) {
            query.telegramId = scope.telegramId;
        }

        await model.updateOne(query, {
            $set: {
                emailAdditionStatus: result.status ? 'success' : 'failed',
                emailAdditionMessage: result.message || '',
                emailAdditionLastAt: new Date(),
                emailAdditionLastEmail: email
            }
        });
    } catch (error) {}
}

async function handleShopeeMailAdditionApi(req, res) {
    try {
        const input = req.body || {};
        const rawEntries = normalizeShopeeMailAdditionEntries(input);
        if (!rawEntries.length) {
            return res.status(400).json({
                success: false,
                error: 'Thiếu dữ liệu. Mỗi dòng dùng dạng TK|MK|SDT|SPC_F=...|email@example.com hoặc SPC_ST=...|email@example.com'
            });
        }
        const mailMaxEntries = Number(input.maxEntries || input.max_entries || process.env.SHOPEE_MAIL_ADDITION_MAX_ENTRIES || 0);
        if (Number.isFinite(mailMaxEntries) && mailMaxEntries > 0 && rawEntries.length > mailMaxEntries) {
            return res.status(400).json({ success: false, error: `Tối đa ${mailMaxEntries} dòng mỗi lần thêm mail` });
        }

        const seenEntries = new Set();
        const parsedEntries = [];
        for (const entry of rawEntries) {
            const parsed = parseShopeeMailAdditionEntry(entry);
            const dedupeKey = getMailAdditionDedupeKey(parsed);
            if (seenEntries.has(dedupeKey)) continue;
            seenEntries.add(dedupeKey);
            parsedEntries.push(parsed);
        }
        const needsDatabase = parsedEntries.some(entry => entry.accountId);
        let scope = { ok: true, source: 'database_api', telegramId: '', databaseWide: true };

        if (needsDatabase) {
            if (MONGO_URI) {
                await connectToDatabase();
                startDeduplicationWorker();
                const requestedScope = await getTelegramScopeFromRequest(req);
                if (requestedScope.ok) scope = requestedScope;
            }
        }

        const requestProxy = String(input.proxy || '').trim();
        const requestProxyType = String(input.proxyType || input.proxy_type || input.type || 'http').trim();
        const mailActionTimeoutMs = clampNumber(
            input.timeoutMs || input.timeout_ms || input.mailTimeoutMs || input.mail_timeout_ms,
            10000,
            150000,
            45000
        );
        const existingMailCheckTimeoutMs = clampNumber(
            input.emailCheckTimeoutMs || input.email_check_timeout_ms,
            5000,
            30000,
            15000
        );
        const results = [];

        for (let index = 0; index < parsedEntries.length; index += 1) {
            const parsed = parsedEntries[index];
            const baseResult = {
                index: index + 1,
                email: parsed.email || '',
                accountId: parsed.accountId || '',
                username: '',
                cookie: parsed.cookie ? maskMailAdditionCookie(parsed.cookie) : '',
                proxy: '',
                status: false,
                success: false,
                message: ''
            };

            if (!isValidEmailAddress(parsed.email)) {
                results.push({ ...baseResult, message: 'Email không hợp lệ' });
                continue;
            }

            const target = await resolveShopeeMailAdditionTarget(parsed, scope, requestProxy, requestProxyType);
            if (!target.ok) {
                results.push({ ...baseResult, message: target.error || 'Không xác định được session Shopee', login_attempts: target.login_attempts || [] });
                continue;
            }

            let existingEmail = extractExistingEmailFromAccountInfo(target.accountInfo);
            if (!existingEmail) {
                try {
                    const accountInfo = await promiseWithTimeout(
                        getShopeeAccountInfo(target.cookie, getProxyAgent(target.formattedProxy)),
                        existingMailCheckTimeoutMs,
                        'Kiểm tra mail hiện có'
                    );
                    existingEmail = extractExistingEmailFromAccountInfo(accountInfo);
                } catch (error) {}
            }

            if (existingEmail) {
                const skipResult = {
                    status: true,
                    success: true,
                    skipped: true,
                    existing_email: existingEmail,
                    existing_email_masked: maskEmailAddress(existingEmail),
                    message: `Tài khoản đã có mail ${maskEmailAddress(existingEmail)}, đã bỏ qua`
                };
                await updateMailAdditionAccountState(target.candidate, parsed.email, skipResult, scope);
                results.push({
                    ...baseResult,
                    accountId: target.accountId || baseResult.accountId,
                    username: target.username || '',
                    cookie: maskMailAdditionCookie(target.cookie),
                    spc_st: normalizeSpcStCookieForSeller(target.cookie),
                    proxy: maskServerProxy(target.formattedProxy || ''),
                    status: true,
                    success: true,
                    skipped: true,
                    existing_email: existingEmail,
                    existing_email_masked: maskEmailAddress(existingEmail),
                    message: skipResult.message,
                    shopeeStatus: null,
                    login_attempts: target.login_attempts || []
                });
                continue;
            }

            let additionResult = null;
            try {
                additionResult = await promiseWithTimeout(
                    addShopeeMailingAddress(target.cookie, parsed.email, target.formattedProxy),
                    mailActionTimeoutMs,
                    'Add mail Shopee'
                );
            } catch (error) {
                additionResult = {
                    status: false,
                    success: false,
                    timeout: error.code === 'ACTION_TIMEOUT',
                    message: error.message || 'Add mail Shopee bị lỗi'
                };
            }
            if (!additionResult.status && isShopeeMailAlreadyPresentResult(additionResult)) {
                additionResult = {
                    ...additionResult,
                    status: true,
                    success: true,
                    skipped: true,
                    already_has_email: true,
                    message: 'Shopee báo tài khoản đã có hoặc không thể chỉnh mail, đã bỏ qua'
                };
            }
            await updateMailAdditionAccountState(target.candidate, parsed.email, additionResult, scope);

            results.push({
                ...baseResult,
                accountId: target.accountId || baseResult.accountId,
                username: target.username || '',
                cookie: maskMailAdditionCookie(target.cookie),
                spc_st: normalizeSpcStCookieForSeller(target.cookie),
                proxy: maskServerProxy(target.formattedProxy || ''),
                status: additionResult.status,
                success: additionResult.status,
                skipped: Boolean(additionResult.skipped),
                already_has_email: Boolean(additionResult.already_has_email),
                message: additionResult.message,
                timeout: Boolean(additionResult.timeout),
                shopeeStatus: additionResult.shopeeStatus || null,
                login_attempts: target.login_attempts || []
            });
        }

        const ok = results.filter(item => item.status).length;
        res.set('Cache-Control', 'no-store');
        return res.json({
            success: true,
            total: results.length,
            ok,
            failed: results.length - ok,
            results
        });
    } catch (error) {
        return res.status(500).json({ success: false, error: error.message || 'Lỗi thêm mail Shopee' });
    }
}

async function handleShopeeAccountCheckApi(req, res) {
    try {
        const input = req.method === 'GET' ? req.query : (req.body || {});
        const lookup = normalizeShopeeAccountLookupInput(input);
        if (!lookup.raw) {
            return res.status(400).json({ success: false, error: 'Thiếu target/input/phone/username/email để check' });
        }
        const checkAllSessions = parseBoolean(input.allSessions ?? input.all, false);
        const noCache = parseBoolean(input.noCache ?? input.no_cache, false);
        const fastStatus = parseBoolean(input.fastStatus ?? input.fast_status ?? input.statusOnly ?? input.status_only, SHOPEE_ACCOUNT_FAST_STATUS);
        const apiTimeoutMs = clampNumber(
            input.timeoutMs ?? input.timeout_ms ?? input.deadlineMs ?? input.deadline_ms,
            1000,
            60000,
            fastStatus ? SHOPEE_ACCOUNT_FAST_API_TIMEOUT : SHOPEE_ACCOUNT_FULL_API_TIMEOUT
        );
        const apiDeadline = Date.now() + apiTimeoutMs;
        if (!checkAllSessions && !noCache) {
            const cached = getCachedShopeeAccountCheck(lookup, { requireFull: !fastStatus });
            if (cached) {
                res.set('Cache-Control', 'no-store');
                return res.json(cached);
            }
            const persisted = await getPersistedShopeeAccountCheck(lookup, { requireFull: !fastStatus });
            if (persisted) {
                res.set('Cache-Control', 'no-store');
                return res.json(persisted);
            }
        }

        const scope = req.telegramScope || { source: 'database_api', telegramId: '', databaseWide: true };
        const useProxy = parseBoolean(input.useProxy ?? input.use_proxy ?? input.withProxy ?? input.with_proxy, true);
        const fallbackProxy = useProxy && input.proxy ? formatProxy(input.proxy, input.type || input.proxyType || 'http') : null;
        const useAllDatabase = scope.source === 'database_api' || (
            scope.source === 'bot_api' && (
                scope.databaseWide
                || parseBoolean(input.useAllDatabase ?? input.allDatabase ?? input.databaseWide, false)
            )
        );
        const sessionTelegramId = useAllDatabase ? '' : scope.telegramId;
        const candidates = await buildSavedShopeeSessionCandidates(sessionTelegramId, input, fallbackProxy);
        const maxSessions = clampNumber(input.maxSessions ?? input.max_sessions ?? input.limit, 1, 100, SHOPEE_ACCOUNT_CHECK_MAX_SESSIONS);
        const sessionCandidates = candidates.slice(0, maxSessions);
        const browserFallbackEnabled = parseBoolean(
            input.browserFallback ?? input.browser_fallback ?? input.useBrowser ?? input.use_browser,
            SHOPEE_ACCOUNT_BROWSER_FALLBACK
        );
        const browserExecutableReady = browserFallbackEnabled && playwright
            ? await hasUsableChromiumExecutable()
            : false;
        const useCookielessBrowser = browserFallbackEnabled && browserExecutableReady && parseBoolean(
            input.cookielessBrowser ?? input.cookieless_browser,
            SHOPEE_ACCOUNT_COOKIELESS_BROWSER
        );
        const preferCookielessBrowser = useCookielessBrowser && parseBoolean(
            input.preferCookielessBrowser ?? input.prefer_cookieless_browser,
            true
        );
        if (!candidates.length && !useCookielessBrowser) {
            return res.status(403).json({
                success: false,
                error: 'Không có session Shopee nào trong data để check',
                input: lookup.raw,
                input_type: lookup.type,
                attempts: []
            });
        }

        const attempts = [];
        const results = [];
        let lastError = '';
        const browserOriginUrls = normalizeShopeeBrowserOriginUrls(
            input.browserOriginUrls ?? input.browser_origin_urls ?? input.originUrls ?? input.origin_urls
        );
        const browserUnavailableError = !browserExecutableReady && browserFallbackEnabled
            ? (chromiumExecutablePathCache.error || serverlessChromiumError || 'browser_missing_executable')
            : '';

        const checkCandidate = async candidate => {
            try {
                return {
                    candidate,
                    detail: await checkShopeeAccountWithCandidate(candidate, lookup, { allowBrowserFallback: false, fastStatus })
                };
            } catch (error) {
                return {
                    candidate,
                    detail: {
                        success: false,
                        error: error.code === 'ECONNABORTED'
                            ? 'Shopee phản hồi quá chậm'
                            : (error.message || 'Session lỗi khi check')
                    }
                };
            }
        };

        const checkBrowserCandidate = async candidate => {
            try {
                const isCookielessCandidate = !String(candidate.cookie || '').includes('SPC_ST=');
                const session = ensureShopeeAccountCookieDefaults(String(candidate.cookie || ''), extractCsrfToken(candidate.cookie || ''));
                let detail = null;
                const retryLimit = fastStatus
                    ? 1
                    : SHOPEE_ACCOUNT_BROWSER_RETRIES;
                for (let attempt = 1; attempt <= retryLimit; attempt += 1) {
                    detail = await fetchShopeeAccountWithPlaywright(candidate, lookup, session, {
                        fastStatus,
                        cookieless: isCookielessCandidate,
                        originUrls: browserOriginUrls
                    });
                    if (detail?.success || !isShopeeBrowserRetryable(detail)) break;
                    // Không gọi resetShopeeAccountBrowser khi concurrent — chỉ prune page lỗi
                    pruneShopeeAccountPagePool();
                    await delay(250 * attempt);
                }
                return {
                    candidate,
                    detail
                };
            } catch (error) {
                return {
                    candidate,
                    detail: {
                        success: false,
                        error: error.message || 'playwright_api_failed'
                    }
                };
            }
        };

        if (!checkAllSessions) {
            const skipDirectHttp = browserFallbackEnabled
                && playwright
                && browserExecutableReady
                && parseBoolean(input.skipDirectHttp ?? input.skip_direct_http, SHOPEE_ACCOUNT_SKIP_DIRECT_WHEN_BROWSER);
            const pending = skipDirectHttp ? [] : sessionCandidates.map(candidate => checkCandidate(candidate));
            if (browserFallbackEnabled && browserExecutableReady) {
                const requestedBrowserLimit = Number(input.browserSessions ?? input.browser_sessions ?? SHOPEE_ACCOUNT_BROWSER_SESSIONS) || SHOPEE_ACCOUNT_BROWSER_SESSIONS;
                const browserLimit = fastStatus
                    ? 1
                    : Math.max(1, Math.min(10, requestedBrowserLimit));
                const cookielessCandidate = {
                    source: 'cookieless_browser',
                    accountId: '',
                    username: 'cookieless_browser',
                    cookie: '',
                    formattedProxy: fallbackProxy || ''
                };
                let browserCandidates = [...sessionCandidates]
                    .sort((left, right) => shopeeCookieSecurityScore(right.cookie || '') - shopeeCookieSecurityScore(left.cookie || ''))
                    .slice(0, browserLimit);
                if (preferCookielessBrowser) {
                    browserCandidates = [cookielessCandidate, ...browserCandidates].slice(0, browserLimit);
                } else if (useCookielessBrowser && browserCandidates.length < browserLimit) {
                    browserCandidates.push(cookielessCandidate);
                }
                pending.push(...browserCandidates.map(candidate => checkBrowserCandidate(candidate)));
            } else if (browserUnavailableError) {
                lastError = `browser_unavailable:${browserUnavailableError}`;
            }

            while (pending.length) {
                const completed = await racePendingWithDeadline(pending, apiDeadline);
                if (completed.timedOut) {
                    lastError = lastError || `account_check_timeout_${apiTimeoutMs}ms`;
                    attempts.push({ source: 'api_timeout', success: false, error: lastError });
                    detachPending(pending);
                    // Chỉ prune page pool khi timeout, không reset browser (có thể có requests khác đang chạy)
                    if (browserFallbackEnabled && browserExecutableReady) {
                        pruneShopeeAccountPagePool();
                    }
                    break;
                }
                pending.splice(completed.index, 1);

                const { candidate, detail } = completed.value;
                attempts.push(summarizeShopeeSessionCandidate(candidate, detail));
                if (detail.success) {
                    const responsePayload = {
                        success: true,
                        input: lookup.raw,
                        input_type: lookup.type,
                        result: detail.result,
                        session: detail.result.session,
                        attempts,
                        ...(parseBoolean(input.debug, false) ? { raw: detail.raw } : {})
                    };
                    rememberShopeeAccountCheck(lookup, responsePayload);
                    res.set('Cache-Control', 'no-store');
                    return res.json(responsePayload);
                }
                lastError = detail.error || lastError;
            }

            return res.json({
                success: false,
                error: lastError || 'Tất cả session đều không check được',
                input: lookup.raw,
                input_type: lookup.type,
                attempts
            });
        };

        let allSessionsTimedOut = false;
        for (let start = 0; start < sessionCandidates.length; start += SHOPEE_ACCOUNT_CHECK_BATCH_SIZE) {
            const batch = sessionCandidates.slice(start, start + SHOPEE_ACCOUNT_CHECK_BATCH_SIZE);
            const pendingBatch = batch.map(candidate => checkCandidate(candidate));

            while (pendingBatch.length) {
                const completed = await racePendingWithDeadline(pendingBatch, apiDeadline);
                if (completed.timedOut) {
                    allSessionsTimedOut = true;
                    lastError = lastError || `account_check_timeout_${apiTimeoutMs}ms`;
                    attempts.push({ source: 'api_timeout', success: false, error: lastError });
                    detachPending(pendingBatch);
                    break;
                }
                pendingBatch.splice(completed.index, 1);

                const { candidate, detail } = completed.value;
                attempts.push(summarizeShopeeSessionCandidate(candidate, detail));

                if (detail.success) {
                    results.push(detail.result);
                    if (!checkAllSessions) {
                        const responsePayload = {
                            success: true,
                            input: lookup.raw,
                            input_type: lookup.type,
                            result: detail.result,
                            session: detail.result.session,
                            attempts,
                            ...(parseBoolean(input.debug, false) ? { raw: detail.raw } : {})
                        };
                        rememberShopeeAccountCheck(lookup, responsePayload);
                        res.set('Cache-Control', 'no-store');
                        return res.json(responsePayload);
                    }
                } else {
                    lastError = detail.error || lastError;
                }
            }
            if (allSessionsTimedOut) break;
        }

        res.set('Cache-Control', 'no-store');
        if (results.length) {
            const responsePayload = {
                success: true,
                input: lookup.raw,
                input_type: lookup.type,
                result: results[0],
                results,
                attempts
            };
            rememberShopeeAccountCheck(lookup, responsePayload);
            return res.json(responsePayload);
        }

        return res.json({
            success: false,
            error: lastError || 'Tất cả session đều không check được',
            input: lookup.raw,
            input_type: lookup.type,
            attempts
        });
    } catch (error) {
        return res.status(500).json({ success: false, error: error.message || 'Lỗi check liên kết Shopee' });
    }
}

async function handleShopeeEmailChangeStart(req, res) {
    try {
        const input = req.body || {};
        const scope = req.telegramScope || { source: 'database_api', telegramId: '', databaseWide: true };
        const scopeTelegramId = String(scope.telegramId || input.telegramId || input.telegram_id || '').trim();
        const stateTelegramId = scopeTelegramId || 'bot_api';
        const newEmail = String(input.newEmail || input.new_email || input.email || '').trim();
        if (!newEmail || !newEmail.includes('@')) {
            return res.status(400).json({ success: false, error: 'Thiếu newEmail hợp lệ' });
        }

        const resolved = await resolveEmailChangeAccount(scopeTelegramId, input);
        if (!resolved.ok) {
            return res.status(resolved.status || 400).json({
                success: false,
                error: resolved.error,
                login_attempts: resolved.login_attempts || [],
                accounts: resolved.accounts || []
            });
        }

        const candidate = resolved.candidate;
        if (candidate?.proxySource === 'system' && candidate.formattedProxy) {
            await persistCandidateProxy(candidate, candidate.formattedProxy, 'system');
        }
        const spcSt = cleanSpcSt(candidate.cookie);
        if (!spcSt) {
            return res.status(400).json({ success: false, error: 'Session thiếu SPC_ST' });
        }

        const agent = getProxyAgent(candidate.formattedProxy);
        const fingerprint = generateShopeeFingerprint();
        const initChange = await shopeeChangeEmailInit(spcSt, fingerprint, agent);
        if (!initChange.ok) {
            return res.status(400).json({ success: false, error: initChange.error, error_code: initChange.error_code || '', step: 'change_email_init' });
        }

        const initOtp = await shopeeInitEmailOtp(spcSt, newEmail, fingerprint, agent);
        if (!initOtp.ok) {
            return res.status(400).json({ success: false, error: initOtp.error, error_code: initOtp.error_code || '', step: 'init_email_otp' });
        }

        const useEmailLink = parseBoolean(
            input.emailLink ?? input.email_link ?? input.sendLink ?? input.send_link ?? input.linkMode ?? input.link_mode,
            true
        ) || String(input.verifyMode || input.verify_mode || '').toLowerCase() === 'link';
        const otpRequestedAt = Date.now();
        const sendOtp = await shopeeSendEmailOtp(spcSt, newEmail, fingerprint, agent, { emailLink: useEmailLink });
        if (!sendOtp.ok) {
            return res.status(400).json({ success: false, error: sendOtp.error, error_code: sendOtp.error_code || '', step: useEmailLink ? 'send_email_link' : 'send_email_otp' });
        }

        const changeId = await saveEmailChangeState(stateTelegramId, {
            accountId: candidate.accountId || '',
            accountDbName: candidate.accountDbName || '',
            accountTelegramId: resolved.account?.telegramId || '',
            username: candidate.username || '',
            newEmail,
            spcSt,
            proxy: candidate.formattedProxy || '',
            fingerprint,
            changeToken: initChange.token,
            seed: sendOtp.seed,
            otpRequestedAt
        });

        const autoOtpEnabled = parseBoolean(input.autoOtp ?? input.auto_otp ?? input.auto, false);
        const mailCreds = resolveMailCredentialsForChange(input, resolved.account, newEmail);
        let autoOtp = null;

        if (autoOtpEnabled && mailCreds) {
            if (useEmailLink) {
                const pollResult = await pollShopeeLinkFromMicrosoft(mailCreds, {
                    tries: input.otpTries || input.otp_tries,
                    delayMs: input.otpDelayMs || input.otp_delay_ms,
                    receivedAfterMs: otpRequestedAt
                });

                if (pollResult.ok && pollResult.signature) {
                    const committed = await commitEmailChangeState({
                        telegramId: stateTelegramId,
                        changeId,
                        otp: pollResult.signature
                    });

                    if (committed.ok) {
                        return res.json({
                            ...committed.body,
                            auto_otp: {
                                success: true,
                                source: pollResult.source,
                                email: pollResult.email,
                                attempt: pollResult.attempt
                            }
                        });
                    }

                    return res.status(committed.status || 400).json({
                        success: false,
                        pending: true,
                        needs_otp: true,
                        change_id: changeId,
                        error: committed.error,
                        error_code: committed.error_code || '',
                        step: committed.step || 'auto_commit',
                        auto_otp: {
                            success: true,
                            source: pollResult.source,
                            email: pollResult.email,
                            attempt: pollResult.attempt
                        }
                    });
                } else {
                    autoOtp = pollResult;
                }
            } else {
                autoOtp = await pollShopeeOtpFromMicrosoft(mailCreds, {
                    tries: input.otpTries || input.otp_tries,
                    delayMs: input.otpDelayMs || input.otp_delay_ms,
                    receivedAfterMs: otpRequestedAt
                });

                if (autoOtp.ok && autoOtp.otp) {
                    const committed = await commitEmailChangeState({
                        telegramId: stateTelegramId,
                        changeId,
                        otp: autoOtp.otp
                    });

                    if (committed.ok) {
                        return res.json({
                            ...committed.body,
                            auto_otp: {
                                success: true,
                                source: autoOtp.source,
                                email: autoOtp.email,
                                attempt: autoOtp.attempt
                            }
                        });
                    }

                    const allowOtpRetry = parseBoolean(input.allowOtpRetry ?? input.allow_otp_retry ?? input.retryOtp ?? input.retry_otp, true);
                    let retry = null;
                    if (allowOtpRetry) {
                        retry = await autoCommitWithFreshOtpRetry({
                            stateTelegramId,
                            changeId,
                            spcSt,
                            newEmail,
                            fingerprint,
                            agent,
                            mailCreds,
                            input,
                            excludeOtps: [autoOtp.otp],
                            original: {
                                step: committed.step || 'auto_commit',
                                error: committed.error,
                                error_code: committed.error_code || ''
                            }
                        });

                        if (retry.ok) {
                            return res.json(retry.body);
                        }
                    }

                    const allowLinkFallback = parseBoolean(input.allowLinkFallback ?? input.allow_link_fallback ?? input.fallbackLink ?? input.fallback_link, true);
                    if (allowLinkFallback) {
                        const fallback = await autoCommitWithEmailLinkFallback({
                            stateTelegramId,
                            changeId,
                            spcSt,
                            newEmail,
                            fingerprint,
                            agent,
                            mailCreds,
                            input,
                            original: {
                                step: retry?.step || committed.step || 'auto_commit',
                                error: retry?.error || committed.error,
                                error_code: retry?.error_code || committed.error_code || ''
                            }
                        });

                        if (fallback.ok) {
                            return res.json(fallback.body);
                        }

                        return res.status(fallback.status || 400).json({
                            success: false,
                            pending: true,
                            needs_otp: true,
                            change_id: changeId,
                            error: committed.error,
                            error_code: committed.error_code || '',
                            step: committed.step || 'auto_commit',
                            fallback: {
                                attempted: true,
                                retry_otp: retry ? {
                                    step: retry.step || '',
                                    error: retry.error || '',
                                    error_code: retry.error_code || ''
                                } : null,
                                step: fallback.step || '',
                                error: fallback.error || '',
                                error_code: fallback.error_code || '',
                                auto_otp: fallback.auto_otp || null
                            },
                            auto_otp: {
                                success: true,
                                source: autoOtp.source,
                                email: autoOtp.email,
                                attempt: autoOtp.attempt
                            }
                        });
                    }

                    return res.status(committed.status || 400).json({
                        success: false,
                        pending: true,
                        needs_otp: true,
                        change_id: changeId,
                        error: committed.error,
                        error_code: committed.error_code || '',
                        step: committed.step || 'auto_commit',
                        auto_otp: {
                            success: true,
                            source: autoOtp.source,
                            email: autoOtp.email,
                            attempt: autoOtp.attempt
                        }
                    });
                }

                const allowOtpRetry = parseBoolean(input.allowOtpRetry ?? input.allow_otp_retry ?? input.retryOtp ?? input.retry_otp, true);
                let retry = null;
                if (allowOtpRetry) {
                    retry = await autoCommitWithFreshOtpRetry({
                        stateTelegramId,
                        changeId,
                        spcSt,
                        newEmail,
                        fingerprint,
                        agent,
                        mailCreds,
                        input,
                        original: {
                            step: 'read_email_otp',
                            error: autoOtp.error || 'Không đọc được OTP email',
                            error_code: ''
                        }
                    });

                    if (retry.ok) {
                        return res.json(retry.body);
                    }
                }

                const allowLinkFallback = parseBoolean(input.allowLinkFallback ?? input.allow_link_fallback ?? input.fallbackLink ?? input.fallback_link, true);
                if (allowLinkFallback) {
                    const fallback = await autoCommitWithEmailLinkFallback({
                        stateTelegramId,
                        changeId,
                        spcSt,
                        newEmail,
                        fingerprint,
                        agent,
                        mailCreds,
                        input,
                        original: {
                            step: retry?.step || 'read_email_otp',
                            error: retry?.error || autoOtp.error || 'Không đọc được OTP email',
                            error_code: retry?.error_code || ''
                        }
                    });

                    if (fallback.ok) {
                        return res.json(fallback.body);
                    }

                    autoOtp = {
                        ...autoOtp,
                        fallback: {
                            attempted: true,
                            retry_otp: retry ? {
                                step: retry.step || '',
                                error: retry.error || '',
                                error_code: retry.error_code || ''
                            } : null,
                            step: fallback.step || '',
                            error: fallback.error || '',
                            error_code: fallback.error_code || ''
                        }
                    };
                }
            }
        }

        return res.json({
            success: true,
            pending: true,
            pending_link: useEmailLink,
            needs_otp: !useEmailLink,
            email_delivery: useEmailLink ? 'link' : 'otp',
            subscribe_newsletter: true,
            change_id: changeId,
            account_id: candidate.accountId || '',
            username: candidate.username || '',
            new_email: maskEmailAddress(newEmail),
            spc_st: spcSt ? `SPC_ST=${spcSt}` : '',
            session: {
                source: candidate.source,
                account_id: candidate.accountId || '',
                username: candidate.username || '',
                proxy: maskServerProxy(candidate.formattedProxy || '')
            },
            auto_otp: autoOtp
                ? { success: false, source: autoOtp.source || 'microsoft_graph', email: autoOtp.email || maskEmailAddress(mailCreds?.email), error: autoOtp.error, fallback: autoOtp.fallback || null }
                : { success: false, error: useEmailLink ? 'Đã gửi link xác nhận, đang chờ xác nhận' : (mailCreds ? 'Auto OTP chưa chạy' : 'Không có mail OAuth để tự đọc OTP') }
        });
    } catch (error) {
        return res.status(500).json({ success: false, error: error.message || 'Lỗi start đổi email Shopee' });
    }
}

async function handleShopeeEmailChangeCommit(req, res) {
    try {
        const input = req.body || {};
        const scope = req.telegramScope || { source: 'database_api', telegramId: '', databaseWide: true };
        const telegramId = String(scope.telegramId || input.telegramId || input.telegram_id || '').trim() || 'bot_api';
        const changeId = String(input.changeId || input.change_id || '').trim();
        if (!changeId) return res.status(400).json({ success: false, error: 'Thiếu changeId/change_id' });

        const committed = await commitEmailChangeState({
            telegramId,
            changeId,
            otp: input.otp,
            emailOtpToken: input.emailOtpToken || input.email_otp_token
        });

        if (!committed.ok) {
            return res.status(committed.status || 400).json({
                success: false,
                error: committed.error,
                error_code: committed.error_code || '',
                step: committed.step || 'commit'
            });
        }

        return res.json(committed.body);
    } catch (error) {
        return res.status(500).json({ success: false, error: error.message || 'Lỗi commit đổi email Shopee' });
    }
}

async function handleMailReaderApi(req, res) {
    try {
        const input = req.body || {};
        const creds = {
            email: String(input.email || input.mailEmail || '').trim(),
            refreshToken: String(input.refresh_token || input.refreshToken || '').trim(),
            clientId: String(input.client_id || input.clientId || '').trim()
        };

        if (!creds.email || !creds.refreshToken || !creds.clientId) {
            return res.status(400).json({
                status: false,
                success: false,
                error: 'Thiếu email/refresh_token/client_id'
            });
        }

        const result = await fetchMicrosoftMailApiMessages(creds, {
            top: input.list_mail === 'all' ? 20 : (input.top || 10)
        });
        if (!result.ok) {
            return res.status(400).json({
                status: false,
                success: false,
                error: result.error || 'Không đọc được mail'
            });
        }

        return res.json({
            status: true,
            success: true,
            email: maskEmailAddress(creds.email),
            messages: result.messages
        });
    } catch (error) {
        return res.status(500).json({
            status: false,
            success: false,
            error: error.message || 'Lỗi đọc mail'
        });
    }
}

// ================= BỘ BÓC TÁCH JSON & DỊCH NGÔN NGỮ =================
function bfsValuesByKey(data, targetKey) {
    const out = [];
    const queue = [data];
    while (queue.length > 0) {
        const cur = queue.shift();
        if (Array.isArray(cur)) {
            queue.push(...cur.filter(x => typeof x === 'object' && x !== null));
        } else if (cur && typeof cur === 'object') {
            if (cur[targetKey] !== undefined) out.push(cur[targetKey]);
            Object.values(cur).forEach(v => {
                if (typeof v === 'object' && v !== null) queue.push(v);
            });
        }
    }
    return out;
}

function bfsObjectsByKey(data, targetKey) {
    const out = [];
    const queue = [data];
    while (queue.length > 0) {
        const cur = queue.shift();
        if (Array.isArray(cur)) {
            queue.push(...cur.filter(x => typeof x === 'object' && x !== null));
        } else if (cur && typeof cur === 'object') {
            if (cur[targetKey] !== undefined) out.push(cur);
            Object.values(cur).forEach(v => {
                if (typeof v === 'object' && v !== null) queue.push(v);
            });
        }
    }
    return out;
}

function findFirstKey(data, keysArr) {
    const queue = [data];
    while (queue.length > 0) {
        const cur = queue.shift();
        if (Array.isArray(cur)) {
            queue.push(...cur.filter(x => typeof x === 'object' && x !== null));
        } else if (cur && typeof cur === 'object') {
            for (let k of keysArr) {
                if (cur[k] !== undefined && cur[k] !== null && cur[k] !== '') return cur[k];
            }
            Object.values(cur).forEach(v => {
                if (typeof v === 'object' && v !== null) queue.push(v);
            });
        }
    }
    return null;
}

function findFirstValue(data, keysArr) {
    for (const key of keysArr) {
        const value = findFirstKey(data, [key]);
        if (value !== null && value !== undefined && value !== '') return value;
    }
    return null;
}

function findFirstObject(data, keysArr) {
    const value = findFirstValue(data, keysArr);
    return value && typeof value === 'object' && !Array.isArray(value) ? value : null;
}

function getSafeString(val) {
    if (val === null || val === undefined) return null;
    if (typeof val === 'string') {
        if (val === '[object Object]') return null;
        return val;
    }
    if (typeof val === 'number') return String(val);
    if (typeof val === 'object') {
        const possibleKeys = ['text', 'description', 'status', 'label', 'value', 'name', 'item_name', 'status_text'];
        for (let k of possibleKeys) {
            if (typeof val[k] === 'string' && val[k] !== '[object Object]') return val[k];
        }
    }
    return null;
}

function cleanDisplayString(value) {
    const safe = getSafeString(value);
    if (!safe) return '';
    return safe.replace(/\s+/g, ' ').trim();
}

function getAllObjects(data) {
    const out = [];
    const queue = [data];
    const seen = new Set();

    while (queue.length > 0) {
        const cur = queue.shift();
        if (!cur || typeof cur !== 'object') continue;
        if (seen.has(cur)) continue;
        seen.add(cur);

        if (!Array.isArray(cur)) out.push(cur);
        Object.values(cur).forEach(value => {
            if (value && typeof value === 'object') queue.push(value);
        });
    }

    return out;
}

function getObjectValueByKeys(obj, keys) {
    if (!obj || typeof obj !== 'object' || Array.isArray(obj)) return null;
    const lowerMap = new Map(Object.keys(obj).map(key => [key.toLowerCase(), key]));

    for (const key of keys) {
        const actualKey = lowerMap.get(String(key).toLowerCase());
        if (actualKey && obj[actualKey] !== undefined && obj[actualKey] !== null && obj[actualKey] !== '') {
            return obj[actualKey];
        }
    }

    return null;
}

function stringifyAddressValue(value) {
    if (value === null || value === undefined || value === '') return '';
    if (typeof value === 'string' || typeof value === 'number') return cleanDisplayString(value);
    if (Array.isArray(value)) {
        return value.map(stringifyAddressValue).filter(Boolean).join(', ');
    }
    if (typeof value === 'object') {
        const preferredKeys = [
            'full_address',
            'shipping_address',
            'recipient_address',
            'receiver_address',
            'delivery_address',
            'buyer_address',
            'address',
            'address_text',
            'shipping_address_text',
            'recipient_address_text',
            'receiver_address_text',
            'delivery_address_text',
            'detail_address',
            'street',
            'ward',
            'town',
            'district',
            'city',
            'state',
            'region',
            'province',
            'country'
        ];
        const parts = [];
        for (const key of preferredKeys) {
            const found = getObjectValueByKeys(value, [key]);
            const text = typeof found === 'object' ? '' : cleanDisplayString(found);
            if (text) parts.push(text);
        }
        if (parts.length) return [...new Set(parts)].join(', ');

        return Object.entries(value)
            .filter(([key]) => !/(id|time|code|lat|lng|amount|price|fee|name|phone|mobile|telephone|tel|contact)/i.test(key))
            .map(([, nested]) => typeof nested === 'object' ? '' : cleanDisplayString(nested))
            .filter(Boolean)
            .slice(0, 8)
            .join(', ');
    }
    return '';
}

function normalizePhoneCandidate(value) {
    const raw = cleanDisplayString(value);
    if (!raw) return '';
    const digits = raw.replace(/\D/g, '');
    if (digits.length < 7 || digits.length > 15) return '';
    return raw;
}

function getNumericValue(val) {
    if (val === null || val === undefined || val === '') return null;
    if (typeof val === 'number' && Number.isFinite(val)) return val;
    if (typeof val === 'string') {
        const raw = val.trim();
        const hasCurrency = /[đ₫]|vnd/i.test(raw);
        const separatorCount = (raw.match(/[.,]/g) || []).length;
        const hasThousandSeparator = /\d[.,]\d{3}(\D|$)/.test(raw);
        if (hasCurrency || separatorCount > 1 || hasThousandSeparator) {
            const sign = raw.startsWith('-') ? -1 : 1;
            const digits = raw.replace(/[^\d]/g, '');
            return digits ? sign * Number(digits) : null;
        }

        const clean = raw.replace(/[^\d.-]/g, '');
        if (!clean) return null;
        const parsed = Number(clean);
        return Number.isFinite(parsed) ? parsed : null;
    }
    if (typeof val === 'object') {
        const possibleKeys = ['value', 'amount', 'total', 'price', 'final_total', 'total_amount', 'display_value'];
        for (const key of possibleKeys) {
            const parsed = getNumericValue(val[key]);
            if (parsed !== null) return parsed;
        }
    }
    return null;
}

function normalizeMoneyValue(val) {
    const parsed = getNumericValue(val);
    if (parsed === null) return 0;
    if (Math.abs(parsed) >= 1000000) return Math.round(parsed / 100000);
    return Math.round(parsed);
}

function getStatusGroup(str) {
    if (!str) return 'processing';
    const s = String(str).toLowerCase();

    if (s.includes('cancelled') || s.includes('canceled') || s.includes('cancel') || s.includes('đã hủy') || s.includes('đã huỷ') || s.includes('hủy đơn') || s.includes('huỷ đơn')) {
        return 'cancelled';
    }
    if (s.includes('completed') || s.includes('complete') || s.includes('delivered') || s.includes('to_rate') || s.includes('rate_order') || s.includes('đã giao') || s.includes('giao thành công') || s.includes('hoàn thành')) {
        return 'delivered';
    }
    if (s.includes('refund') || s.includes('return') || s.includes('trả hàng') || s.includes('hoàn tiền')) {
        return 'return_refund';
    }
    if (s.includes('shipping') || s.includes('to_receive') || s.includes('shipped') || s.includes('delivery') || s.includes('delivering') || s.includes('vận chuyển') || s.includes('đang giao')) {
        return 'shipping';
    }
    if (s.includes('preparing_order') || s.includes('to_ship') || s.includes('ready_to_ship') || s.includes('processed') || s.includes('packing') || s.includes('lấy hàng') || s.includes('chuẩn bị')) {
        return 'preparing';
    }
    if (s.includes('unpaid') || s.includes('pending_payment') || s.includes('chưa thanh toán') || s.includes('chờ thanh toán')) {
        return 'unpaid';
    }
    return 'processing';
}

function translateShopeeCode(str) {
    if (!str) return 'Đang xử lý';
    const s = String(str).toLowerCase();
    const group = getStatusGroup(s);

    if (group === 'delivered') return 'Đã giao thành công';
    if (group === 'cancelled') return 'Đã hủy';
    if (group === 'shipping') return 'Đang giao hàng';
    if (group === 'preparing') return 'Chờ lấy hàng / Đang chuẩn bị';
    if (group === 'unpaid') return 'Chưa thanh toán';
    if (group === 'return_refund') return 'Trả hàng / Hoàn tiền';

    return str;
}

function normalizeOrderId(id) {
    if (id === null || id === undefined) return null;
    const str = String(id).trim();
    if (!str || str.length <= 5) return null;
    return str;
}

function pickFirstSafeString(values) {
    for (const value of values) {
        const safe = getSafeString(value);
        if (safe) return safe;
    }
    return null;
}

function extractStatusText(...sources) {
    const candidates = [];
    for (const source of sources.filter(Boolean)) {
        candidates.push(
            source.status?.status_label?.text,
            source.status?.status_label,
            source.status?.header_text,
            source.status?.header,
            source.status?.text,
            source.status?.description,
            source.status?.status_text,
            source.info_card?.status_label?.text,
            source.info_card?.status_label,
            source.info_card?.status_text,
            source.info_card?.header_text,
            source.tracking_info?.description,
            source.tracking_info?.status_text,
            source.shipping_info?.status_text,
            source.logistics_info?.status_text,
            source.order_status_text,
            source.order_status,
            source.status_text,
            source.list_view_text,
            source.header_text,
            source.description,
            findFirstValue(source, ['order_status_text', 'status_text', 'status_label', 'shipping_status', 'logistics_status', 'fulfillment_status', 'order_status', 'header_text', 'list_view_text'])
        );
    }

    return translateShopeeCode(pickFirstSafeString(candidates) || 'Đang xử lý');
}

function normalizeTrackingEventTime(value) {
    if (value === null || value === undefined || value === '') return '';

    let date = null;
    if (typeof value === 'number' && Number.isFinite(value)) {
        date = new Date(value < 1000000000000 ? value * 1000 : value);
    } else if (/^\d+$/.test(String(value).trim())) {
        const numeric = Number(value);
        date = new Date(numeric < 1000000000000 ? numeric * 1000 : numeric);
    } else {
        date = new Date(value);
    }

    return Number.isNaN(date.getTime()) ? '' : date.toISOString();
}

function extractShippingCarrier(...sources) {
    for (const source of sources.filter(Boolean)) {
        const carrier = cleanDisplayString(
            source.shipping_carrier ||
            source.carrier_name ||
            source.logistics_channel_name ||
            source.shipping_channel_name ||
            source.shipping_info?.shipping_carrier ||
            source.shipping_info?.carrier_name ||
            source.shipping_info?.logistics_channel_name ||
            source.shipping_info?.shipping_channel_name ||
            source.shipping_info?.channel_name ||
            source.logistics_info?.shipping_carrier ||
            source.logistics_info?.carrier_name ||
            source.logistics_info?.logistics_channel_name ||
            source.logistics_info?.shipping_channel_name ||
            source.logistics_info?.channel_name ||
            source.shipping_channel?.name ||
            source.logistics_channel?.name ||
            source.shipping_provider?.name ||
            source.logistics_provider?.name ||
            findFirstValue(source, [
                'shipping_carrier',
                'carrier_name',
                'logistics_channel_name',
                'shipping_channel_name',
                'shipping_provider',
                'logistics_provider'
            ])
        );
        if (carrier) return carrier;
    }
    return '';
}

function detectTrackingCarrier(trackingNo, carrierHint = '') {
    const code = cleanDisplayString(trackingNo).replace(/\s+/g, '').toUpperCase();
    const hint = normalizeMatchText(carrierHint);

    if (/(\bspx\b|shopee express|shopee xpress)/i.test(hint)) return 'SPX';
    if (/(\bghn\b|giao hang nhanh)/i.test(hint)) return 'GHN';
    if (/^(SPX|SPE)[A-Z0-9]+$/.test(code) || /^VN[A-Z0-9]{8,}$/.test(code)) return 'SPX';
    if (/^GHN[A-Z0-9]+$/.test(code) || /^GY[A-Z0-9]{6,25}$/.test(code) || /^G[A-Z0-9]{7}$/.test(code)) return 'GHN';
    return '';
}

function makeCarrierTrackingEvent(event, carrier) {
    if (!event || typeof event !== 'object') return null;

    const status = cleanDisplayString(
        event.status_name ||
        event.tracking_name ||
        event.status ||
        event.status_code ||
        event.tracking_code
    );
    const description = cleanDisplayString(
        event.description ||
        event.content ||
        event.buyer_description ||
        event.status_description ||
        event.message ||
        event.title ||
        event.text ||
        status
    );
    if (!description) return null;

    const eventTime = normalizeTrackingEventTime(
        event.actual_time ||
        event.action_at ||
        event.ctime ||
        event.create_time ||
        event.created_at ||
        event.event_time ||
        event.update_time ||
        event.updated_at ||
        event.timestamp ||
        event.time ||
        event.date
    );
    const location = cleanDisplayString(
        event.location?.address ||
        event.location?.location_name ||
        event.current_location?.location_name ||
        event.current_location?.full_address ||
        event.warehouse_name ||
        event.location_name ||
        event.address
    );

    return {
        description,
        event_time: eventTime,
        status,
        location,
        carrier
    };
}

function sortAndDedupeCarrierTrackingEvents(events) {
    const seen = new Set();
    return events
        .filter(Boolean)
        .filter(event => {
            const key = `${event.description.toLowerCase()}|${event.event_time}|${event.location.toLowerCase()}`;
            if (seen.has(key)) return false;
            seen.add(key);
            return true;
        })
        .sort((a, b) => {
            const aTime = a.event_time ? new Date(a.event_time).getTime() : 0;
            const bTime = b.event_time ? new Date(b.event_time).getTime() : 0;
            return bTime - aTime;
        });
}

function isMatchingSpxTrackingResponse(data, trackingNo) {
    const expected = cleanDisplayString(trackingNo).replace(/\s+/g, '').toUpperCase();
    const spxCode = cleanDisplayString(data?.data?.order_info?.spx_tn).replace(/\s+/g, '').toUpperCase();
    const slsCodes = [
        data?.data?.order_info?.sls_tn,
        data?.data?.sls_tracking_info?.sls_tn
    ]
        .map(value => cleanDisplayString(value).replace(/\s+/g, '').toUpperCase())
        .filter(Boolean);
    const customerCode = cleanDisplayString(data?.data?.parcel_info?.customer_tracking_no).replace(/\s+/g, '').toUpperCase();
    const records = data?.data?.sls_tracking_info?.records;

    if (spxCode) {
        if (/^(SPX|SPE)/.test(expected)) return spxCode === expected;
        return slsCodes.includes(expected);
    }
    if (slsCodes.includes(expected) || customerCode === expected) return true;
    return /^(SPX|SPE)[A-Z0-9]+$/.test(expected) && Array.isArray(records) && records.length > 0;
}

function makeCarrierTrackingRequestConfig(headers, formattedProxy = '') {
    const agent = getProxyAgent(formattedProxy);
    return {
        headers: {
            ...headers,
            'User-Agent': headers?.['User-Agent'] || 'Mozilla/5.0 (Windows NT 10.0; Win64; x64)'
        },
        timeout: CARRIER_TRACKING_REQUEST_TIMEOUT,
        ...(agent ? {
            httpAgent: agent,
            httpsAgent: agent,
            proxy: false
        } : {})
    };
}

function isCarrierTrackingProxyError(error) {
    const status = Number(error?.response?.status || 0);
    return !status
        || status === 403
        || status === 407
        || status === 429
        || status >= 500
        || error?.code === 'ECONNABORTED';
}

async function runCarrierTrackingRequest(request) {
    let lastError = null;
    for (let attempt = 0; attempt < 2; attempt += 1) {
        const formattedProxy = await acquireCarrierTrackingProxy();
        try {
            return await request(formattedProxy);
        } catch (error) {
            lastError = error;
            if (!formattedProxy || !isCarrierTrackingProxyError(error)) throw error;
            await invalidateCarrierTrackingProxy(formattedProxy, error);
        }
    }
    throw lastError || new Error('Không lấy được trạng thái vận chuyển');
}

async function fetchSpxTracking(trackingNo) {
    const response = await runCarrierTrackingRequest(formattedProxy => axios.get(SPX_TRACKING_API_URL, {
        ...makeCarrierTrackingRequestConfig({
            Accept: 'application/json',
            Origin: 'https://spx.vn',
            Referer: 'https://spx.vn/vi'
        }, formattedProxy),
        params: {
            spx_tn: trackingNo,
            language_code: 'vi'
        }
    }));
    const data = response.data;
    if (Number(data?.retcode) !== 0 || !isMatchingSpxTrackingResponse(data, trackingNo)) {
        throw new Error(data?.message || 'SPX không trả đúng mã vận đơn');
    }

    const records = Array.isArray(data?.data?.sls_tracking_info?.records)
        ? data.data.sls_tracking_info.records
        : [];
    const history = sortAndDedupeCarrierTrackingEvents(records.map(event => makeCarrierTrackingEvent(event, 'SPX')));
    const fallbackStatus = cleanDisplayString(
        data?.data?.order_info?.tracking_code_subgroup_name ||
        data?.data?.order_info?.tracking_code_group_name
    );
    return { carrier: 'SPX', history, fallbackStatus };
}

async function fetchGhnTracking(trackingNo) {
    const response = await runCarrierTrackingRequest(formattedProxy => axios.post(
        'https://fe-online-gateway.ghn.vn/order-tracking/public-api/client/tracking-logs',
        { order_code: trackingNo },
        makeCarrierTrackingRequestConfig({
            Accept: 'application/json',
            'Content-Type': 'application/json',
            Origin: 'https://donhang.ghn.vn',
            Referer: 'https://donhang.ghn.vn/'
        }, formattedProxy)
    ));
    const data = response.data;
    if (Number(data?.code) !== 200 || !data?.data) {
        throw new Error(data?.code_message_value || data?.message || 'GHN không trả trạng thái đơn hàng');
    }

    const logs = Array.isArray(data.data.tracking_logs) ? data.data.tracking_logs : [];
    const history = sortAndDedupeCarrierTrackingEvents(logs.map(event => makeCarrierTrackingEvent(event, 'GHN')));
    const fallbackStatus = cleanDisplayString(
        data.data.order_info?.status_name ||
        data.data.order_info?.status ||
        data.data.status_name ||
        data.data.status
    );
    return { carrier: 'GHN', history, fallbackStatus };
}

async function enrichOrdersWithCarrierTracking(orders) {
    const output = [];
    const input = orders || [];

    for (let index = 0; index < input.length; index += CARRIER_TRACKING_BATCH_SIZE) {
        const batch = input.slice(index, index + CARRIER_TRACKING_BATCH_SIZE);
        const results = await Promise.all(batch.map(async order => {
            const trackingNo = cleanDisplayString(order?.tracking_no);
            if (!trackingNo || /^chưa có/i.test(trackingNo)) {
                return {
                    ...order,
                    shipping_status: 'Chưa có mã vận đơn',
                    shipping_lookup_error: 'Chưa có mã vận đơn'
                };
            }

            const carrier = detectTrackingCarrier(trackingNo, order.shipping_carrier);
            if (!carrier) {
                return {
                    ...order,
                    shipping_status: 'Chưa nhận diện được đơn vị vận chuyển SPX/GHN',
                    shipping_lookup_error: 'Chưa nhận diện được đơn vị vận chuyển SPX/GHN'
                };
            }

            try {
                const result = carrier === 'SPX'
                    ? await fetchSpxTracking(trackingNo)
                    : await fetchGhnTracking(trackingNo);
                const latest = result.history[0] || null;
                return {
                    ...order,
                    shipping_carrier: result.carrier,
                    shipping_source: result.carrier,
                    shipping_status: latest?.description || result.fallbackStatus || `Chưa có trạng thái từ ${result.carrier}`,
                    shipping_updated_at: latest?.event_time || '',
                    tracking_history: result.history,
                    shipping_lookup_error: ''
                };
            } catch (error) {
                const message = error.message || `Không lấy được trạng thái ${carrier}`;
                return {
                    ...order,
                    shipping_carrier: carrier,
                    shipping_source: carrier,
                    shipping_status: `Không lấy được trạng thái từ ${carrier}`,
                    shipping_updated_at: '',
                    tracking_history: [],
                    shipping_lookup_error: message
                };
            }
        }));
        output.push(...results);
    }

    return output;
}

function extractTotalAmount(...sources) {
    const amountKeys = [
        'final_total',
        'total_amount',
        'cod_amount',
        'order_total',
        'actual_total',
        'payment_total',
        'total_payable',
        'amount_total',
        'escrow_amount',
        'buyer_total_amount',
        'grand_total'
    ];

    for (const source of sources.filter(Boolean)) {
        const candidates = [
            source.info_card?.final_total,
            source.info_card?.total_amount,
            source.info_card?.order_total,
            source.info_card?.payment_total,
            source.payment_info?.final_total,
            source.payment_info?.total_amount,
            source.payment_info?.order_total,
            source.payment_info?.total_payable,
            source.pay_info?.final_total,
            source.pay_info?.total_amount,
            source.checkout_info?.final_total,
            source.checkout_info?.total_amount,
            findFirstValue(source, amountKeys)
        ];

        for (const candidate of candidates) {
            const amount = normalizeMoneyValue(candidate);
            if (amount > 0) return amount;
        }
    }

    return 0;
}

function pickRecipientObject(...sources) {
    const objectKeys = [
        'recipient_address',
        'receiver_address',
        'receiver_addr',
        'shipping_address',
        'shipping_addr',
        'delivery_address',
        'delivery_addr',
        'buyer_address',
        'address_info',
        'address',
        'receiver_info',
        'recipient_info',
        'consignee_info',
        'contact_info',
        'shipping_info',
        'fulfillment_info',
        'logistics_info'
    ];

    for (const source of sources.filter(Boolean)) {
        const directCandidates = [
            source.recipient_address,
            source.receiver_address,
            source.receiver_addr,
            source.shipping_address,
            source.shipping_addr,
            source.delivery_address,
            source.delivery_addr,
            source.buyer_address,
            source.address_info,
            source.receiver_info,
            source.recipient_info,
            source.consignee_info,
            source.contact_info,
            source.shipping_info?.recipient_address,
            source.shipping_info?.shipping_address,
            source.shipping_info?.receiver_address,
            source.fulfillment_info?.recipient_address,
            source.fulfillment_info?.shipping_address,
            source.fulfillment_info?.receiver_address,
            source.fulfillment_info?.address,
            source.logistics_info?.recipient_address,
            source.logistics_info?.shipping_address,
            source.logistics_info?.receiver_address
        ];

        for (const candidate of directCandidates) {
            if (candidate && typeof candidate === 'object' && !Array.isArray(candidate)) return candidate;
        }

        const found = findFirstObject(source, objectKeys);
        if (found) return found;
    }

    return null;
}

function joinAddressParts(addressObject) {
    if (!addressObject || typeof addressObject !== 'object') return '';
    return stringifyAddressValue(addressObject);
}

function getRecipientCandidateFromObject(obj) {
    if (!obj || typeof obj !== 'object' || Array.isArray(obj)) return null;

    const nameKeys = [
        'shipping_name',
        'recipient_name',
        'receiver_name',
        'receiver',
        'buyer_name',
        'consignee',
        'consignee_name',
        'contact_name',
        'fullname',
        'full_name',
        'name',
        'to_name'
    ];
    const phoneKeys = [
        'shipping_phone',
        'recipient_phone',
        'receiver_phone',
        'phone_number',
        'phone',
        'mobile',
        'contact_phone',
        'shipping_mobile',
        'telephone',
        'tel',
        'to_phone'
    ];
    const addressKeys = [
        'full_address',
        'shipping_address',
        'recipient_address',
        'receiver_address',
        'delivery_address',
        'address_text',
        'shipping_address_text',
        'recipient_address_text',
        'detail_address',
        'address',
        'addr',
        'to_address'
    ];

    const name = cleanDisplayString(getObjectValueByKeys(obj, nameKeys));
    const phone = normalizePhoneCandidate(getObjectValueByKeys(obj, phoneKeys));
    const keys = Object.keys(obj).join(' ').toLowerCase();
    const hasRecipientShape = /(recipient|receiver|shipping|delivery|consignee|address|contact)/.test(keys);
    const hasProductShape = /(shop|seller|item|product|voucher|payment|price|fee|model|parcel)/.test(keys);
    const address = stringifyAddressValue(getObjectValueByKeys(obj, addressKeys));

    if (!phone && !address && !hasRecipientShape) return null;
    if (hasProductShape && !hasRecipientShape) return null;

    let score = 0;
    if (name && !/(shop|seller|store|product|item|voucher|shopee)/i.test(name)) score += 3;
    if (phone) score += 5;
    if (address && address.length >= 8) score += 5;

    if (hasRecipientShape) score += 2;
    if (hasProductShape) score -= 3;

    if (score <= 0) return null;

    return { name, phone, address, score };
}

function findBestRecipientCandidate(...sources) {
    const candidates = [];

    for (const source of sources.filter(Boolean)) {
        const directObject = pickRecipientObject(source);
        if (directObject) {
            const candidate = getRecipientCandidateFromObject(directObject);
            if (candidate) candidates.push({ ...candidate, score: candidate.score + 3 });
        }

        getAllObjects(source).forEach(obj => {
            const candidate = getRecipientCandidateFromObject(obj);
            if (candidate) candidates.push(candidate);
        });
    }

    candidates.sort((a, b) => b.score - a.score);
    return candidates[0] || null;
}

function extractRecipientInfo(...sources) {
    const bestCandidate = findBestRecipientCandidate(...sources);
    const addressObject = pickRecipientObject(...sources);
    const nameCandidates = [];
    const phoneCandidates = [];
    const addressCandidates = [];

    for (const source of sources.filter(Boolean)) {
        nameCandidates.push(
            source.shipping_name,
            source.recipient_name,
            source.receiver_name,
            source.buyer_name,
            source.consignee,
            source.consignee_name,
            source.contact_name,
            source.full_name,
            findFirstValue(source, ['shipping_name', 'recipient_name', 'receiver_name', 'consignee', 'consignee_name', 'contact_name', 'buyer_name', 'full_name'])
        );
        phoneCandidates.push(
            source.shipping_phone,
            source.recipient_phone,
            source.receiver_phone,
            source.phone,
            source.phone_number,
            source.mobile,
            source.contact_phone,
            source.telephone,
            source.tel,
            findFirstValue(source, ['shipping_phone', 'recipient_phone', 'receiver_phone', 'phone_number', 'phone', 'mobile', 'contact_phone', 'telephone', 'tel'])
        );
        addressCandidates.push(
            source.shipping_address,
            source.full_address,
            source.recipient_address_text,
            source.shipping_address_text,
            source.address_text,
            source.detail_address,
            findFirstValue(source, ['shipping_address', 'full_address', 'recipient_address_text', 'shipping_address_text', 'address_text', 'detail_address', 'to_address'])
        );
    }

    if (bestCandidate) {
        nameCandidates.unshift(bestCandidate.name);
        phoneCandidates.unshift(bestCandidate.phone);
        addressCandidates.unshift(bestCandidate.address);
    }

    if (addressObject) {
        nameCandidates.unshift(
            addressObject.shipping_name,
            addressObject.name,
            addressObject.recipient_name,
            addressObject.receiver_name,
            addressObject.consignee,
            addressObject.contact_name
        );
        phoneCandidates.unshift(
            addressObject.shipping_phone,
            addressObject.phone,
            addressObject.phone_number,
            addressObject.recipient_phone,
            addressObject.receiver_phone,
            addressObject.mobile,
            addressObject.contact_phone,
            addressObject.telephone,
            addressObject.tel
        );
        addressCandidates.unshift(
            addressObject.shipping_address,
            addressObject.full_address,
            addressObject.address,
            addressObject.address_text,
            addressObject.detail_address,
            joinAddressParts(addressObject)
        );
    }

    return {
        recipient_name: cleanDisplayString(pickFirstSafeString(nameCandidates)) || 'Chưa có',
        recipient_phone: normalizePhoneCandidate(pickFirstSafeString(phoneCandidates)) || cleanDisplayString(pickFirstSafeString(phoneCandidates)) || 'Chưa có',
        recipient_address: stringifyAddressValue(pickFirstSafeString(addressCandidates)) || cleanDisplayString(pickFirstSafeString(addressCandidates)) || 'Chưa có'
    };
}

function extractProductMeta(detail, fallbackData, itemList) {
    const firstItem = Array.isArray(itemList) && itemList.length > 0 ? itemList[0] : {};
    const quantity = getNumericValue(
        firstItem.amount ||
        firstItem.quantity ||
        firstItem.model_quantity_purchased ||
        firstItem.item_count ||
        findFirstValue(detail, ['quantity', 'amount', 'model_quantity_purchased']) ||
        findFirstValue(fallbackData, ['quantity', 'amount', 'model_quantity_purchased'])
    ) || 1;

    const shopName = cleanDisplayString(
        detail?.shop_info?.shop_name ||
        detail?.shop?.shop_name ||
        detail?.shop_name ||
        fallbackData?.shop_info?.shop_name ||
        fallbackData?.shop?.shop_name ||
        fallbackData?.shop_name ||
        findFirstValue(detail, ['shop_name']) ||
        findFirstValue(fallbackData, ['shop_name'])
    );

    return { product_quantity: quantity, shop_name: shopName || 'Chưa có shop' };
}

function normalizeShopeeOrderItems(itemList) {
    if (!Array.isArray(itemList)) return [];

    return itemList.map((item, index) => {
        const shopId = cleanDisplayString(
            item.shopid ||
            item.shop_id ||
            item.shop?.shopid ||
            item.shop?.shop_id ||
            item.shop_info?.shopid ||
            item.shop_info?.shop_id ||
            findFirstValue(item, ['shopid', 'shop_id'])
        );
        const itemId = cleanDisplayString(
            item.itemid ||
            item.item_id ||
            item.item?.itemid ||
            item.item?.item_id ||
            item.item_info?.itemid ||
            item.item_info?.item_id ||
            findFirstValue(item, ['itemid', 'item_id'])
        );
        const productName = cleanDisplayString(
            item.item_name ||
            item.name ||
            item.product_name ||
            item.item?.name ||
            item.item_info?.name ||
            findFirstValue(item, ['item_name', 'product_name', 'name'])
        );
        const modelName = cleanDisplayString(
            item.model_name ||
            item.model?.name ||
            item.variation_name ||
            item.variation ||
            item.option_name ||
            item.model_info?.model_name ||
            findFirstValue(item, ['model_name', 'variation_name', 'variation', 'option_name'])
        );
        const quantity = getNumericValue(
            item.amount ||
            item.quantity ||
            item.model_quantity_purchased ||
            item.item_count ||
            findFirstValue(item, ['quantity', 'amount', 'model_quantity_purchased', 'item_count'])
        ) || 1;

        return {
            index,
            shop_id: shopId,
            item_id: itemId,
            product_url: shopId && itemId ? `https://shopee.vn/product/${shopId}/${itemId}` : '',
            product_name: productName || 'Sản phẩm Shopee',
            model_name: modelName,
            quantity
        };
    });
}

function normalizeOrderDetail(d, fallbackOrderId, fallbackData = null) {
    const t1 = d?.tracking_info?.tracking_no || d?.tracking_info?.tracking_number;
    const t2 = d?.shipping_document_info?.tracking_number;
    const t3 = findFirstValue(d, ['tracking_no', 'tracking_number', 'waybill', 'trackingid']);
    const t4 = findFirstValue(fallbackData, ['tracking_no', 'tracking_number', 'waybill', 'trackingid']);
    const tracking_no = getSafeString(t1) || getSafeString(t2) || getSafeString(t3) || getSafeString(t4) || 'Chưa có MVĐ';
    const status_text = extractStatusText(d, fallbackData);
    const status_group = getStatusGroup(status_text);
    const total_amount = extractTotalAmount(d, fallbackData);

    let product_name = 'Sản phẩm Shopee';
    const item_list = d?.item_list || d?.items || d?.order_items || findFirstValue(d, ['item_list', 'items', 'order_items']) || fallbackData?.item_list || fallbackData?.items || fallbackData?.order_items;

    if (Array.isArray(item_list) && item_list.length > 0) {
        const firstItem = item_list[0];
        const n1 = firstItem.item_name || firstItem.name || firstItem.product_name || firstItem.model_name;
        product_name = getSafeString(n1) || 'Sản phẩm Shopee';
        if (item_list.length > 1 && product_name !== 'Sản phẩm Shopee') {
            product_name += ` (+${item_list.length - 1} SP)`;
        }
    } else {
        const n2 = findFirstValue(d, ['item_name', 'product_name', 'name']) || findFirstValue(fallbackData, ['item_name', 'product_name', 'name']);
        product_name = getSafeString(n2) || product_name;
    }

    const recipient = extractRecipientInfo(d, fallbackData);
    const productMeta = extractProductMeta(d, fallbackData, item_list);
    const normalizedItems = normalizeShopeeOrderItems(item_list);
    const shipping_carrier = extractShippingCarrier(d, fallbackData);

    return {
        order_id: normalizeOrderId(d?.order_id) || normalizeOrderId(fallbackData?.order_id) || normalizeOrderId(fallbackOrderId),
        tracking_no,
        status_text,
        status_group,
        shipping_carrier,
        shipping_source: '',
        shipping_status: 'Chưa tra cứu trạng thái vận chuyển',
        shipping_updated_at: '',
        tracking_history: [],
        shipping_lookup_error: '',
        total_amount,
        product_name,
        product_quantity: productMeta.product_quantity,
        shop_name: productMeta.shop_name,
        items: normalizedItems,
        recipient_name: recipient.recipient_name,
        recipient_phone: recipient.recipient_phone,
        recipient_address: recipient.recipient_address
    };
}

function makeOrderPlaceholder(orderId) {
    return {
        order_id: normalizeOrderId(orderId),
        tracking_no: 'Chưa có MVĐ',
        status_text: 'Đã tìm thấy đơn, chưa lấy được chi tiết',
        status_group: 'processing',
        shipping_carrier: '',
        shipping_source: '',
        shipping_status: 'Chưa có trạng thái vận chuyển',
        shipping_updated_at: '',
        tracking_history: [],
        shipping_lookup_error: 'Chưa có mã vận đơn',
        total_amount: 0,
        product_name: 'Đơn hàng Shopee',
        product_quantity: 1,
        shop_name: 'Chưa có shop',
        recipient_name: 'Chưa có',
        recipient_phone: 'Chưa có',
        recipient_address: 'Chưa có'
    };
}

async function fetchAllOrderEntries(headers, agent) {
    const orderEntries = [];
    const seen = new Set();

    for (let page = 0; page < SHOPEE_ORDER_MAX_PAGES; page++) {
        const offset = page * SHOPEE_ORDER_PAGE_LIMIT;
        const listUrl = `https://shopee.vn/api/v4/order/get_all_order_and_checkout_list?_oft=0&limit=${SHOPEE_ORDER_PAGE_LIMIT}&offset=${offset}`;
        const orderRes = await axios.get(listUrl, {
            headers,
            httpAgent: agent,
            httpsAgent: agent,
            proxy: false,
            timeout: 15000
        });

        const apiError = orderRes.data?.error;
        if (!orderRes.data || (apiError !== undefined && apiError !== null && apiError !== 0 && apiError !== false && apiError !== '')) {
            throw new Error('SHOPEE_REJECTED_COOKIE');
        }

        const orderObjects = bfsObjectsByKey(orderRes.data, 'order_id');
        const pageIds = [...new Set(bfsValuesByKey(orderRes.data, 'order_id').map(normalizeOrderId).filter(Boolean))];
        let newCount = 0;

        for (const id of pageIds) {
            if (!seen.has(id)) {
                seen.add(id);
                const listData = orderObjects.find(item => normalizeOrderId(item.order_id) === id) || null;
                orderEntries.push({ orderId: id, listData });
                newCount++;
            }
        }

        if (pageIds.length === 0 || newCount === 0 || pageIds.length < SHOPEE_ORDER_PAGE_LIMIT) break;
    }

    return orderEntries;
}

async function fetchOrderDetails(orderIds, headers, agent) {
    const details = [];

    for (let i = 0; i < orderIds.length; i += SHOPEE_DETAIL_BATCH_SIZE) {
        const batch = orderIds.slice(i, i + SHOPEE_DETAIL_BATCH_SIZE);
        const batchResults = await Promise.all(batch.map(async (orderId) => {
            try {
                const detailUrl = `https://shopee.vn/api/v4/order/get_order_detail?_oft=0&order_id=${encodeURIComponent(orderId)}`;
                const detailRes = await axios.get(detailUrl, {
                    headers,
                    httpAgent: agent,
                    httpsAgent: agent,
                    proxy: false,
                    timeout: 12000
                });
                return { orderId, data: detailRes.data?.data || null };
            } catch (error) {
                return { orderId, data: null };
            }
        }));

        details.push(...batchResults);
    }

    return details;
}

function parseAccountLine(line) {
    let username = '';
    let password = '';
    let phoneHint = '';
    let cookie = '';
    const parts = line.split('|').map(part => part.trim());

    if (parts.length >= 3) {
        username = parts[0];
        password = parts[1];
        const rest = parts.slice(2).filter(Boolean);
        const cookieIndex = rest.findIndex(part => /(?:^|;)\s*(SPC_ST|SPC_F|csrftoken|language)=/i.test(part));

        if (cookieIndex >= 0) {
            phoneHint = rest.slice(0, cookieIndex).join('|').trim();
            cookie = rest.slice(cookieIndex).join('|').trim();
        } else if (rest.length > 1) {
            phoneHint = rest.slice(0, -1).join('|').trim();
            cookie = rest[rest.length - 1];
        } else {
            cookie = rest.join('|').trim();
        }
    } else if (parts.length === 2 && !hasSpcSt(line)) {
        username = parts[0];
        password = parts[1];
    } else {
        cookie = line.trim();
    }

    cookie = normalizeCookieInput(cookie);

    return { username, password, phoneHint, cookie };
}

async function ensureAccountSession(acc, forcePasswordLogin = false) {
    if (hasSpcSt(acc.cookie) && !forcePasswordLogin) return { ok: true };

    const parsed = parseAccountLine(acc.rawInput || '');
    const username = acc.username || parsed.username;
    const password = parsed.password;
    const cookieInput = normalizeCookieInput(acc.cookie || parsed.cookie);

    if (!forcePasswordLogin) {
        const savedSessionOr = [];
        if (acc.rawInput) savedSessionOr.push({ rawInput: acc.rawInput });
        if (username) savedSessionOr.push({ username });
        if (acc.phoneHint || parsed.phoneHint) savedSessionOr.push({ phoneHint: acc.phoneHint || parsed.phoneHint });
        if (savedSessionOr.length) {
            const scopedQuery = { cookie: /SPC_ST=/i, $or: savedSessionOr };
            if (acc.telegramId) scopedQuery.telegramId = String(acc.telegramId);
            const savedEntry = await findSavedShopeeSessionAccount(scopedQuery)
                || await findSavedShopeeSessionAccount({ cookie: /SPC_ST=/i, $or: savedSessionOr });
            const savedAccount = savedEntry?.account;
            if (savedAccount?.cookie && hasSpcSt(savedAccount.cookie)) {
                acc.cookie = savedAccount.cookie;
                acc.username = savedAccount.username || username;
                acc.loginMethod = savedAccount.loginMethod || 'saved_session';
                acc.accountInfo = savedAccount.accountInfo || acc.accountInfo || {};
                acc.status = 'Dùng SPC_ST đã lưu';
                acc.lastChecked = new Date();
                await acc.save();
                return { ok: true };
            }
        }
    }

    if (username && password && hasSpcF(cookieInput)) {
        const loginResult = await loginShopeeWithPassword({
            username,
            password,
            cookieInput,
            proxy: acc.proxy,
            phone: acc.phoneHint || parsed.phoneHint || ''
        });

        if (loginResult.success && hasSpcSt(loginResult.cookie)) {
            acc.cookie = loginResult.cookie;
            acc.username = loginResult.accountInfo?.username || username;
            acc.loginMethod = 'password';
            acc.accountInfo = loginResult.accountInfo || {};
            acc.status = 'Đăng nhập OK';
            await acc.save();
            return { ok: true };
        }

        acc.status = `Login lỗi: ${loginResult.error || 'Không đăng nhập được'}`;
        acc.lastChecked = new Date();
        await acc.save();
        return { ok: false, loginAttempted: true };
    }

    return { ok: false };
}

async function refreshAccountOrders(acc, allowRelogin = true) {
    await assignSystemProxyToAccount(acc, { rotate: true });
    const sessionResult = await ensureAccountSession(acc);

    if (!acc.cookie || !hasSpcSt(acc.cookie)) {
        if (sessionResult.loginAttempted) return acc;
        acc.status = 'Thiếu SPC_ST';
        acc.ordersSummary = [];
        acc.lastChecked = new Date();
        await acc.save();
        return acc;
    }

    const { cookieStr, csrfToken } = buildShopeeCookie(acc.cookie);
    const agent = getProxyAgent(acc.proxy);
    const variants = makeShopeeHeaderVariants(cookieStr, csrfToken);

    let successOrderIds = null;
    let successDetails = null;
    let lastError = null;

    for (const headers of variants) {
        try {
            const orderEntries = await fetchAllOrderEntries(headers, agent);
            const orderIds = orderEntries.map(item => item.orderId);
            const details = await fetchOrderDetails(orderIds, headers, agent);
            successOrderIds = orderEntries;
            successDetails = details;
            break;
        } catch (error) {
            lastError = error;
        }
    }

    if (successOrderIds !== null) {
        const detailMap = new Map(successDetails.map(item => [normalizeOrderId(item.orderId), item]));
        const normalizedOrders = successOrderIds.map(({ orderId, listData }) => {
            const result = detailMap.get(normalizeOrderId(orderId)) || {};
            const detail = result.data;
            if (detail || listData) return normalizeOrderDetail(detail || listData, orderId, listData);
            return makeOrderPlaceholder(orderId);
        });
        const trackedOrders = await enrichOrdersWithCarrierTracking(normalizedOrders);
        acc.ordersSummary = dedupeOrderList(trackedOrders).orders;

        if (!acc.username || !acc.accountInfo || !Object.keys(acc.accountInfo || {}).length) {
            try {
                const accountInfo = await getShopeeAccountInfo(acc.cookie, agent);
                if (accountInfo) {
                    acc.accountInfo = accountInfo;
                    acc.username = accountInfo.username || accountInfo.name || acc.username;
                }
            } catch (error) {}
        }
        acc.status = 'Live';
    } else {
        if (lastError?.message === 'SHOPEE_REJECTED_COOKIE' || lastError?.response?.status === 401) {
            if (allowRelogin) {
                const relogin = await ensureAccountSession(acc, true);
                if (relogin.ok) return refreshAccountOrders(acc, false);
                if (relogin.loginAttempted) return acc;
            }
            acc.status = 'Cookie Die';
        } else if (lastError?.code === 'ECONNABORTED' || lastError?.message?.includes('timeout')) {
            acc.status = 'Proxy Timeout';
        } else if (lastError?.response?.status === 403) {
            acc.status = 'Proxy bị Block (403)';
        } else {
            acc.status = 'Lỗi Kết Nối';
        }
    }

    acc.lastChecked = new Date();
    await acc.save();
    return acc;
}

function canAttemptAccountCheck({ username, password, cookie }) {
    return hasSpcSt(cookie) || (username && password && hasSpcF(cookie));
}

function isAccountReadyForDashboard(acc) {
    return acc?.status === 'Live' && Array.isArray(acc.ordersSummary);
}

function getAccountRejectReason(acc, parsed = {}) {
    const status = String(acc?.status || '').trim();
    if (status) return status;
    if (!canAttemptAccountCheck(parsed)) return 'Thiếu SPC_ST hoặc thiếu bộ username|password|SPC_F để login';
    return 'Không đăng nhập hoặc không đọc được đơn hàng';
}

function normalizeMatchText(value) {
    const text = cleanDisplayString(value);
    if (!text || text === 'Chưa có') return '';
    return text
        .normalize('NFD')
        .replace(/[\u0300-\u036f]/g, '')
        .replace(/đ/g, 'd')
        .replace(/Đ/g, 'D')
        .toLowerCase()
        .replace(/[^\p{L}\p{N}]+/gu, ' ')
        .trim();
}

function normalizePhone(value) {
    const digits = String(value || '').replace(/\D/g, '');
    if (!digits || digits.length < 7) return '';
    return digits.replace(/^84/, '0');
}

async function enrichAccountsForResponse(accounts) {
    return enrichAccountsWithOrderMatches(accounts);
}

function enrichAccountsWithOrderMatches(accounts) {
    const plainAccounts = accounts.map(acc => (typeof acc.toObject === 'function' ? acc.toObject() : acc));
    const refs = [];

    plainAccounts.forEach(account => {
        (account.ordersSummary || []).forEach(order => refs.push({ account, order }));
    });

    const maps = {
        phone: new Map(),
        address: new Map(),
        receiver: new Map()
    };

    refs.forEach(ref => {
        const phoneKey = normalizePhone(ref.order.recipient_phone);
        const addressKey = normalizeMatchText(ref.order.recipient_address);
        const receiverKey = normalizeMatchText(ref.order.recipient_name);

        if (phoneKey) {
            if (!maps.phone.has(phoneKey)) maps.phone.set(phoneKey, []);
            maps.phone.get(phoneKey).push(ref);
        }
        if (addressKey) {
            if (!maps.address.has(addressKey)) maps.address.set(addressKey, []);
            maps.address.get(addressKey).push(ref);
        }
        if (receiverKey) {
            if (!maps.receiver.has(receiverKey)) maps.receiver.set(receiverKey, []);
            maps.receiver.get(receiverKey).push(ref);
        }
    });

    refs.forEach(ref => {
        const tags = [];
        const phoneMatches = maps.phone.get(normalizePhone(ref.order.recipient_phone)) || [];
        const addressMatches = maps.address.get(normalizeMatchText(ref.order.recipient_address)) || [];
        const receiverMatches = maps.receiver.get(normalizeMatchText(ref.order.recipient_name)) || [];

        if (phoneMatches.length > 1) tags.push({ type: 'phone', label: 'Trùng SĐT', count: phoneMatches.length });
        if (addressMatches.length > 1) tags.push({ type: 'address', label: 'Trùng địa chỉ', count: addressMatches.length });
        if (receiverMatches.length > 1) tags.push({ type: 'receiver', label: 'Trùng tên', count: receiverMatches.length });

        ref.order.match_tags = tags;
        ref.order.match_count = Math.max(0, phoneMatches.length, addressMatches.length, receiverMatches.length);
    });

    return plainAccounts;
}

function flattenOrderRows(accounts) {
    const rows = [];
    accounts.forEach(account => {
        (account.ordersSummary || []).forEach(order => {
            rows.push({
                account_id: account._id,
                username: account.username,
                phoneHint: account.phoneHint,
                proxy: account.proxy,
                status: account.status,
                loginMethod: account.loginMethod,
                lastChecked: account.lastChecked,
                order
            });
        });
    });
    return rows;
}

function getSavedOrderGroup(order) {
    return order?.status_group || getStatusGroup(order?.status_text || '');
}

function isFinalSavedOrder(order) {
    return ['delivered', 'cancelled'].includes(getSavedOrderGroup(order));
}

function findOrderInAccount(account, orderId) {
    const normalizedOrderId = normalizeOrderId(orderId);
    if (!normalizedOrderId || !Array.isArray(account?.ordersSummary)) return null;
    return account.ordersSummary.find(order => normalizeOrderId(order?.order_id) === normalizedOrderId) || null;
}

function normalizeCancelReasonCode(value) {
    const parsed = Number(value);
    return Number.isInteger(parsed) && parsed > 0 ? parsed : SHOPEE_ORDER_CANCEL_REASON_CODE;
}

function normalizeCancelReasonText(value) {
    return cleanDisplayString(value || SHOPEE_ORDER_CANCEL_REASON_TEXT)
        .slice(0, 240)
        || SHOPEE_ORDER_CANCEL_REASON_TEXT;
}

function toShopeeOrderIdPayload(orderId) {
    const normalizedOrderId = normalizeOrderId(orderId);
    if (!normalizedOrderId) return null;
    if (/^\d+$/.test(normalizedOrderId)) {
        const numericId = Number(normalizedOrderId);
        if (Number.isSafeInteger(numericId)) return numericId;
    }
    return normalizedOrderId;
}

function isShopeeOrderCancelSuccess(response) {
    const status = Number(response?.status || 0);
    const data = response?.data || {};
    const code = data.error ?? data.error_code ?? data.code;
    if (status < 200 || status >= 300) return false;
    if (data.success === true || data.ok === true || data.status === true) return true;
    return code === undefined || code === null || code === '' || code === false || code === 0 || code === '0';
}

function extractShopeeSzDeviceFingerprint(cookieStr, override = '') {
    return cleanDisplayString(
        override ||
        getDecodedCookieValue(cookieStr, 'af-ac-enc-sz-token') ||
        getDecodedCookieValue(cookieStr, 'shopee_webUnique_ccd') ||
        getDecodedCookieValue(cookieStr, 'shopee_webunique_ccd')
    );
}

function makeShopeeOrderCancelHeaders(cookieStr, csrfToken, szDeviceFingerprint) {
    const headers = {
        accept: 'application/json',
        'accept-language': 'vi-VN,vi;q=0.9,fr-FR;q=0.8,fr;q=0.7,en-US;q=0.6,en;q=0.5',
        'content-type': 'application/json',
        Cookie: cookieStr,
        origin: 'https://shopee.vn',
        priority: 'u=1, i',
        referer: 'https://shopee.vn/user/purchase',
        'sec-ch-ua': '"Chromium";v="148", "Google Chrome";v="148", "Not/A)Brand";v="99"',
        'sec-ch-ua-mobile': '?0',
        'sec-ch-ua-platform': '"Windows"',
        'sec-fetch-dest': 'empty',
        'sec-fetch-mode': 'cors',
        'sec-fetch-site': 'same-origin',
        'user-agent': 'Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/148.0.0.0 Safari/537.36',
        'x-api-source': 'pc',
        'x-shopee-language': 'vi',
        'x-sz-sdk-version': '1.12.39'
    };

    if (csrfToken) {
        headers['x-csrftoken'] = csrfToken;
        headers['X-CSRFToken'] = csrfToken;
    }
    if (szDeviceFingerprint) headers['af-ac-enc-sz-token'] = szDeviceFingerprint;

    for (const headerKey of ['af-ac-enc-dat', 'd-nonptcha-sync', 'x-sap-ri', 'x-sap-sec']) {
        const headerValue = getDecodedCookieValue(cookieStr, headerKey);
        if (headerValue) headers[headerKey] = headerValue;
    }

    return headers;
}

function isShopeeOrderCancelRetryableResult(result = {}) {
    const status = Number(result.status || 0);
    const data = result.data || {};
    const text = stringifyShopeeResponseData(data);
    return [0, 401, 403].includes(status)
        || isShopeeSecurityError(data)
        || /90309999|captcha|forbidden|blocked|deny|token|fingerprint|sz|anti|request_failed|non_json|csrf/i.test(text);
}

async function requestShopeeOrderCancelDirect(account, shopeeOrderId, reasonCode, cookieStr, csrfToken, szDeviceFingerprint) {
    const agent = getProxyAgent(account.proxy);
    const payload = {
        order_id: shopeeOrderId,
        cancel_reason_code: reasonCode,
        sz_device_fingerprint: szDeviceFingerprint
    };

    try {
        const response = await axios.post(SHOPEE_ORDER_CANCEL_API, payload, {
            headers: makeShopeeOrderCancelHeaders(cookieStr, csrfToken, szDeviceFingerprint),
            httpAgent: agent,
            httpsAgent: agent,
            proxy: false,
            timeout: SHOPEE_ORDER_CANCEL_DIRECT_TIMEOUT,
            validateStatus: () => true
        });
        return {
            success: isShopeeOrderCancelSuccess(response),
            status: response.status,
            data: response.data || {},
            error: isShopeeOrderCancelSuccess(response)
                ? ''
                : shopeeApiError(response.data || {}, response.status, 'Shopee từ chối hủy đơn')
        };
    } catch (error) {
        const data = {
            error: error.code || 'request_failed',
            error_msg: error.code === 'ECONNABORTED'
                ? 'Shopee phản hồi quá chậm'
                : (error.message || 'Không kết nối được Shopee')
        };
        return {
            success: false,
            status: 0,
            data,
            error: shopeeApiError(data, 0, 'Không kết nối được Shopee')
        };
    }
}

function isSameShopeeSessionCookie(oldCookie, newCookie) {
    const oldSpcSt = getCookieValue(oldCookie || '', 'SPC_ST');
    const newSpcSt = getCookieValue(newCookie || '', 'SPC_ST');
    return !oldSpcSt || !newSpcSt || oldSpcSt === newSpcSt;
}

async function saveHydratedShopeeCookie(account, hydratedCookie) {
    if (!account || !hydratedCookie || !String(hydratedCookie).includes('SPC_ST=')) return false;
    if (!isSameShopeeSessionCookie(account.cookie || '', hydratedCookie)) return false;
    if (shopeeCookieSecurityScore(hydratedCookie) < shopeeCookieSecurityScore(account.cookie || '')) return false;

    account.cookie = hydratedCookie;
    account.lastChecked = new Date();
    try {
        await account.save();
    } catch (error) {}
    return true;
}

async function cancelShopeeOrderWithBrowser(account, orderId, reasonCode) {
    if (!playwright) {
        return { success: false, status: 500, error: 'Playwright chưa được cài đặt nên không tự lấy token Shopee được' };
    }

    const shopeeOrderId = toShopeeOrderIdPayload(orderId);
    if (!shopeeOrderId) {
        return { success: false, status: 400, error: 'Mã đơn hàng không hợp lệ' };
    }

    const session = ensureShopeeAccountCookieDefaults(
        buildShopeeCookie(account.cookie || '').cookieStr,
        extractCsrfToken(account.cookie || '')
    );
    if (!session.cookieStr || !session.cookieStr.includes('SPC_ST=')) {
        return { success: false, status: 401, error: 'Tài khoản thiếu SPC_ST để mở Shopee lấy token' };
    }

    const proxyUrl = String(account.proxy || '');
    const browser = await ensureShopeeAccountBrowser(proxyUrl);
    if (!browser) {
        return { success: false, status: 500, error: 'Không mở được browser để lấy token Shopee' };
    }

    let pageEntry = null;
    let context = null;
    try {
        pageEntry = await acquireShopeeAccountPage(browser, proxyUrl, session, [
            'https://shopee.vn/user/purchase',
            'https://shopee.vn/'
        ]);
        context = pageEntry.context;
        const page = pageEntry.page;
        const capturedHeaders = pageEntry.capturedHeaders || {};

        if (!/shopee\.vn\/user\/purchase/i.test(page.url() || '')) {
            await page.goto('https://shopee.vn/user/purchase', {
                waitUntil: 'domcontentloaded',
                timeout: SHOPEE_ORDER_CANCEL_NAV_TIMEOUT
            }).catch(() => {});
        }
        await settleShopeeAccountPage(page, Math.max(1000, Math.min(1500, SHOPEE_ACCOUNT_BROWSER_SETTLE_TIMEOUT || 0)));

        const probeShopeeOrderList = async () => page.evaluate(async () => {
            function readCookie(name) {
                const hit = document.cookie.split('; ').find(row => row.startsWith(name + '='));
                return hit ? decodeURIComponent(hit.split('=').slice(1).join('=')) : '';
            }
            const csrfToken = readCookie('csrftoken');
            const controller = new AbortController();
            const timeoutId = setTimeout(() => controller.abort(), 2500);
            try {
                await fetch('https://shopee.vn/api/v4/order/get_all_order_and_checkout_list?_oft=0&limit=1&offset=0', {
                    method: 'GET',
                    headers: {
                        Accept: 'application/json',
                        'x-api-source': 'pc',
                        'x-shopee-language': 'vi',
                        'x-requested-with': 'XMLHttpRequest',
                        'x-csrftoken': csrfToken,
                        'X-CSRFToken': csrfToken
                    },
                    credentials: 'include',
                    signal: controller.signal
                });
            } catch (error) {}
            clearTimeout(timeoutId);
        });

        let hydratedCookie = session.cookieStr;
        let szDeviceFingerprint = '';
        for (let attempt = 0; attempt < SHOPEE_ORDER_CANCEL_HYDRATE_ATTEMPTS; attempt += 1) {
            await probeShopeeOrderList().catch(() => {});
            await page.waitForTimeout(350 + attempt * 250).catch(() => {});
            hydratedCookie = await exportShopeeAccountBrowserCookie(context, page, hydratedCookie, capturedHeaders);
            szDeviceFingerprint = extractShopeeSzDeviceFingerprint(hydratedCookie)
                || cleanDisplayString(capturedHeaders['af-ac-enc-sz-token']);
            if (szDeviceFingerprint) break;
            if (attempt + 1 < SHOPEE_ORDER_CANCEL_HYDRATE_ATTEMPTS) {
                await page.reload({ waitUntil: 'domcontentloaded', timeout: SHOPEE_ORDER_CANCEL_NAV_TIMEOUT }).catch(() => {});
                await settleShopeeAccountPage(page, 1000).catch(() => {});
            }
        }

        if (!szDeviceFingerprint) {
            return {
                success: false,
                status: 400,
                error: 'Đã mở Shopee nhưng chưa lấy được af-ac-enc-sz-token. Cookie/session này có thể đã hết hạn hoặc bị Shopee chặn.'
            };
        }

        const payload = {
            order_id: shopeeOrderId,
            cancel_reason_code: reasonCode,
            sz_device_fingerprint: szDeviceFingerprint
        };

        const runBrowserCancel = async () => page.evaluate(async ({ url, payload, fingerprint, timeoutMs }) => {
            function readCookie(name) {
                const hit = document.cookie.split('; ').find(row => row.startsWith(name + '='));
                return hit ? decodeURIComponent(hit.split('=').slice(1).join('=')) : '';
            }
            const csrfToken = readCookie('csrftoken');
            const controller = new AbortController();
            const timeoutId = setTimeout(() => controller.abort(), timeoutMs);
            try {
                const response = await fetch(url, {
                    method: 'POST',
                    headers: {
                        Accept: 'application/json',
                        'Content-Type': 'application/json',
                        'af-ac-enc-sz-token': fingerprint,
                        'x-api-source': 'pc',
                        'x-shopee-language': 'vi',
                        'x-sz-sdk-version': '1.12.39',
                        'x-csrftoken': csrfToken,
                        'X-CSRFToken': csrfToken
                    },
                    credentials: 'include',
                    referrer: 'https://shopee.vn/user/purchase',
                    signal: controller.signal,
                    body: JSON.stringify(payload)
                });
                const text = await response.text();
                let data = {};
                try {
                    data = text ? JSON.parse(text) : {};
                } catch (error) {
                    data = { error: 'non_json', error_msg: text.slice(0, 240) };
                }
                return { status: response.status, data };
            } catch (error) {
                return {
                    status: 0,
                    data: {
                        error: 'request_failed',
                        error_msg: String(error?.message || error)
                    }
                };
            } finally {
                clearTimeout(timeoutId);
            }
        }, { url: SHOPEE_ORDER_CANCEL_API, payload, fingerprint: szDeviceFingerprint, timeoutMs: 6500 });

        let browserResponse = null;
        for (let attempt = 0; attempt < 2; attempt += 1) {
            browserResponse = await runBrowserCancel();
            const response = {
                status: browserResponse?.status || 0,
                data: browserResponse?.data || {}
            };
            if (isShopeeOrderCancelSuccess(response) || !isShopeeOrderCancelRetryableResult(response)) break;
            await probeShopeeOrderList().catch(() => {});
            await page.waitForTimeout(350 + attempt * 250).catch(() => {});
            hydratedCookie = await exportShopeeAccountBrowserCookie(context, page, hydratedCookie, capturedHeaders);
            szDeviceFingerprint = extractShopeeSzDeviceFingerprint(hydratedCookie)
                || cleanDisplayString(capturedHeaders['af-ac-enc-sz-token'])
                || szDeviceFingerprint;
            payload.sz_device_fingerprint = szDeviceFingerprint;
        }

        await page.waitForTimeout(150).catch(() => {});
        hydratedCookie = await exportShopeeAccountBrowserCookie(context, page, hydratedCookie, capturedHeaders);
        await saveHydratedShopeeCookie(account, hydratedCookie);

        const response = {
            status: browserResponse?.status || 0,
            data: browserResponse?.data || {}
        };
        if (isShopeeOrderCancelSuccess(response)) {
            return {
                success: true,
                status: response.status,
                data: response.data,
                hydrated: true
            };
        }

        return {
            success: false,
            status: response.status || 502,
            data: response.data,
            hydrated: true,
            error: shopeeApiError(response.data || {}, response.status || 502, 'Shopee từ chối hủy đơn trong browser')
        };
    } catch (error) {
        const errorText = compactBrowserLaunchError(error);
        if (isBrowserClosedError(errorText) || isBrowserClosedError(error)) {
            await resetShopeeAccountBrowser(proxyUrl);
        }
        return {
            success: false,
            status: 500,
            error: errorText || 'Không tự lấy token Shopee được'
        };
    } finally {
        if (pageEntry) {
            if (pageEntry.page && pageEntry.page.isClosed()) {
                if (pageEntry.key) shopeeAccountPagePool.delete(pageEntry.key);
                await closeShopeeAccountPageEntry(pageEntry);
            } else {
                pageEntry.busy = false;
                pageEntry.lastUsed = Date.now();
                enforceShopeeAccountPagePoolLimit(pageEntry.key || '');
                if (!pageEntry.pooled && context) await context.close().catch(() => {});
            }
        }
    }
}

async function cancelShopeeOrder(account, orderId, reasonCode, reasonText, szDeviceFingerprintOverride = '') {
    await assignSystemProxyToAccount(account, { rotate: true });
    const sessionResult = await ensureAccountSession(account);
    if (!account.cookie || !hasSpcSt(account.cookie)) {
        return {
            success: false,
            status: 401,
            error: sessionResult.loginAttempted
                ? (account.status || 'Không đăng nhập lại được Shopee')
                : 'Tài khoản thiếu SPC_ST để hủy đơn'
        };
    }

    const shopeeOrderId = toShopeeOrderIdPayload(orderId);
    if (!shopeeOrderId) {
        return { success: false, status: 400, error: 'Mã đơn hàng không hợp lệ' };
    }

    let lastResult = null;
    const runDirectCancel = async () => {
        const { cookieStr, csrfToken } = buildShopeeCookie(account.cookie);
        const szDeviceFingerprint = extractShopeeSzDeviceFingerprint(cookieStr, szDeviceFingerprintOverride);
        if (!szDeviceFingerprint) return null;
        return requestShopeeOrderCancelDirect(
            account,
            shopeeOrderId,
            reasonCode,
            cookieStr,
            csrfToken,
            szDeviceFingerprint
        );
    };

    lastResult = await runDirectCancel();
    if (lastResult?.success) return lastResult;
    if (lastResult && !isShopeeOrderCancelRetryableResult(lastResult)) return lastResult;

    const browserResult = await promiseWithTimeout(
        cancelShopeeOrderWithBrowser(account, orderId, reasonCode),
        SHOPEE_ORDER_CANCEL_BROWSER_TIMEOUT,
        'Lấy token/hủy đơn Shopee'
    ).catch(error => ({
        success: false,
        status: error.code === 'ACTION_TIMEOUT' ? 504 : 500,
        data: {
            error: error.code || 'browser_cancel_failed',
            error_msg: error.message || 'Không tự lấy token Shopee được'
        },
        error: error.message || 'Không tự lấy token Shopee được'
    }));
    if (browserResult.success) return browserResult;
    lastResult = browserResult;

    const shouldRetryDirect = browserResult.hydrated || isShopeeOrderCancelRetryableResult(browserResult);
    if (shouldRetryDirect) {
        const directRetry = await runDirectCancel();
        if (directRetry?.success) return directRetry;
        if (directRetry) lastResult = directRetry;
    }

    return {
        success: false,
        status: lastResult?.status || 502,
        data: lastResult?.data || {},
        error: lastResult?.error || shopeeApiError(lastResult?.data || {}, lastResult?.status || 502, 'Shopee từ chối hủy đơn')
    };
}

function markSavedOrderCancelled(account, orderId, reasonText) {
    const normalizedOrderId = normalizeOrderId(orderId);
    let updatedOrder = null;
    const cancelledAt = new Date().toISOString();
    account.ordersSummary = (Array.isArray(account.ordersSummary) ? account.ordersSummary : []).map(order => {
        if (normalizeOrderId(order?.order_id) !== normalizedOrderId) return order;
        updatedOrder = {
            ...order,
            status_text: 'Đã hủy',
            status_group: 'cancelled',
            shipping_status: 'Đơn đã hủy',
            shipping_updated_at: cancelledAt,
            shipping_lookup_error: '',
            cancel_reason_text: reasonText,
            cancelled_at: cancelledAt
        };
        return updatedOrder;
    });
    return updatedOrder;
}

function shouldBulkRefreshAccount(account) {
    const orders = Array.isArray(account.ordersSummary) ? account.ordersSummary : [];
    if (!orders.length) return true;
    if (orders.some(order => {
        const carrier = detectTrackingCarrier(order?.tracking_no, order?.shipping_carrier);
        return carrier && (!order?.shipping_status || !order?.shipping_source);
    })) return true;
    return orders.some(order => !isFinalSavedOrder(order));
}

function cleanDedupeValue(value) {
    const text = String(value || '').trim();
    if (!text || /^chưa có/i.test(text) || text === '-') return '';
    return text.toLowerCase();
}

function getAccountDedupeKeys(account) {
    const keys = [];
    const info = account.accountInfo || {};
    const username = cleanDedupeValue(account.username || info.username || info.name || info.account?.username);
    const userId = cleanDedupeValue(info.userid || info.user_id || info.account_id || info.account?.userid);
    const spcSt = cleanDedupeValue(getCookieValue(account.cookie, 'SPC_ST'));
    const spcF = cleanDedupeValue(getCookieValue(account.cookie, 'SPC_F'));

    if (userId) keys.push(`uid:${userId}`);
    if (username) keys.push(`user:${username}`);
    if (spcSt) keys.push(`spc_st:${spcSt}`);
    if (spcF) keys.push(`spc_f:${spcF}`);
    return keys;
}

function getPrimaryAccountDedupeKey(account) {
    return getAccountDedupeKeys(account)[0] || `id:${String(account._id)}`;
}

function getOrderDedupeKey(order) {
    const orderId = normalizeOrderId(order?.order_id);
    const trackingNo = cleanDedupeValue(order?.tracking_no);
    if (orderId) return `order:${orderId}`;
    if (trackingNo && !trackingNo.includes('chưa có')) return `tracking:${trackingNo}`;
    return '';
}

function accountDedupeScore(account) {
    const orders = Array.isArray(account.ordersSummary) ? account.ordersSummary.length : 0;
    const hasLive = account.status === 'Live' ? 5000 : 0;
    const hasSpcStScore = hasSpcSt(account.cookie) ? 1200 : 0;
    const hasUsernameScore = cleanDedupeValue(account.username || account.accountInfo?.username) ? 800 : 0;
    const hasAccountInfoScore = account.accountInfo && Object.keys(account.accountInfo).length ? 300 : 0;
    const checkedTime = account.lastChecked ? new Date(account.lastChecked).getTime() / 100000000 : 0;
    return hasLive + hasSpcStScore + hasUsernameScore + hasAccountInfoScore + orders * 100 + checkedTime;
}

function chooseBestAccount(accounts) {
    return [...accounts].sort((a, b) => accountDedupeScore(b) - accountDedupeScore(a))[0];
}

function dedupeOrderList(orders = []) {
    const seen = new Set();
    const output = [];
    let removed = 0;

    for (const order of orders || []) {
        const key = getOrderDedupeKey(order);
        if (key && seen.has(key)) {
            removed++;
            continue;
        }
        if (key) seen.add(key);
        output.push(order);
    }

    return { orders: output, removed };
}

function mergeAccountFields(keeper, duplicateAccounts) {
    const best = chooseBestAccount([keeper, ...duplicateAccounts]);
    const fields = ['rawInput', 'username', 'phoneHint', 'loginMethod', 'accountInfo', 'cookie', 'proxy', 'proxySource', 'proxyAssignedAt', 'status', 'lastChecked'];

    for (const field of fields) {
        if (best[field] !== undefined && best[field] !== null && best[field] !== '') {
            keeper[field] = best[field];
        }
    }

    if (!keeper.telegramUser && best.telegramUser) keeper.telegramUser = best.telegramUser;
}

function buildAccountDuplicateGroups(accounts) {
    const groups = [];
    const keyToGroup = new Map();

    for (const account of accounts) {
        const keys = getAccountDedupeKeys(account);
        if (!keys.length) continue;

        const matchedGroups = [...new Set(keys.map(key => keyToGroup.get(key)).filter(Boolean))];
        let group = matchedGroups[0];

        if (!group) {
            group = [];
            groups.push(group);
        } else if (matchedGroups.length > 1) {
            for (const extraGroup of matchedGroups.slice(1)) {
                if (extraGroup === group) continue;
                for (const extraAccount of extraGroup) {
                    if (!group.includes(extraAccount)) group.push(extraAccount);
                    getAccountDedupeKeys(extraAccount).forEach(key => keyToGroup.set(key, group));
                }
                const index = groups.indexOf(extraGroup);
                if (index >= 0) groups.splice(index, 1);
            }
        }

        if (!group.includes(account)) group.push(account);
        keys.forEach(key => keyToGroup.set(key, group));
    }

    return groups.filter(group => group.length > 1);
}

async function dedupeOrdersAcrossAccounts(accounts) {
    const seenOrders = new Set();
    let removedOrders = 0;

    const rankedAccounts = [...accounts].sort((a, b) => accountDedupeScore(b) - accountDedupeScore(a));
    for (const account of rankedAccounts) {
        const originalOrders = account.ordersSummary || [];
        const keptOrders = [];

        for (const order of originalOrders) {
            const key = getOrderDedupeKey(order);
            if (key && seenOrders.has(key)) {
                removedOrders++;
                continue;
            }
            if (key) seenOrders.add(key);
            keptOrders.push(order);
        }

        if (keptOrders.length !== originalOrders.length) {
            account.ordersSummary = keptOrders;
            await account.save();
        }
    }

    return removedOrders;
}

async function dedupeTelegramDataNow(telegramId) {
    if (mongoose.connection.readyState !== 1) {
        return { removedAccounts: 0, removedOrders: 0 };
    }
    const scopedTelegramId = String(telegramId || '').trim();
    if (!scopedTelegramId) return { removedAccounts: 0, removedOrders: 0 };

    let accounts = await Account.find({ telegramId: scopedTelegramId }).sort({ lastChecked: -1, _id: -1 });
    let removedAccounts = 0;
    let removedOrders = 0;

    for (const account of accounts) {
        const result = dedupeOrderList(account.ordersSummary || []);
        if (result.removed) {
            account.ordersSummary = result.orders;
            account.lastChecked = account.lastChecked || new Date();
            await account.save();
            removedOrders += result.removed;
        }
    }

    for (const group of buildAccountDuplicateGroups(accounts)) {
        const keeper = chooseBestAccount(group);
        const duplicates = group.filter(account => String(account._id) !== String(keeper._id));
        const mergedOrders = [];
        group.forEach(account => mergedOrders.push(...(account.ordersSummary || [])));
        const beforeOrderCount = mergedOrders.length;
        const deduped = dedupeOrderList(mergedOrders);

        mergeAccountFields(keeper, duplicates);
        keeper.ordersSummary = deduped.orders;
        keeper.lastChecked = keeper.lastChecked || new Date();
        await keeper.save();

        await Account.deleteMany({ _id: { $in: duplicates.map(account => account._id) }, telegramId: scopedTelegramId });
        removedAccounts += duplicates.length;
        removedOrders += Math.max(0, beforeOrderCount - deduped.orders.length);
    }

    accounts = await Account.find({ telegramId: scopedTelegramId }).sort({ lastChecked: -1, _id: -1 });
    removedOrders += await dedupeOrdersAcrossAccounts(accounts);

    return { removedAccounts, removedOrders };
}

async function dedupeTelegramData(telegramId) {
    const scopedTelegramId = String(telegramId || '').trim();
    if (!scopedTelegramId) return { removedAccounts: 0, removedOrders: 0 };
    if (dedupeInFlight.has(scopedTelegramId)) return dedupeInFlight.get(scopedTelegramId);

    const task = dedupeTelegramDataNow(scopedTelegramId)
        .catch(error => {
            console.error('dedupeTelegramData error:', error.message || error);
            return { removedAccounts: 0, removedOrders: 0, error: error.message || String(error) };
        })
        .finally(() => dedupeInFlight.delete(scopedTelegramId));
    dedupeInFlight.set(scopedTelegramId, task);
    return task;
}

function startDeduplicationWorker() {
    if (dedupeWorkerStarted) return;
    dedupeWorkerStarted = true;
    if (mongoose.connection.readyState !== 1) return;

    const run = async () => {
        try {
            const telegramIds = await Account.distinct('telegramId', { telegramId: { $exists: true, $ne: '' } });
            for (const telegramId of telegramIds) {
                await dedupeTelegramData(telegramId);
            }
        } catch (error) {
            console.error('dedupe worker error:', error.message || error);
        }
    };

    setTimeout(run, 15000).unref?.();
    setInterval(run, 60000).unref?.();
}

// ================= ĐĂNG NHẬP TELEGRAM =================
app.get('/api/auth/config', async (req, res) => {
    res.set('Cache-Control', 'no-store');
    res.json({
        ...await getTelegramBotConfig(),
        localLoginReady: ALLOW_LOCAL_TELEGRAM_LOGIN
    });
});

app.get('/api/auth/me', async (req, res) => {
    const telegramUser = await getTelegramUserFromRequest(req);
    if (!telegramUser) {
        return res.status(401).json({ success: false, error: 'Chưa đăng nhập Telegram' });
    }

    await refreshTelegramUserProfile(telegramUser);
    res.json({ success: true, user: sanitizeTelegramUser(telegramUser) });
});

app.post('/api/auth/telegram', async (req, res) => {
    const verification = verifyTelegramPayload(req.body || {});
    if (!verification.ok) {
        return res.status(401).json({ success: false, error: verification.error || 'Không xác thực được Telegram' });
    }

    const payload = verification.payload;
    const sessionToken = createSessionToken();
    const profileUpdate = {
        telegramId: String(payload.id),
        username: payload.username || '',
        firstName: payload.first_name || '',
        lastName: payload.last_name || '',
        verified: Boolean(verification.verified),
        sessionCreatedAt: new Date(),
        lastSeen: new Date()
    };
    if (payload.photo_url) profileUpdate.photoUrl = payload.photo_url;

    const telegramUser = await TelegramUser.findOneAndUpdate(
        { telegramId: String(payload.id) },
        {
            $set: profileUpdate,
            $setOnInsert: { createdAt: new Date() }
        },
        { upsert: true, new: true }
    );
    await createTelegramSession(telegramUser.telegramId, sessionToken, req);
    await refreshTelegramUserProfile(telegramUser, { force: true });

    res.json({
        success: true,
        token: sessionToken,
        user: sanitizeTelegramUser(telegramUser)
    });
});

app.post('/api/auth/telegram/qr/create', async (req, res) => {
    const botConfig = await getTelegramBotConfig();
    if (botConfig.botConfigError) {
        return res.status(400).json({
            success: false,
            error: botConfig.botConfigError
        });
    }

    const code = createTelegramLoginCode();
    const deepLink = `https://t.me/${botConfig.botUsername}?start=login_${code}`;
    const qrImage = `https://api.qrserver.com/v1/create-qr-code/?size=280x280&margin=12&data=${encodeURIComponent(deepLink)}`;

    await new TelegramLoginCode({
        code,
        status: 'pending',
        expiresAt: new Date(Date.now() + 5 * 60 * 1000)
    }).save();

    res.json({
        success: true,
        code,
        deepLink,
        qrImage,
        expiresIn: 300
    });
});

app.get('/api/auth/telegram/qr/status/:code', async (req, res) => {
    const code = String(req.params.code || '').trim().toUpperCase();
    if (!code) return res.status(400).json({ success: false, error: 'Thiếu mã QR' });

    try {
        await syncTelegramBotUpdates();
    } catch (error) {
        return res.status(500).json({ success: false, error: error.message || 'Không đọc được Telegram Bot API' });
    }

    const loginCode = await TelegramLoginCode.findOne({ code });
    if (!loginCode) return res.status(404).json({ success: false, error: 'Mã QR không tồn tại' });
    if (loginCode.expiresAt && loginCode.expiresAt <= new Date() && loginCode.status === 'pending') {
        loginCode.status = 'expired';
        await loginCode.save();
    }

    if (loginCode.status === 'confirmed' && loginCode.sessionToken) {
        const telegramUser = await TelegramUser.findOne({ telegramId: loginCode.telegramId });
        if (telegramUser) await refreshTelegramUserProfile(telegramUser);
        return res.json({
            success: true,
            status: 'confirmed',
            token: loginCode.sessionToken,
            user: sanitizeTelegramUser(telegramUser || {
                telegramId: loginCode.telegramId,
                username: loginCode.username,
                firstName: loginCode.firstName,
                lastName: loginCode.lastName,
                verified: true
            })
        });
    }

    res.json({ success: true, status: loginCode.status || 'pending' });
});

app.post('/api/auth/logout', requireTelegramUser, async (req, res) => {
    const tokenHash = req.telegramUser.$locals.telegramSessionTokenHash || '';
    await Promise.all([
        tokenHash ? TelegramSession.deleteOne({ tokenHash }) : Promise.resolve(),
        TelegramUser.updateOne({ _id: req.telegramUser._id }, { $set: { lastSeen: new Date() } }),
        tokenHash
            ? TelegramUser.updateOne({ _id: req.telegramUser._id, sessionTokenHash: tokenHash }, { $unset: { sessionTokenHash: '' } })
            : Promise.resolve()
    ]);
    res.json({ success: true });
});

// ================= QUẢN LÝ TÀI KHOẢN =================
app.get('/api/accounts', requireTelegramUser, async (req, res) => {
    await dedupeTelegramData(req.telegramUser.telegramId);
    const accounts = await Account.find({ telegramId: req.telegramUser.telegramId }).sort({ _id: -1 });
    res.json(await enrichAccountsForResponse(accounts));
});

app.get('/api/orders', requireTelegramUser, async (req, res) => {
    await dedupeTelegramData(req.telegramUser.telegramId);
    const accounts = await Account.find({ telegramId: req.telegramUser.telegramId }).sort({ _id: -1 });
    const enrichedAccounts = await enrichAccountsForResponse(accounts);
    res.json(flattenOrderRows(enrichedAccounts));
});

app.post('/api/orders/cancel', requireTelegramUser, async (req, res) => {
    try {
        const accountId = String(req.body.accountId || req.body.account_id || '').trim();
        const orderId = normalizeOrderId(req.body.orderId || req.body.order_id);
        const reasonCode = normalizeCancelReasonCode(req.body.cancel_reason_code || req.body.cancel_reason_id || req.body.reasonCode || req.body.reasonId);
        const reasonText = normalizeCancelReasonText(req.body.cancel_reason_text || req.body.reasonText);
        const szDeviceFingerprint = cleanDisplayString(req.body.sz_device_fingerprint || req.body.szDeviceFingerprint || '');

        if (!mongoose.Types.ObjectId.isValid(accountId)) {
            return res.status(400).json({ success: false, error: 'Tài khoản không hợp lệ' });
        }
        if (!orderId) {
            return res.status(400).json({ success: false, error: 'Thiếu mã đơn hàng cần hủy' });
        }

        const account = await Account.findOne({ _id: accountId, telegramId: req.telegramUser.telegramId });
        if (!account) {
            return res.status(404).json({ success: false, error: 'Không tìm thấy tài khoản của Telegram này' });
        }

        const order = findOrderInAccount(account, orderId);
        if (!order) {
            return res.status(404).json({ success: false, error: 'Không tìm thấy đơn trong tài khoản này' });
        }
        if (isFinalSavedOrder(order)) {
            return res.status(400).json({ success: false, error: 'Đơn đã hoàn tất hoặc đã hủy, không thể hủy lại' });
        }

        const cancelResult = await promiseWithTimeout(
            cancelShopeeOrder(account, orderId, reasonCode, reasonText, szDeviceFingerprint),
            SHOPEE_ORDER_CANCEL_TOTAL_TIMEOUT,
            'Hủy đơn Shopee'
        ).catch(error => ({
            success: false,
            status: error.code === 'ACTION_TIMEOUT' ? 504 : 500,
            data: {
                error: error.code || 'cancel_failed',
                error_msg: error.message || 'Hủy đơn thất bại'
            },
            error: error.message || 'Hủy đơn thất bại'
        }));
        if (!cancelResult.success) {
            return res.status(cancelResult.status >= 400 && cancelResult.status < 600 ? cancelResult.status : 502).json({
                success: false,
                error: cancelResult.error || 'Không hủy được đơn hàng',
                shopeeStatus: cancelResult.status || 0,
                shopeeErrorCode: shopeeErrorCode(cancelResult.data || {})
            });
        }

        const updatedOrder = markSavedOrderCancelled(account, orderId, reasonText);
        account.status = 'Live';
        account.lastChecked = new Date();
        await account.save();

        res.json({
            success: true,
            message: `Đã hủy đơn #${orderId}`,
            order: updatedOrder,
            shopeeStatus: cancelResult.status,
            shopeeData: cancelResult.data || {}
        });
    } catch (error) {
        res.status(500).json({ success: false, error: error.message || 'Lỗi hủy đơn hàng' });
    }
});

app.post('/api/accounts', requireTelegramUser, async (req, res) => {
    try {
        const { rawData = '', proxy, proxyType } = req.body;
        const lines = rawData.split('\n').map(l => l.trim()).filter(Boolean);
        const formattedProxy = formatProxy(proxy, proxyType);
        const syncedProxyAccounts = formattedProxy ? await syncProxyToAccountsWithOrders(formattedProxy, req.telegramUser.telegramId) : 0;

        let added = 0;
        let checked = 0;
        const accounts = [];
        const errors = [];

        for (let index = 0; index < lines.length; index += 1) {
            const line = lines[index];
            const { username, password, phoneHint, cookie } = parseAccountLine(line);
            const loginMethod = hasSpcSt(cookie) ? 'spc_st' : (username && password && hasSpcF(cookie) ? 'password' : 'manual');
            const parsed = { username, password, cookie };

            if (!canAttemptAccountCheck(parsed)) {
                errors.push({
                    line: index + 1,
                    username: username || 'Không rõ',
                    reason: getAccountRejectReason(null, parsed)
                });
                continue;
            }
            const accountProxy = formattedProxy
                ? { formattedProxy, proxySource: 'manual' }
                : await resolveActionProxy('', proxyType || 'http');

            const acc = new Account({
                telegramId: req.telegramUser.telegramId,
                telegramUser: sanitizeTelegramUser(req.telegramUser, { includePhoto: false }),
                rawInput: line,
                username,
                phoneHint,
                cookie,
                proxy: accountProxy.formattedProxy,
                proxySource: accountProxy.proxySource || '',
                proxyAssignedAt: accountProxy.formattedProxy ? new Date() : undefined,
                loginMethod
            });

            try {
                await refreshAccountOrders(acc);
            } catch (error) {
                acc.status = error.message || 'Lỗi check đơn';
            }

            if (!isAccountReadyForDashboard(acc)) {
                await Account.deleteOne({ _id: acc._id, telegramId: req.telegramUser.telegramId }).catch(() => {});
                errors.push({
                    line: index + 1,
                    username: acc.username || username || 'Không rõ',
                    reason: getAccountRejectReason(acc, parsed)
                });
                continue;
            }

            added++;
            checked++;
            accounts.push(acc);
        }

        const dedupe = await dedupeTelegramData(req.telegramUser.telegramId);
        const remainingAddedAccounts = await Account.find({
            _id: { $in: accounts.map(account => account._id) },
            telegramId: req.telegramUser.telegramId
        }).sort({ _id: -1 });

        res.json({
            success: true,
            message: `Đã thêm ${added} tài khoản`,
            added,
            checked,
            failed: errors.length,
            errors,
            syncedProxyAccounts,
            dedupe,
            accounts: remainingAddedAccounts
        });
    } catch (error) {
        res.status(500).json({ success: false, error: error.message || 'Lỗi thêm tài khoản' });
    }
});

app.post('/api/accounts/delete', requireTelegramUser, async (req, res) => {
    await Account.deleteMany({ _id: { $in: req.body.ids }, telegramId: req.telegramUser.telegramId });
    res.json({ success: true });
});

app.post('/api/proxy/sync', requireTelegramUser, async (req, res) => {
    const { proxy, type } = req.body;
    if (!proxy) return res.status(400).json({ success: false, error: 'Vui lòng nhập Proxy' });

    const formattedProxy = formatProxy(proxy, type);
    const syncedProxyAccounts = await syncProxyToAccountsWithOrders(formattedProxy, req.telegramUser.telegramId);
    res.json({ success: true, formattedProxy, syncedProxyAccounts });
});

app.post('/api/proxy/clear', requireTelegramUser, async (req, res) => {
    try {
        const result = await Account.updateMany(
            {
                telegramId: req.telegramUser.telegramId,
                proxy: { $exists: true, $ne: '' }
            },
            { $unset: { proxy: '', proxySource: '', proxyAssignedAt: '' } }
        );
        res.json({
            success: true,
            clearedProxyAccounts: Number(result.modifiedCount || 0)
        });
    } catch (error) {
        res.status(500).json({ success: false, error: error.message || 'Lỗi xóa proxy' });
    }
});

app.post('/api/proxy/system/import', requireTelegramUser, async (_req, res) => {
    try {
        const result = await importSystemProxiesFromFile({ force: true });
        const totalActive = await SystemProxy.countDocuments({ isActive: true });
        const total = await SystemProxy.countDocuments({});
        res.json({
            success: true,
            imported: result.imported || 0,
            parsed: result.total || 0,
            total,
            totalActive,
            file: result.filePath || '',
            skipped: Boolean(result.skipped),
            reason: result.reason || '',
            error: result.error || ''
        });
    } catch (error) {
        res.status(500).json({ success: false, error: error.message || 'Lỗi import proxy hệ thống' });
    }
});

app.get('/api/proxy/system/stats', requireTelegramUser, async (_req, res) => {
    try {
        await ensureSystemProxiesImported();
        const [total, active, lastUsed] = await Promise.all([
            SystemProxy.countDocuments({}),
            SystemProxy.countDocuments({ isActive: true }),
            SystemProxy.findOne({ isActive: true }).sort({ lastUsedAt: -1 }).select('host port protocol lastUsedAt useCount sourceId').lean()
        ]);
        res.json({
            success: true,
            total,
            active,
            importState: {
                done: systemProxyImportState.done,
                file: systemProxyImportState.filePath || '',
                parsed: systemProxyImportState.total || 0,
                imported: systemProxyImportState.imported || 0,
                error: systemProxyImportState.error || ''
            },
            lastUsed: lastUsed ? {
                id: String(lastUsed._id),
                sourceId: lastUsed.sourceId || '',
                protocol: lastUsed.protocol || '',
                host: lastUsed.host || '',
                port: lastUsed.port || '',
                lastUsedAt: lastUsed.lastUsedAt || null,
                useCount: lastUsed.useCount || 0
            } : null
        });
    } catch (error) {
        res.status(500).json({ success: false, error: error.message || 'Lỗi đọc proxy hệ thống' });
    }
});

app.post('/api/proxy/test', async (req, res) => {
    const { proxy, type } = req.body;
    if (!proxy) return res.json({ success: false, error: 'Vui lòng nhập Proxy' });

    const formattedProxy = formatProxy(proxy, type);
    const agent = getProxyAgent(formattedProxy);
    if (!agent) return res.json({ success: false, error: 'Định dạng proxy không hợp lệ' });

    try {
        const startTime = Date.now();
        const response = await axios.get('http://ip-api.com/json/', {
            httpAgent: agent,
            httpsAgent: agent,
            proxy: false,
            timeout: 10000
        });

        if (response.data && response.data.status === 'success') {
            res.json({
                success: true,
                formattedProxy,
                data: {
                    ip: response.data.query,
                    country: response.data.country,
                    city: response.data.city,
                    isp: response.data.isp,
                    ping: Date.now() - startTime
                }
            });
        } else {
            res.json({ success: false, error: 'Proxy không phản hồi' });
        }
    } catch (error) {
        res.json({ success: false, error: error.response?.status === 403 ? 'Proxy sai User/Pass' : 'Proxy Timeout/Die' });
    }
});

// ================= PROXY THEO TÀI KHOẢN =================

// Gán proxy riêng cho 1 account (tĩnh hoặc xoay)
app.post('/api/proxy/account/:id/set', requireTelegramUser, async (req, res) => {
    try {
        const { proxy, type = 'http', mode = 'static' } = req.body;
        if (!proxy) return res.status(400).json({ success: false, error: 'Vui lòng nhập proxy' });

        const account = await Account.findOne({ _id: req.params.id, telegramId: req.telegramUser.telegramId });
        if (!account) return res.status(404).json({ success: false, error: 'Không tìm thấy tài khoản' });

        const formattedProxy = formatProxy(proxy, type);
        if (!formattedProxy) return res.status(400).json({ success: false, error: 'Định dạng proxy không hợp lệ' });

        // Kiểm tra IP proxy trước khi gán
        const agent = getProxyAgent(formattedProxy);
        const startTime = Date.now();
        let ipData = {};
        try {
            const r = await axios.get('http://ip-api.com/json/', {
                httpAgent: agent, httpsAgent: agent, proxy: false, timeout: 10000
            });
            if (r.data && r.data.status === 'success') {
                ipData = { ip: r.data.query, country: r.data.country, city: r.data.city, isp: r.data.isp, ping: Date.now() - startTime };
            }
        } catch (_e) {
            return res.status(400).json({ success: false, error: 'Proxy không phản hồi hoặc timeout' });
        }

        // Kiểm tra proxy tĩnh không dùng chung với account khác
        if (mode === 'static' && ipData.ip) {
            const conflicting = await Account.findOne({
                _id: { $ne: account._id },
                telegramId: req.telegramUser.telegramId,
                proxyPublicIp: ipData.ip
            });
            if (conflicting) {
                return res.status(409).json({
                    success: false,
                    error: `IP ${ipData.ip} đang được dùng bởi tài khoản ${conflicting.username || conflicting._id}. Mỗi proxy tĩnh chỉ dùng cho 1 tài khoản.`
                });
            }
        }

        const oldProxy = account.proxy || '';
        const requiresRelogin = Boolean(oldProxy && oldProxy !== formattedProxy && account.status === 'Live');

        account.proxy = formattedProxy;
        account.proxySource = mode === 'rotating' ? 'rotating' : 'static';
        account.proxyAssignedAt = new Date();
        account.proxyPublicIp = ipData.ip || '';
        account.proxyStatus = 'live';
        account.proxyLatencyMs = ipData.ping || 0;
        account.proxyRequiresRelogin = requiresRelogin;
        await account.save();

        res.json({ success: true, username: account.username, requiresRelogin, data: ipData });
    } catch (error) {
        res.status(500).json({ success: false, error: error.message });
    }
});

// Gỡ proxy khỏi 1 account
app.post('/api/proxy/account/:id/clear', requireTelegramUser, async (req, res) => {
    try {
        const account = await Account.findOne({ _id: req.params.id, telegramId: req.telegramUser.telegramId });
        if (!account) return res.status(404).json({ success: false, error: 'Không tìm thấy tài khoản' });

        account.proxy = '';
        account.proxySource = '';
        account.proxyPublicIp = '';
        account.proxyStatus = '';
        account.proxyLatencyMs = 0;
        account.proxyAssignedAt = null;
        account.proxyRequiresRelogin = false;
        await account.save();

        res.json({ success: true });
    } catch (error) {
        res.status(500).json({ success: false, error: error.message });
    }
});

// Test proxy hiện tại của 1 account
app.post('/api/proxy/account/:id/test', requireTelegramUser, async (req, res) => {
    try {
        const account = await Account.findOne({ _id: req.params.id, telegramId: req.telegramUser.telegramId });
        if (!account) return res.status(404).json({ success: false, error: 'Không tìm thấy tài khoản' });
        if (!account.proxy) return res.status(400).json({ success: false, error: 'Tài khoản này chưa có proxy' });

        const agent = getProxyAgent(account.proxy);
        const startTime = Date.now();
        const r = await axios.get('http://ip-api.com/json/', {
            httpAgent: agent, httpsAgent: agent, proxy: false, timeout: 10000
        });

        if (r.data && r.data.status === 'success') {
            const ipData = { ip: r.data.query, country: r.data.country, city: r.data.city, isp: r.data.isp, ping: Date.now() - startTime };
            account.proxyPublicIp = ipData.ip;
            account.proxyStatus = 'live';
            account.proxyLatencyMs = ipData.ping;
            await account.save();
            return res.json({ success: true, data: ipData });
        }
        account.proxyStatus = 'error';
        await account.save();
        res.json({ success: false, error: 'Proxy không phản hồi' });
    } catch (error) {
        try {
            const acc = await Account.findOne({ _id: req.params.id });
            if (acc) { acc.proxyStatus = 'error'; await acc.save(); }
        } catch (_) {}
        res.json({ success: false, error: 'Proxy Timeout/Die' });
    }
});

// Xoay proxy (proxy xoay hoặc system proxy)
app.post('/api/proxy/account/:id/rotate', requireTelegramUser, async (req, res) => {
    try {
        const account = await Account.findOne({ _id: req.params.id, telegramId: req.telegramUser.telegramId });
        if (!account) return res.status(404).json({ success: false, error: 'Không tìm thấy tài khoản' });
        if (!['system', 'rotating'].includes(account.proxySource)) {
            return res.status(400).json({ success: false, error: 'Tài khoản này dùng proxy tĩnh, không thể xoay' });
        }

        if (account.proxySource === 'system') {
            const systemProxy = await acquireSystemProxy({ excludeProxy: account.proxy });
            if (!systemProxy || !systemProxy.formattedProxy) {
                return res.status(503).json({ success: false, error: 'Không còn proxy dự phòng trong kho' });
            }
            account.proxy = systemProxy.formattedProxy;
            account.proxyAssignedAt = new Date();
        }

        const agent = getProxyAgent(account.proxy);
        const startTime = Date.now();
        try {
            const r = await axios.get('http://ip-api.com/json/', {
                httpAgent: agent, httpsAgent: agent, proxy: false, timeout: 10000
            });
            if (r.data && r.data.status === 'success') {
                account.proxyPublicIp = r.data.query;
                account.proxyStatus = 'live';
                account.proxyLatencyMs = Date.now() - startTime;
                account.proxyRequiresRelogin = true;
                await account.save();
                return res.json({ success: true, data: { ip: r.data.query, country: r.data.country, ping: account.proxyLatencyMs } });
            }
        } catch (_e) {}

        account.proxyStatus = 'error';
        await account.save();
        res.json({ success: false, error: 'Proxy mới không phản hồi' });
    } catch (error) {
        res.status(500).json({ success: false, error: error.message });
    }
});

app.get('/api/shopee/account/check', optionalTelegramScope, handleShopeeAccountCheckApi);
app.post('/api/shopee/account/check', optionalTelegramScope, handleShopeeAccountCheckApi);
app.post('/api/shopee/phone/check', optionalTelegramScope, handleShopeeAccountCheckApi);
app.post('/api/shopee/check-phone', optionalTelegramScope, handleShopeeAccountCheckApi);
app.post('/api/shopee/email/add', handleShopeeMailAdditionApi);
app.post('/api/shopee/email/add/bulk', handleShopeeMailAdditionApi);
app.post('/api/shopee/address/add', handleShopeeAddressAddApi);
app.post('/api/shopee/cart/add', handleShopeeCartAddApi);
app.post('/api/graph', handleMailReaderApi);
app.post('/api/oauth2', handleMailReaderApi);

// ================= CHECK LINK SẢN PHẨM SHOPEE =================
async function readShopeeProductResultCache(key, rawUrl, resolved, ids, bundleDealId) {
    const memoryCached = shopeeProductBrowserState.resultCache.get(key);
    if (memoryCached && Date.now() - memoryCached.cachedAt < SHOPEE_PRODUCT_CACHE_TTL) {
        return {
            ...memoryCached.result,
            rawUrl,
            resolved,
            detail: {
                ...memoryCached.result.detail,
                source: `${memoryCached.result.detail.source}_memory_cache`
            }
        };
    }
    if (memoryCached) shopeeProductBrowserState.resultCache.delete(key);

    try {
        const cached = await ShopeeProductResultCache.findOne({
            key,
            expiresAt: { $gt: new Date() }
        }).lean();
        if (!cached?.product) return null;
        const result = {
            ok: true,
            rawUrl,
            resolved,
            ids,
            bundleDealId,
            detail: { success: true, source: `${cached.detailSource || 'product'}_mongo_cache`, data: null },
            product: cached.product,
            candidate: cached.candidate || { source: 'product_mongo_cache' },
            attempts: [{ source: 'product_mongo_cache', success: true }]
        };
        shopeeProductBrowserState.resultCache.set(key, { cachedAt: Date.now(), result });
        return result;
    } catch (error) {
        return null;
    }
}

async function saveShopeeProductResultCache(key, result) {
    if (shopeeProductBrowserState.resultCache.size >= SHOPEE_PRODUCT_CACHE_MAX) {
        shopeeProductBrowserState.resultCache.delete(shopeeProductBrowserState.resultCache.keys().next().value);
    }
    shopeeProductBrowserState.resultCache.set(key, { cachedAt: Date.now(), result });
    try {
        await ShopeeProductResultCache.updateOne(
            { key },
            {
                $set: {
                    product: result.product,
                    detailSource: result.detail?.source || '',
                    candidate: {
                        source: result.candidate?.source || '',
                        accountId: result.candidate?.accountId || '',
                        username: result.candidate?.username || '',
                        formattedProxy: result.candidate?.formattedProxy || ''
                    },
                    updatedAt: new Date(),
                    expiresAt: new Date(Date.now() + SHOPEE_PRODUCT_CACHE_TTL)
                }
            },
            { upsert: true }
        );
    } catch (error) {}
}

async function inspectShopeeProductData(req, input) {
    const rawUrl = input.url || input.link || input.productUrl;
    const fallbackProxy = null;
    const bypassProductCache = parseBoolean(input.noCache ?? input.no_cache ?? input.refresh, false);

    if (!rawUrl) {
        return { ok: false, status: 400, body: { success: false, error: 'Thiếu link sản phẩm Shopee' } };
    }

    const rawUrlCacheKey = `url:${ensureUrlProtocol(rawUrl)}`;
    const rawUrlCached = shopeeProductBrowserState.resultCache.get(rawUrlCacheKey);
    if (!bypassProductCache && rawUrlCached && Date.now() - rawUrlCached.cachedAt < SHOPEE_PRODUCT_CACHE_TTL) {
        return {
            ...rawUrlCached.result,
            rawUrl,
            detail: {
                ...rawUrlCached.result.detail,
                source: `${rawUrlCached.result.detail.source}_url_cache`
            }
        };
    }
    if (rawUrlCached) shopeeProductBrowserState.resultCache.delete(rawUrlCacheKey);

    const agent = undefined;
    const resolved = await resolveShopeeProductLink(rawUrl);
    const ids = extractShopeeProductIds(`${resolved.finalUrl || ''} ${resolved.inputUrl || ''} ${rawUrl}`);
    const explicitBundleDealId = String(
        input.bundleDealId
        || input.bundle_deal_id
        || process.env.SHOPEE_PRODUCT_BUNDLE_DEAL_ID
        || ''
    ).trim();
    const bundleDealMatch = `${resolved.finalUrl || ''} ${rawUrl}`
        .match(/[?&](?:bundleDealId|bundle_deal_id)=(\d+)/i);
    const bundleDealId = /^\d+$/.test(explicitBundleDealId)
        ? explicitBundleDealId
        : String(bundleDealMatch?.[1] || '');

    if (!ids) {
        return {
            ok: false,
            status: 400,
            body: {
                success: false,
                error: 'Không tách được shopid/itemid từ link này',
                resolved
            }
        };
    }

    const resultCacheKey = `${ids.shopId}:${ids.itemId}:${bundleDealId}`;
    if (!bypassProductCache) {
        const cachedResult = await readShopeeProductResultCache(resultCacheKey, rawUrl, resolved, ids, bundleDealId);
        if (cachedResult) {
            shopeeProductBrowserState.resultCache.set(rawUrlCacheKey, {
                cachedAt: Date.now(),
                result: cachedResult
            });
            return cachedResult;
        }
    }

    const candidates = await buildShopeeProductCandidates(req, input, fallbackProxy);
    const attempts = [];

    if (!candidates.length) {
        return {
            ok: false,
            status: 403,
            body: {
                success: false,
                error: 'Chưa có session phân loại chính trong MongoDB.',
                resolved,
                shop_id: ids.shopId,
                item_id: ids.itemId,
                product_url: `https://shopee.vn/product/${ids.shopId}/${ids.itemId}`,
                attempts: []
            }
        };
    }

    for (const candidate of candidates) {
        const detail = await fetchShopeeProductDetail({
            shopId: ids.shopId,
            itemId: ids.itemId,
            bundleDealId,
            forceRefresh: bypassProductCache,
            cookie: candidate.cookie,
            agent: undefined,
            proxyUrl: '',
            referer: resolved.finalUrl || `https://shopee.vn/product/${ids.shopId}/${ids.itemId}`
        });

        if (detail.success) {
            await markProductSessionOk(candidate);
            const product = normalizeShopeeProductDetail(detail.data, ids);
            attempts.push(summarizeProductCandidate(candidate, detail));
            const successResult = {
                ok: true,
                rawUrl,
                resolved,
                ids,
                bundleDealId,
                detail,
                product,
                candidate,
                attempts
            };
            await saveShopeeProductResultCache(resultCacheKey, successResult);
            shopeeProductBrowserState.resultCache.set(rawUrlCacheKey, {
                cachedAt: Date.now(),
                result: successResult
            });
            return successResult;
        }

        attempts.push(summarizeProductCandidate(candidate, detail));
    }

    const anyForbidden = attempts.some(item => /403|90309999|từ chối|cookie/i.test(item.error || ''));
    return {
        ok: false,
        status: anyForbidden ? 403 : 502,
        body: {
            success: false,
            error: 'Session phân loại chính không lấy được dữ liệu sản phẩm từ Shopee.',
            resolved,
            shop_id: ids.shopId,
            item_id: ids.itemId,
            product_url: `https://shopee.vn/product/${ids.shopId}/${ids.itemId}`,
            attempts
        }
    };
}

async function handleShopeeProductInspect(req, res) {
    try {
        if (req.method === 'POST' && collectShopeeUrlsFromApiRequest(req).length > 1) {
            return handleShopeeVariantsBulkApi(req, res);
        }
        const input = req.method === 'GET' ? req.query : req.body;
        const result = await inspectShopeeProductData(req, input);
        if (!result.ok) return res.status(result.status).json(result.body);

        return res.json({
            success: true,
            input_url: ensureUrlProtocol(result.rawUrl),
            final_url: result.resolved.finalUrl,
            product_url: result.product.product_url || `https://shopee.vn/product/${result.ids.shopId}/${result.ids.itemId}`,
            shop_id: result.ids.shopId,
            item_id: result.ids.itemId,
            bundle_deal_id: result.bundleDealId || '',
            source: result.detail.source,
            session: {
                source: result.candidate.source,
                account_id: result.candidate.accountId || '',
                username: result.candidate.username || '',
                proxy: maskServerProxy(result.candidate.formattedProxy || '')
            },
            attempts: result.attempts,
            product: result.product
        });
    } catch (error) {
        res.status(500).json({ success: false, error: error.message || 'Lỗi kiểm tra sản phẩm Shopee' });
    }
}

function buildVariantFallbackFromTiers(tiers) {
    const optionLists = (tiers || [])
        .map(tier => (tier.options || []).filter(Boolean))
        .filter(options => options.length);
    if (!optionLists.length) return [];

    let combinations = [[]];
    for (const options of optionLists) {
        combinations = combinations.flatMap(current => options.map(option => [...current, option]));
    }

    return combinations.slice(0, 500).map((options, index) => ({
        stt: index + 1,
        ten: options.join(' / ') || `Phân loại ${index + 1}`,
        lua_chon: options,
        model_id: ''
    }));
}

function buildShopeeVariantsApiResponse(result) {
    const product = result.product || {};
    const tiers = product.tier_variations || [];
    const modelVariants = (product.models || []).map((model, index) => {
        const options = Array.isArray(model.options) ? model.options.filter(Boolean) : [];
        return {
            stt: index + 1,
            ten: cleanDisplayString(model.name || options.join(' / ') || `Phân loại ${index + 1}`),
            lua_chon: options,
            model_id: model.model_id || '',
            gia: model.price ?? null,
            gia_truoc_giam: model.price_before_discount ?? null,
            ton_kho: model.stock ?? null,
            hinh_anh: model.image || '',
            ghi_chu_ton_kho: model.stock_note || ''
        };
    });
    const variants = modelVariants.length ? modelVariants : buildVariantFallbackFromTiers(tiers);

    return {
        ten_san_pham: product.name || '',
        link_san_pham: product.product_url || `https://shopee.vn/product/${result.ids.shopId}/${result.ids.itemId}`,
        gia_thap_nhat: product.price_min ?? null,
        gia_cao_nhat: product.price_max ?? null,
        gia_truoc_giam: product.price_before_discount ?? null,
        ton_kho: product.stock ?? null,
        ghi_chu_ton_kho: product.stock_note || '',
        hinh_anh_chinh: product.main_image || '',
        hinh_anh: product.images || [],
        tong_so_phan_loai: variants.length,
        phan_loai: variants,
        nhom_phan_loai: tiers.map((tier, index) => ({
            stt: index + 1,
            ten: tier.name || `Phân loại ${index + 1}`,
            lua_chon: (tier.options || []).map((option, optionIndex) => ({
                stt: optionIndex + 1,
                ten: option,
                hinh_anh: tier.option_images?.[optionIndex] || ''
            }))
        })),
        success: true,
        source: result.detail.source,
        input_url: ensureUrlProtocol(result.rawUrl),
        final_url: result.resolved.finalUrl || '',
        shop_id: result.ids.shopId,
        item_id: result.ids.itemId,
        bundle_deal_id: result.bundleDealId || ''
    };
}

function getShopeeUrlFromApiRequest(req) {
    const fromQuery = req.query.url || req.query.link || req.query.productUrl;
    const fromPath = req.params.productUrl || req.params[0] || '';
    return decodeUrlPiece(String(fromQuery || fromPath || '').replace(/^\/+/, '').trim());
}

function collectShopeeUrlsFromApiRequest(req) {
    const input = req.body || {};
    const values = [
        input.links,
        input.urls,
        input.products,
        input.text,
        input.url,
        input.link,
        input.productUrl
    ];
    const urls = [];
    const addValue = value => {
        if (Array.isArray(value)) {
            value.forEach(addValue);
            return;
        }
        if (value && typeof value === 'object') {
            addValue(value.url || value.link || value.productUrl);
            return;
        }
        const matches = String(value || '').match(/https?:\/\/[^\s,;]+/gi) || [];
        urls.push(...matches);
    };
    values.forEach(addValue);
    return [...new Set(urls
        .map(url => url.trim().replace(/[)\]}>.,;]+$/g, ''))
        .filter(url => /(shopee\.[a-z.]+|shp\.ee)/i.test(url)))];
}

async function handleShopeeVariantsBulkApi(req, res) {
    const urls = collectShopeeUrlsFromApiRequest(req);
    if (!urls.length) {
        return res.status(400).json({
            success: false,
            error: 'Thiếu danh sách link Shopee. Truyền {"links":["link1","link2"]}.'
        });
    }

    const results = [];
    for (let index = 0; index < urls.length; index += 1) {
        const url = urls[index];
        try {
            const result = await inspectShopeeProductData(req, {
                ...(req.body || {}),
                url,
                proxy: '',
                useProxy: false
            });
            results.push(result.ok
                ? {
                    stt: index + 1,
                    tong_link: urls.length,
                    link_goc: url,
                    ...buildShopeeVariantsApiResponse(result)
                }
                : {
                    stt: index + 1,
                    tong_link: urls.length,
                    link_goc: url,
                    ...result.body
                });
        } catch (error) {
            results.push({
                stt: index + 1,
                tong_link: urls.length,
                link_goc: url,
                success: false,
                error: error.message || 'Lỗi check sản phẩm'
            });
        }
    }

    res.set('Cache-Control', 'no-store');
    return res.json({
        success: results.some(item => item.success),
        tong_link: urls.length,
        thanh_cong: results.filter(item => item.success).length,
        ket_qua: results
    });
}

async function handleShopeeVariantsApi(req, res) {
    try {
        const rawUrl = getShopeeUrlFromApiRequest(req);
        if (!rawUrl) {
            return res.status(400).json({
                success: false,
                error: 'Thiếu link Shopee. Dùng /api/variants?url=<link> hoặc /api/<link-shopee>'
            });
        }
        if (!/(shopee\.[a-z.]+|shp\.ee)/i.test(rawUrl)) {
            return res.status(404).json({ success: false, error: 'Endpoint API không hợp lệ hoặc link không phải Shopee' });
        }

        const result = await inspectShopeeProductData(req, {
            ...req.query,
            url: rawUrl,
            proxy: req.query.proxy,
            type: req.query.type || req.query.proxyType
        });
        if (!result.ok) return res.status(result.status).json(result.body);

        res.set('Cache-Control', 'no-store');
        return res.json(buildShopeeVariantsApiResponse(result));
    } catch (error) {
        return res.status(500).json({ success: false, error: error.message || 'Lỗi lấy phân loại sản phẩm Shopee' });
    }
}

app.post('/api/product/sessions/reset', requireTelegramUser, async (req, res) => {
    try {
        const result = await Account.updateMany(
            { telegramId: req.telegramUser.telegramId },
            {
                $set: { productInspectDisabled: false },
                $unset: {
                    productInspectDisabledAt: '',
                    productInspectStatus: ''
                }
            }
        );
        res.json({ success: true, restored: result.modifiedCount || 0 });
    } catch (error) {
        res.status(500).json({ success: false, error: error.message || 'Không reset được session check sản phẩm' });
    }
});

app.get('/api/product/inspect', handleShopeeProductInspect);
app.post('/api/product/inspect', handleShopeeProductInspect);
app.get('/api/variants', handleShopeeVariantsApi);
app.post('/api/variants', handleShopeeVariantsBulkApi);
app.post('/api/variants/bulk', handleShopeeVariantsBulkApi);
app.post('/api/product/inspect/bulk', handleShopeeVariantsBulkApi);
app.get('/api/variants/*', handleShopeeVariantsApi);

// ================= CHECK ĐƠN HÀNG =================
app.post('/api/check/all', requireTelegramUser, async (req, res) => {
    try {
        await dedupeTelegramData(req.telegramUser.telegramId);
        const accounts = await Account.find({ telegramId: req.telegramUser.telegramId }).sort({ _id: -1 });
        const eligibleAccounts = accounts.filter(shouldBulkRefreshAccount);
        const skippedFinal = accounts.length - eligibleAccounts.length;
        const checkedIds = [];
        const errors = [];

        for (const account of eligibleAccounts) {
            try {
                await refreshAccountOrders(account);
                checkedIds.push(String(account._id));
            } catch (error) {
                errors.push({
                    id: String(account._id),
                    username: account.username || '',
                    error: error.message || 'Lỗi check đơn'
                });
            }
        }

        const dedupe = await dedupeTelegramData(req.telegramUser.telegramId);
        res.json({
            success: true,
            totalAccounts: accounts.length,
            checked: checkedIds.length,
            skippedFinal,
            errors,
            dedupe,
            checkedIds
        });
    } catch (error) {
        res.status(500).json({ success: false, error: error.message || 'Lỗi check toàn bộ đơn hàng' });
    }
});

app.post('/api/check/:id', requireTelegramUser, async (req, res) => {
    try {
        const acc = await Account.findOne({ _id: req.params.id, telegramId: req.telegramUser.telegramId });
        if (!acc) return res.status(404).json({ error: 'Không tìm thấy tài khoản' });

        const updatedAccount = await refreshAccountOrders(acc);
        await dedupeTelegramData(req.telegramUser.telegramId);
        const cleanedAccount = await Account.findOne({ _id: updatedAccount._id, telegramId: req.telegramUser.telegramId });
        res.json(cleanedAccount || { removed: true, reason: 'Tài khoản trùng đã được gộp/xóa' });
    } catch (error) {
        res.status(500).json({ error: error.message || 'Lỗi check đơn hàng' });
    }
});

// ================= GỌI SANG API QR PYTHON =================
app.post('/api/qr/create', async (req, res) => {
    try {
        const response = await axios.post(`${PYTHON_QR_API}/api/qr/create`, req.body);
        res.json(response.data);
    } catch (e) {
        res.status(500).json({ success: false, error: e.message });
    }
});

app.get('/api/qr/status/:sid', async (req, res) => {
    try {
        const response = await axios.get(`${PYTHON_QR_API}/api/qr/status/${req.params.sid}`);
        res.json(response.data);
    } catch (e) {
        res.status(500).json({ success: false, error: e.message });
    }
});

app.post('/api/qr/login/:sid', async (req, res) => {
    try {
        const response = await axios.post(`${PYTHON_QR_API}/api/qr/login/${req.params.sid}`);
        res.json(response.data);
    } catch (e) {
        res.status(500).json({ success: false, error: e.message });
    }
});

app.get('/api/*', handleShopeeVariantsApi);

app.get('*', (req, res) => {
    const staticDir = getStaticDir();
    const cleanPath = (req.path || '').replace(/^\/+/, '');
    const requestedFile = path.join(staticDir, cleanPath);
    if (cleanPath && fs.existsSync(requestedFile) && fs.statSync(requestedFile).isFile()) {
        return res.sendFile(requestedFile);
    }
    const indexFile = path.join(staticDir, 'index.html');
    if (fs.existsSync(indexFile)) {
        return res.sendFile(indexFile);
    }
    res.status(404).send('index.html not found');
});

if (require.main === module) {
    const port = Number(process.env.PORT || 3000);
    app.listen(port, () => {
        console.log(`TrackShopee webcheck running at http://localhost:${port}`);
        scheduleShopeeAccountBrowserWarmup();
    });
}

module.exports = app;
module.exports.mailAdditionParser = {
    cleanMailAdditionLine,
    extractMailAdditionEntriesFromText,
    parseShopeeMailAdditionEntry,
    normalizeShopeeMailAdditionEntries
};
module.exports.addressKit = {
    normalizeVietnamAddressWithAddressKit,
    getAddressKitLatestCommunes
};
module.exports.carrierTrackingKit = {
    proxyRotateEvery: CARRIER_TRACKING_PROXY_ROTATE_EVERY,
    detectTrackingCarrier,
    makeCarrierTrackingEvent,
    sortAndDedupeCarrierTrackingEvents,
    isMatchingSpxTrackingResponse,
    makeCarrierTrackingRequestConfig,
    isCarrierTrackingProxyError,
    fetchSpxTracking,
    fetchGhnTracking,
    enrichOrdersWithCarrierTracking
};
