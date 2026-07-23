"""
Motor-compatible MongoDB adapter over Supabase REST / PostgreSQL JSONB
Allows running MongoDB collection-based code against Supabase without modifying business logic.
"""

from __future__ import annotations

import asyncio
import copy
import json
import logging
import random
import re
import uuid
from datetime import datetime, timezone
from typing import Any, Dict, List, Optional, Tuple, Union

from supabase import create_client, Client

logger = logging.getLogger("supabase_adapter")

def serialize_mongo_doc(doc: Dict[str, Any]) -> Dict[str, Any]:
    """Helper to convert non-JSON serializable objects (like datetime, ObjectId) in dicts."""
    if not isinstance(doc, dict):
        return doc
    res = {}
    for k, v in doc.items():
        if isinstance(v, datetime):
            res[k] = v.isoformat()
        elif isinstance(v, dict):
            res[k] = serialize_mongo_doc(v)
        elif isinstance(v, list):
            res[k] = [serialize_mongo_doc(item) if isinstance(item, dict) else item for item in v]
        elif hasattr(v, "__str__") and type(v).__name__ == "ObjectId":
            res[k] = str(v)
        else:
            res[k] = v
    return res


class InsertOneResult:
    def __init__(self, inserted_id: Any):
        self.inserted_id = inserted_id


class InsertManyResult:
    def __init__(self, inserted_ids: List[Any]):
        self.inserted_ids = inserted_ids


class UpdateResult:
    def __init__(self, matched_count: int, modified_count: int, upserted_id: Any = None):
        self.matched_count = matched_count
        self.modified_count = modified_count
        self.upserted_id = upserted_id


class DeleteResult:
    def __init__(self, deleted_count: int):
        self.deleted_count = deleted_count


class AsyncSupabaseCursor:
    def __init__(self, collection: "AsyncSupabaseCollection", filter_dict: Dict[str, Any] = None,
                 sort: Any = None, limit: Optional[int] = None, skip: Optional[int] = None):
        self.collection = collection
        self.filter_dict = filter_dict or {}
        self.sort_spec = sort
        self._limit = limit
        self._skip = skip
        self._results: Optional[List[Dict[str, Any]]] = None

    def sort(self, key_or_list: Any, direction: Optional[int] = None) -> "AsyncSupabaseCursor":
        self.sort_spec = key_or_list
        return self

    def limit(self, limit: int) -> "AsyncSupabaseCursor":
        self._limit = limit
        return self

    def skip(self, skip: int) -> "AsyncSupabaseCursor":
        self._skip = skip
        return self

    async def _fetch(self) -> List[Dict[str, Any]]:
        if self._results is None:
            self._results = await self.collection._execute_find(
                self.filter_dict,
                sort=self.sort_spec,
                limit=self._limit,
                skip=self._skip
            )
        return self._results

    async def to_list(self, length: Optional[int] = None) -> List[Dict[str, Any]]:
        res = await self._fetch()
        if length is not None and length >= 0:
            return res[:length]
        return res

    def __aiter__(self):
        self._iter_index = 0
        return self

    async def __anext__(self) -> Dict[str, Any]:
        res = await self._fetch()
        if self._iter_index < len(res):
            item = res[self._iter_index]
            self._iter_index += 1
            return item
        raise StopAsyncIteration


