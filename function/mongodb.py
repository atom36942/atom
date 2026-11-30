# import
from typing import Any
from .api import func_api_error
from .client import func_client_check
from .request import CSV_BATCH_ROWS
from .request import func_request_csv_chunks_read

# function
async def func_mongodb_create(*, client_mongodb: Any, config_mongodb_my_create_allowed: dict, database: str, table: str, obj_list: list, user_id: int) -> list:
    """/my/mongodb-object-create: insert the user's documents into a collection listed in config_mongodb_my_create_allowed ({database: [collection]}, 403 otherwise), each with created_by_id = user_id.
    A document may not set _id or created_by_id, nor use $-prefixed or dotted keys (MongoDB operators and paths). The new ids as text."""
    func_client_check(client=client_mongodb, name="mongodb")
    if table not in (config_mongodb_my_create_allowed or {}).get(database, []): raise func_api_error(message=f"creation disabled for mongodb collection: {database}.{table}", status_code=403)
    if not isinstance(obj_list, list) or not obj_list or not all(isinstance(obj, dict) for obj in obj_list): raise Exception("obj_list must be a non-empty list of objects")
    if any(key in ("_id", "created_by_id") or key.startswith("$") or "." in key for obj in obj_list for key in obj): raise Exception("fields _id, created_by_id, $-prefixed and dotted keys are not allowed")
    result = await client_mongodb[database][table].insert_many([{**obj, "created_by_id": user_id} for obj in obj_list])
    return [str(inserted_id) for inserted_id in result.inserted_ids]

async def func_mongodb_import(*, client_mongodb: Any, mode: str, database: str, table: str, file: Any) -> str:
    """Imports, updates, or deletes records in MongoDB from a CSV upload file in batches."""
    from pymongo import UpdateOne
    from pymongo import DeleteOne
    func_client_check(client=client_mongodb, name="mongodb")
    count = 0
    collection = client_mongodb[database][table]
    def _mongodb_import_id(item, mode_name):
        if "id" not in item and "_id" not in item: raise Exception(f"CSV format error: MongoDB {mode_name} requires 'id' or '_id' column")
        oid = item.get("id") or item.get("_id")
        if not oid: raise Exception(f"CSV format error: MongoDB {mode_name} requires non-empty 'id' or '_id'")
        return oid
    async for ol in func_request_csv_chunks_read(upload_file=file, chunk_size=CSV_BATCH_ROWS):
        if not ol: continue
        if mode == "create":
            await collection.insert_many(ol)
        elif mode == "update":
            operations = []
            for item in ol:
                oid = _mongodb_import_id(item, mode)
                item = dict(item)
                item.pop("id", None); item.pop("_id", None)
                operations.append(UpdateOne({"_id": oid}, {"$set": item}))
            await collection.bulk_write(operations, ordered=True)
        elif mode == "delete":
            operations = [DeleteOne({"_id": _mongodb_import_id(item, mode)}) for item in ol]
            await collection.bulk_write(operations, ordered=True)
        count += len(ol)
    return f"{count} rows processed"