class AsyncSupabaseCollection:
    # Map Mongo collection names to Supabase tables
    TABLE_MAPPINGS = {
        "products": "products",
        "orders": "orders",
        "users": "users",
        "settings": "settings",
        "spx_logs": "spx_logs",
        "groups": "groups",
        "processed_transactions": "processed_transactions",
        "accounts": "accounts",
        "address_catalog": "address_catalog",
        "system_proxies": "system_proxies",
        "shopee_sessions": "accounts",
    }

    def __init__(self, client: Client, db_name: str, collection_name: str):
        self.client = client
        self.db_name = db_name
        self.collection_name = collection_name
        self.table_name = self.TABLE_MAPPINGS.get(collection_name, collection_name)

    def _matches_filter(self, doc: Dict[str, Any], filter_dict: Dict[str, Any]) -> bool:
        if not filter_dict:
            return True
        for key, value in filter_dict.items():
            if key == "_id" or key == "id":
                doc_id = str(doc.get("_id") or doc.get("id") or "")
                val_id = str(value)
                if doc_id != val_id:
                    return False
                continue
            if key == "$or" and isinstance(value, list):
                if not any(self._matches_filter(doc, sub) for sub in value):
                    return False
                continue
            if key == "$and" and isinstance(value, list):
                if not all(self._matches_filter(doc, sub) for sub in value):
                    return False
                continue
            
            # Value matching
            doc_val = doc.get(key)
            if isinstance(value, dict):
                # Handle operators: $in, $ne, $exists, $gt, $gte, $lt, $lte, $regex, $type
                for op, op_val in value.items():
                    if op == "$in" and isinstance(op_val, (list, tuple, set)):
                        if doc_val not in op_val:
                            return False
                    elif op == "$ne":
                        if doc_val == op_val:
                            return False
                    elif op == "$exists":
                        exists = key in doc
                        if bool(op_val) != exists:
                            return False
                    elif op == "$gt":
                        if doc_val is None or doc_val <= op_val:
                            return False
                    elif op == "$gte":
                        if doc_val is None or doc_val < op_val:
                            return False
                    elif op == "$lt":
                        if doc_val is None or doc_val >= op_val:
                            return False
                    elif op == "$lte":
                        if doc_val is None or doc_val > op_val:
                            return False
                    elif op == "$regex":
                        pattern = str(op_val)
                        flags = re.IGNORECASE if value.get("$options") == "i" else 0
                        if doc_val is None or not re.search(pattern, str(doc_val), flags):
                            return False
                    elif op == "$type":
                        # Basic type check
                        pass
            else:
                if doc_val != value:
                    return False
        return True

    def _normalize_doc(self, row: Dict[str, Any]) -> Dict[str, Any]:
        """Convert a Supabase row into a standard Mongo document dict."""
        doc = {}
        # Merge doc column if present
        if "doc" in row and isinstance(row["doc"], dict):
            doc.update(copy.deepcopy(row["doc"]))
        
        # Merge top-level row keys (non-null takes precedence)
        for k, v in row.items():
            if k != "doc" and v is not None:
                if k not in doc or doc[k] is None:
                    doc[k] = v

        # CamelCase / snake_case fallbacks for account attributes
        proxy_val = row.get("proxy") or doc.get("proxy") or doc.get("formattedProxy") or ""
        if proxy_val:
            doc["proxy"] = proxy_val
            doc["formattedProxy"] = proxy_val

        telegram_id_val = row.get("telegramId") or row.get("telegram_id") or doc.get("telegramId") or doc.get("telegram_id") or ""
        if telegram_id_val:
            doc["telegramId"] = str(telegram_id_val)
            doc["telegram_id"] = str(telegram_id_val)

        phone_hint_val = row.get("phoneHint") or row.get("phone_hint") or doc.get("phoneHint") or doc.get("phone_hint") or ""
        if phone_hint_val:
            doc["phoneHint"] = str(phone_hint_val)

        last_checked_val = row.get("lastChecked") or row.get("last_checked") or doc.get("lastChecked") or doc.get("last_checked")
        if last_checked_val:
            doc["lastChecked"] = last_checked_val

        proxy_source_val = row.get("proxySource") or row.get("proxy_source") or doc.get("proxySource") or doc.get("proxy_source")
        if proxy_source_val:
            doc["proxySource"] = proxy_source_val

        proxy_assigned_at_val = row.get("proxyAssignedAt") or row.get("proxy_assigned_at") or doc.get("proxyAssignedAt") or doc.get("proxy_assigned_at")
        if proxy_assigned_at_val:
            doc["proxyAssignedAt"] = proxy_assigned_at_val

        # Ensure _id is present
        if "_id" not in doc:
            doc["_id"] = str(row.get("id") or row.get("_id") or doc.get("id") or doc.get("_id") or str(uuid.uuid4()))
        if "id" not in doc:
            doc["id"] = doc["_id"]
        return doc

    async def _raw_select(self) -> List[Dict[str, Any]]:
        """Fetch rows from Supabase table safely."""
        try:
            res = await asyncio.to_thread(
                lambda: self.client.table(self.table_name).select("*").execute()
            )
            return res.data or []
        except Exception as e:
            err_msg = str(e)
            if "PGRST205" in err_msg or "schema cache" in err_msg:
                # Table does not exist in Supabase yet
                logger.warning(f"Table '{self.table_name}' does not exist in Supabase. Returning empty list.")
                return []
            logger.error(f"Error querying Supabase table '{self.table_name}': {e}")
            return []

    async def _execute_find(self, filter_dict: Dict[str, Any] = None, projection: Any = None,
                            sort: Any = None, limit: Optional[int] = None, skip: Optional[int] = None) -> List[Dict[str, Any]]:
        rows = await self._raw_select()
        docs = [self._normalize_doc(r) for r in rows]
        matched = [d for d in docs if self._matches_filter(d, filter_dict or {})]

        # Sorting
        if sort:
            if isinstance(sort, str):
                sort = [(sort, 1)]
            elif isinstance(sort, tuple):
                sort = [sort]
            for key, direction in reversed(sort):
                reverse = (direction == -1 or direction == "desc")
                matched.sort(key=lambda d: d.get(key) if d.get(key) is not None else "", reverse=reverse)

        # Skip & Limit
        if skip and skip > 0:
            matched = matched[skip:]
        if limit and limit > 0:
            matched = matched[:limit]
        return matched

    async def find_one(self, filter_dict: Dict[str, Any] = None, projection: Any = None, sort: Any = None) -> Optional[Dict[str, Any]]:
        results = await self._execute_find(filter_dict, projection=projection, sort=sort, limit=1)
        return results[0] if results else None

    def find(self, filter_dict: Dict[str, Any] = None, projection: Any = None, sort: Any = None, limit: Optional[int] = None, skip: Optional[int] = None) -> AsyncSupabaseCursor:
        return AsyncSupabaseCursor(self, filter_dict, sort=sort, limit=limit, skip=skip)

    async def insert_one(self, document: Dict[str, Any]) -> InsertOneResult:
        doc = copy.deepcopy(document)
        doc = serialize_mongo_doc(doc)
        if "_id" not in doc:
            doc["_id"] = str(uuid.uuid4())
        doc_id = str(doc["_id"])
        doc["id"] = doc_id

        payload = {
            "id": doc_id,
            "doc": doc,
        }
        # Copy top-level compatible keys if they match expected table columns
        for key in ("username", "status", "proxy", "cookie", "loginMethod", "proxySource", "product_id", "order_id", "user_id", "type", "key", "version", "chat_id"):
            if key in doc and doc[key] is not None:
                payload[key] = doc[key]

        if "telegramId" in doc and doc["telegramId"] is not None:
            payload["telegram_id"] = str(doc["telegramId"])
        if "phoneHint" in doc and doc["phoneHint"] is not None:
            payload["phone_hint"] = str(doc["phoneHint"])
        if "proxySource" in doc and doc["proxySource"] is not None:
            payload["proxy_source"] = str(doc["proxySource"])
        if "lastChecked" in doc and doc["lastChecked"] is not None:
            payload["last_checked"] = str(doc["lastChecked"])

        try:
            await asyncio.to_thread(
                lambda: self.client.table(self.table_name).upsert(payload).execute()
            )
        except Exception as e:
            logger.error(f"Error inserting document into '{self.table_name}': {e}")
        return InsertOneResult(inserted_id=doc["_id"])

    async def insert_many(self, documents: List[Dict[str, Any]]) -> InsertManyResult:
        ids = []
        for d in documents:
            res = await self.insert_one(d)
            ids.append(res.inserted_id)
        return InsertManyResult(inserted_ids=ids)

    async def update_one(self, filter_dict: Dict[str, Any], update: Dict[str, Any], upsert: bool = False) -> UpdateResult:
        existing = await self.find_one(filter_dict)
        if not existing:
            if upsert:
                new_doc = copy.deepcopy(filter_dict)
                if "$set" in update and isinstance(update["$set"], dict):
                    new_doc.update(update["$set"])
                res = await self.insert_one(new_doc)
                return UpdateResult(matched_count=0, modified_count=1, upserted_id=res.inserted_id)
            return UpdateResult(matched_count=0, modified_count=0)

        doc = copy.deepcopy(existing)
        modified = False

        if "$set" in update and isinstance(update["$set"], dict):
            for k, v in update["$set"].items():
                doc[k] = v
            modified = True

        if "$inc" in update and isinstance(update["$inc"], dict):
            for k, v in update["$inc"].items():
                curr = doc.get(k, 0)
                doc[k] = (curr or 0) + v
            modified = True

        if "$push" in update and isinstance(update["$push"], dict):
            for k, v in update["$push"].items():
                curr = doc.get(k, [])
                if not isinstance(curr, list):
                    curr = []
                curr.append(v)
                doc[k] = curr
            modified = True

        if "$unset" in update and isinstance(update["$unset"], dict):
            for k in update["$unset"].keys():
                doc.pop(k, None)
            modified = True

        if modified:
            doc = serialize_mongo_doc(doc)
            doc_id = str(doc.get("_id") or doc.get("id"))
            payload = {"id": doc_id, "doc": doc}
            for key in ("username", "status", "product_id", "order_id", "user_id", "type", "key", "version", "chat_id"):
                if key in doc:
                    payload[key] = doc[key]
            try:
                await asyncio.to_thread(
                    lambda: self.client.table(self.table_name).upsert(payload).execute()
                )
            except Exception as e:
                logger.error(f"Error updating document in '{self.table_name}': {e}")

        return UpdateResult(matched_count=1, modified_count=1 if modified else 0)

    async def update_many(self, filter_dict: Dict[str, Any], update: Dict[str, Any], upsert: bool = False) -> UpdateResult:
        docs = await self._execute_find(filter_dict)
        if not docs:
            if upsert:
                return await self.update_one(filter_dict, update, upsert=True)
            return UpdateResult(matched_count=0, modified_count=0)
        modified_count = 0
        for doc in docs:
            res = await self.update_one({"_id": doc["_id"]}, update, upsert=False)
            modified_count += res.modified_count
        return UpdateResult(matched_count=len(docs), modified_count=modified_count)

    async def replace_one(self, filter_dict: Dict[str, Any], replacement: Dict[str, Any], upsert: bool = False) -> UpdateResult:
        existing = await self.find_one(filter_dict)
        if not existing:
            if upsert:
                res = await self.insert_one(replacement)
                return UpdateResult(matched_count=0, modified_count=1, upserted_id=res.inserted_id)
            return UpdateResult(matched_count=0, modified_count=0)
        doc = copy.deepcopy(replacement)
        doc["_id"] = existing["_id"]
        res = await self.insert_one(doc)
        return UpdateResult(matched_count=1, modified_count=1)

    async def delete_one(self, filter_dict: Dict[str, Any]) -> DeleteResult:
        existing = await self.find_one(filter_dict)
        if not existing:
            return DeleteResult(deleted_count=0)
        doc_id = str(existing.get("_id") or existing.get("id"))
        try:
            await asyncio.to_thread(
                lambda: self.client.table(self.table_name).delete().eq("id", doc_id).execute()
            )
        except Exception as e:
            logger.error(f"Error deleting document from '{self.table_name}': {e}")
        return DeleteResult(deleted_count=1)

    async def delete_many(self, filter_dict: Dict[str, Any]) -> DeleteResult:
        docs = await self._execute_find(filter_dict)
        count = 0
        for doc in docs:
            res = await self.delete_one({"_id": doc["_id"]})
            count += res.deleted_count
        return DeleteResult(deleted_count=count)

    async def count_documents(self, filter_dict: Dict[str, Any] = None) -> int:
        docs = await self._execute_find(filter_dict or {})
        return len(docs)

    async def estimated_document_count(self) -> int:
        return await self.count_documents({})

    async def create_index(self, keys: Any, unique: bool = False, **kwargs) -> str:
        name = str(keys)
        logger.info(f"Supabase adapter create_index: {name} (handled via Supabase SQL indexes)")
        return name

    def aggregate(self, pipeline: List[Dict[str, Any]]) -> AsyncSupabaseCursor:
        """Emulate basic aggregate pipeline ($match, $sample, $group)."""
        async def _run_pipeline():
            current_docs = await self._execute_find({})
            for stage in pipeline:
                if "$match" in stage:
                    match_filter = stage["$match"]
                    current_docs = [d for d in current_docs if self._matches_filter(d, match_filter)]
                elif "$sample" in stage:
                    size = stage["$sample"].get("size", 1)
                    if current_docs:
                        current_docs = random.sample(current_docs, min(size, len(current_docs)))
                    else:
                        current_docs = []
                elif "$group" in stage:
                    # Basic grouping support
                    group_spec = stage["$group"]
                    grouped_res = []
                    # Simplified placeholder for revenue / sold aggregations
                    total_sold = 0
                    total_rev = 0
                    for d in current_docs:
                        sold = int(d.get("quantity") or d.get("sold") or 1)
                        price = float(d.get("price") or d.get("amount") or 0)
                        total_sold += sold
                        total_rev += price * sold
                    grouped_res.append({
                        "_id": group_spec.get("_id"),
                        "sold": total_sold,
                        "total_orders": len(current_docs),
                        "total_revenue": total_rev,
                        "acc_sold": total_sold,
                        "acc_revenue": total_rev,
                    })
                    current_docs = grouped_res
            return current_docs

        cursor = AsyncSupabaseCursor(self)
        cursor._fetch = _run_pipeline
        return cursor


class AsyncSupabaseDatabase:
    def __init__(self, client: Client, db_name: str):
        self.client = client
        self.db_name = db_name
        self._collections: Dict[str, AsyncSupabaseCollection] = {}

    def __getitem__(self, collection_name: str) -> AsyncSupabaseCollection:
        if collection_name not in self._collections:
            self._collections[collection_name] = AsyncSupabaseCollection(self.client, self.db_name, collection_name)
        return self._collections[collection_name]

    def get_collection(self, collection_name: str) -> AsyncSupabaseCollection:
        return self[collection_name]


class AsyncSupabaseClient:
    def __init__(self, url: str, key: str, **kwargs):
        self.url = url
        self.key = key
        self.client: Client = create_client(url, key)
        self._databases: Dict[str, AsyncSupabaseDatabase] = {}

    def __getitem__(self, db_name: str) -> AsyncSupabaseDatabase:
        if db_name not in self._databases:
            self._databases[db_name] = AsyncSupabaseDatabase(self.client, db_name)
        return self._databases[db_name]

    def get_database(self, db_name: str) -> AsyncSupabaseDatabase:
        return self[db_name]
