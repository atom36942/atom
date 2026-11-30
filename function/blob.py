# import
import asyncio
import re
import urllib.parse
import uuid
from datetime import datetime
from datetime import timedelta
from datetime import UTC
from typing import Any
from starlette.datastructures import State
from .api import func_api_error
from .client import func_client_check
from .postgres_crud import func_postgres_create
from .postgres_schema import func_postgres_buffer_limit_read
from .postgres_schema import func_postgres_column_regex_read

# function
def func_blob_url_parse(*, service: str, url: Any) -> tuple | None:
    """A blob URL as (bucket or container, decoded key), or None when it is not one: http(s) with a host, no user or password, a container and a key.
    S3 takes both styles (https://<bucket>.s3.<region>.amazonaws.com/<key> and https://s3.<region>.amazonaws.com/<bucket>/<key>), Azure https://<account>.blob.core.windows.net/<container>/<key>."""
    if not isinstance(url, str) or not url.strip(): return None
    parsed = urllib.parse.urlparse(url)
    if parsed.scheme not in ("https", "http") or not parsed.hostname or parsed.username or parsed.password: return None
    if service == "s3" and parsed.hostname.split(".")[0] != "s3": container, key = parsed.hostname.split(".")[0], parsed.path.lstrip("/")
    else:
        parts = parsed.path.lstrip("/").split("/", 1)
        if len(parts) != 2: return None
        container, key = parts
    decoded_key = urllib.parse.unquote(key)
    return (container, decoded_key) if container and decoded_key else None

def func_blob_container_check(*, container: str, config_blob_container_allowed: list) -> None:
    """Refuse (403) a bucket or container not in config_blob_container_allowed: the user routes write and sign only where the project allows, never anywhere the app's storage credentials reach."""
    if container not in (config_blob_container_allowed or []): raise func_api_error(message=f"container {container!r} not allowed: list it in config_blob_container_allowed", status_code=403)

BLOB_SERVICES = ("s3", "azure")

def func_blob_client(*, client_s3: Any, client_azure_blob: Any, service: str) -> Any:
    """The storage client of a service: s3 (client_s3) or azure (client_azure_blob); 400 for any other service, 500 when its settings are missing. The one guard of every blob function."""
    if service not in BLOB_SERVICES: raise Exception(f"unsupported blob service: {service}, allowed: s3, azure")
    return func_client_check(client=client_s3 if service == "s3" else client_azure_blob, name=f"{service} blob")

def func_blob_s3_url(*, bucket: str, key: str, region: str) -> str:
    """The URL of an S3 object, as Atom stores it in blob.file_url."""
    return f"https://{bucket}.s3.{region}.amazonaws.com/{key}"

def func_blob_azure_sas(*, account_name: str, account_key: str, container: str, expire_sec: int, key: str | None = None, permission: str = "read") -> str:
    """An Azure SAS token for one blob (key) or a whole container (no key): permission read, or write (write and create, for an upload URL); valid expire_sec seconds."""
    if not account_name or not account_key: raise func_api_error(message="azure storage credentials not configured", status_code=500)
    from azure.storage.blob import BlobSasPermissions
    from azure.storage.blob import ContainerSasPermissions
    from azure.storage.blob import generate_blob_sas
    from azure.storage.blob import generate_container_sas
    expiry, rights = datetime.now(UTC) + timedelta(seconds=expire_sec), {"read": True} if permission == "read" else {"write": True, "create": True}
    if key is None: return generate_container_sas(account_name=account_name, account_key=account_key, container_name=container, permission=ContainerSasPermissions(**rights), expiry=expiry)
    return generate_blob_sas(account_name=account_name, account_key=account_key, container_name=container, blob_name=key, permission=BlobSasPermissions(**rights), expiry=expiry)

def func_blob_container_sas(*, app_state: State, container: str) -> dict:
    """A read SAS token for a whole Azure container, valid config_blob_container_sas_expire_sec seconds (admins: any container)."""
    func_blob_client(client_s3=None, client_azure_blob=app_state.client_azure_blob, service="azure")
    sas_token = func_blob_azure_sas(account_name=app_state.config_azure_account_name, account_key=app_state.config_azure_account_key, container=container, expire_sec=app_state.config_blob_container_sas_expire_sec)
    return {"sas_token": sas_token, "expiry_sec": app_state.config_blob_container_sas_expire_sec}

async def func_blob_objects_delete(*, client_s3: Any, client_azure_blob: Any, service: str, objects: list, azure_concurrency: int = 256) -> None:
    """Delete stored files, objects as (bucket or container, key): S3 in delete_objects batches of 1000, Azure azure_concurrency blobs at a time; a file already gone is fine, any other failure raises,
    so the caller never marks a file deleted that is still there. The one delete path of the API (func_blob_url_delete) and the users-delete worker."""
    client = func_blob_client(client_s3=client_s3, client_azure_blob=client_azure_blob, service=service)
    if service == "s3":
        by_bucket = {}
        for bucket, key in objects: by_bucket.setdefault(bucket, []).append({"Key": key})
        responses = await asyncio.gather(*(client.delete_objects(Bucket=bucket, Delete={"Objects": keys[i:i + 1000], "Quiet": True}) for bucket, keys in by_bucket.items() for i in range(0, len(keys), 1000)))
        if errors := [error for response in responses for error in response.get("Errors") or []]: raise Exception(f"S3 delete failed: {errors[:3]}")    # delete_objects answers 200 with per-key errors
        return
    for i in range(0, len(objects), azure_concurrency):
        for result in await asyncio.gather(*(client.get_blob_client(container=container, blob=key).delete_blob() for container, key in objects[i:i + azure_concurrency]), return_exceptions=True):
            if isinstance(result, Exception) and type(result).__name__ != "ResourceNotFoundError": raise result

async def func_blob_record_create(*, app_state: State, blob_list: list) -> None:
    """Write the blob rows of an upload (type 1, a file sent through Atom) or of upload URLs (type 2) to master's blob table; nothing when there are none."""
    if not blob_list: return
    await func_postgres_create(client_postgres=app_state.client_postgres_dict.get("master"), client_postgres_conn=None, client_password_hasher=app_state.client_password_hasher, cache_postgres_schema=app_state.cache_postgres_schema_dict.get("master", {}), buffer_postgres=app_state.buffer_postgres_create, column_regex=func_postgres_column_regex_read(app_state=app_state, table="blob"), buffer_limit=func_postgres_buffer_limit_read(app_state=app_state, table="blob"), mode="now", table="blob", obj_list=blob_list)

async def func_blob_url_delete(*, app_state: State, service: str, urls: list, user_id: int = None) -> list:
    """Delete S3 or Azure files by their URLs (func_blob_objects_delete); with user_id only that user's files. Returns the URLs sent for deletion (one that is not a blob URL, or not the user's, is skipped)."""
    func_blob_client(client_s3=app_state.client_s3, client_azure_blob=app_state.client_azure_blob, service=service)
    deleted_urls, objects = [], []
    for url in urls:
        if not (parsed := func_blob_url_parse(service=service, url=url)) or (user_id is not None and not parsed[1].startswith(f"user_{user_id}/")): continue
        objects.append(parsed)
        deleted_urls.append(url)
    if objects: await func_blob_objects_delete(client_s3=app_state.client_s3, client_azure_blob=app_state.client_azure_blob, service=service, objects=objects)
    return deleted_urls

async def func_blob_preview_url_read(*, client_s3: Any, client_azure_blob: Any, config_azure_account_name: str, config_azure_account_key: str, config_blob_preview_expire_sec: int, service: str, urls: list, user_id: int = None, config_blob_container_allowed: list | None = None) -> list:
    """Return one signed preview URL per input, in order, including duplicates. With user_id: only that user's files, in config_blob_container_allowed (pass it); without (admins): any."""
    if not isinstance(urls, list): raise Exception("urls must be a list")
    func_blob_client(client_s3=client_s3, client_azure_blob=client_azure_blob, service=service)
    if service == "azure" and (not config_azure_account_name or not config_azure_account_key): raise func_api_error(message="azure storage credentials not configured", status_code=500)
    objects = []
    # Validate the whole batch before signing; never skip entries or deduplicate.
    for url in urls:
        if not (parsed := func_blob_url_parse(service=service, url=url)): raise Exception("invalid blob URL")
        container, decoded_key = parsed
        if user_id is not None and not decoded_key.startswith(f"user_{user_id}/"):
            raise Exception("blob preview allowed only for own files")
        if user_id is not None: func_blob_container_check(container=container, config_blob_container_allowed=config_blob_container_allowed)
        objects.append((container, decoded_key))
    output = []
    for container, key in objects:
        if service == "s3":
            preview_url = await client_s3.generate_presigned_url(ClientMethod='get_object', Params={'Bucket': container, 'Key': key}, ExpiresIn=config_blob_preview_expire_sec)
        else:
            sas_token = func_blob_azure_sas(account_name=config_azure_account_name, account_key=config_azure_account_key, container=container, key=key, expire_sec=config_blob_preview_expire_sec)
            preview_url = f"https://{config_azure_account_name}.blob.core.windows.net/{container}/{urllib.parse.quote(key, safe='/')}?{sas_token}"
        output.append(preview_url)
    return output

async def func_blob_delete_all(*, app_state: State, user_id: int, limit: int = 500) -> dict:
    """Fetches and deletes a batch of blobs for a user, marking them as deleted in the database."""
    func_client_check(client=app_state.client_postgres_dict.get("master"), name="postgres")
    async with app_state.client_postgres_dict.get("master").acquire() as conn:
        records = await conn.fetch("SELECT id, file_url, service FROM blob WHERE created_by_id = $1 AND deleted_at IS NULL LIMIT $2", user_id, limit + 1)
    if not records: return {"deleted_count": 0, "has_more": False}
    has_more = len(records) > limit
    process_records = records[:limit]
    for service in BLOB_SERVICES:
        if urls := [r["file_url"] for r in process_records if r["service"] == service]: await func_blob_url_delete(app_state=app_state, service=service, urls=urls, user_id=user_id)
    ids_to_update = [r["id"] for r in process_records]
    async with app_state.client_postgres_dict.get("master").acquire() as conn:
        await conn.execute("UPDATE blob SET deleted_at = NOW(), deleted_by_id = $1 WHERE id = ANY($2::bigint[])", user_id, ids_to_update)
    return {"deleted_count": len(process_records), "has_more": has_more}

async def func_blob_upload_file(*, app_state: State, service: str, container: str, files: list, user_id: int = None) -> dict:
    """Uploads a list of UploadFile objects to S3 or Azure (a container in config_blob_container_allowed) and logs them in the database. Every file is read and size-checked before any is uploaded, so a refused one leaves no file behind; then all upload at once."""
    client = func_blob_client(client_s3=app_state.client_s3, client_azure_blob=app_state.client_azure_blob, service=service)
    func_client_check(client=app_state.client_postgres_dict.get("master"), name="postgres")
    func_blob_container_check(container=container, config_blob_container_allowed=app_state.config_blob_container_allowed)
    if len(files) > app_state.config_blob_upload_max:
        raise Exception(f"maximum {app_state.config_blob_upload_max} files allowed")
    items = []
    for item in files:
        file_data = await item.read(app_state.config_blob_size_max_kb * 1024 + 1)
        if len(file_data) > app_state.config_blob_size_max_kb * 1024:
            raise Exception(f"file size exceeds {app_state.config_blob_size_max_kb}kb")
        filename = item.filename or "file.bin"
        ext = filename.rsplit(".", 1)[-1] if "." in filename else "bin"
        if not re.fullmatch(r"[A-Za-z0-9]{1,16}", ext): ext = "bin"
        items.append((item.filename, f"user_{user_id}/{uuid.uuid4().hex}.{ext}" if user_id else f"public/{uuid.uuid4().hex}.{ext}", file_data))
    container_client = client.get_container_client(container) if service == "azure" else None
    async def upload(key, data):
        if service == "s3":
            await client.put_object(Bucket=container, Key=key, Body=data)
            return func_blob_s3_url(bucket=container, key=key, region=app_state.config_aws_s3_region_name)
        blob_client = container_client.get_blob_client(key)
        await blob_client.upload_blob(data)
        return blob_client.url
    file_urls = await asyncio.gather(*(upload(key, data) for _, key, data in items))
    await func_blob_record_create(app_state=app_state, blob_list=[{"created_by_id": user_id, "type": 1, "service": service, "file_url": file_url} for file_url in file_urls])
    return {filename: file_url for (filename, _, _), file_url in zip(items, file_urls, strict=True)}

async def func_blob_upload_url(*, app_state: State, service: str, container: str, count: int, user_id: int = None) -> list:
    """Generates presigned upload URLs (S3 post fields or Azure SAS URLs, a container in config_blob_container_allowed) for client-side uploads and logs them in the database."""
    if service not in BLOB_SERVICES: raise Exception(f"unsupported blob service: {service}, allowed: s3, azure")
    if service == "s3": func_blob_client(client_s3=app_state.client_s3, client_azure_blob=None, service=service)    # azure signs with the account key alone (func_blob_azure_sas)
    func_client_check(client=app_state.client_postgres_dict.get("master"), name="postgres")
    func_blob_container_check(container=container, config_blob_container_allowed=app_state.config_blob_container_allowed)
    if isinstance(count, bool) or not isinstance(count, int) or count < 1: raise Exception("count must be a positive integer")
    if count > app_state.config_blob_upload_max:
        raise Exception(f"maximum {app_state.config_blob_upload_max} allowed")
    output = []
    blob_list = []
    for _ in range(count):
        file_key = f"user_{user_id}/{uuid.uuid4().hex}.bin" if user_id else f"public/{uuid.uuid4().hex}.bin"
        if service == "s3":
            presigned_post = await app_state.client_s3.generate_presigned_post(Bucket=container, Key=file_key, ExpiresIn=app_state.config_blob_upload_expire_sec, Conditions=[["content-length-range", 1, app_state.config_blob_size_max_kb * 1024]])
            file_url = func_blob_s3_url(bucket=container, key=file_key, region=app_state.config_aws_s3_region_name)
            output.append({"upload_url": presigned_post["url"], **presigned_post["fields"], "file_url": file_url})
        else:
            sas_token = func_blob_azure_sas(account_name=app_state.config_azure_account_name, account_key=app_state.config_azure_account_key, container=container, key=file_key, expire_sec=app_state.config_blob_upload_expire_sec, permission="write")
            file_url = f"https://{app_state.config_azure_account_name}.blob.core.windows.net/{container}/{file_key}"
            output.append({"upload_url": f"{file_url}?{sas_token}", "key": file_key, "file_url": file_url})
        blob_list.append({"created_by_id": user_id, "type": 2, "service": service, "file_url": file_url})
    await func_blob_record_create(app_state=app_state, blob_list=blob_list)
    return output

async def func_blob_containers_read(*, client_s3: Any, client_azure_blob: Any, service: str) -> list:
    """Lists names of all S3 buckets or Azure containers for the initialized client."""
    client = func_blob_client(client_s3=client_s3, client_azure_blob=client_azure_blob, service=service)
    if service == "s3": return [bucket["Name"] for bucket in (await client.list_buckets()).get("Buckets", [])]
    return [container.name async for container in client.list_containers()]

async def func_blob_container_update(*, client_s3: Any, client_azure_blob: Any, config_aws_s3_region_name: str, service: str, container: str, mode: str) -> Any:
    """Creates, makes public, empties, or deletes S3 buckets or Azure Blob containers."""
    func_blob_client(client_s3=client_s3, client_azure_blob=client_azure_blob, service=service)
    res = None
    if service == "s3":
        if mode == "create":
            res = await client_s3.create_bucket(Bucket=container, CreateBucketConfiguration={"LocationConstraint": config_aws_s3_region_name})
        elif mode == "public":
            await client_s3.put_public_access_block(Bucket=container, PublicAccessBlockConfiguration={"BlockPublicAcls": False, "IgnorePublicAcls": False, "BlockPublicPolicy": False, "RestrictPublicBuckets": False})
            res = await client_s3.put_bucket_policy(Bucket=container, Policy="""{"Version":"2012-10-17","Statement":[{"Sid":"PublicRead","Effect":"Allow","Principal":"*","Action":"s3:GetObject","Resource":["arn:aws:s3:::bucket_name/*"]}]}""".replace("bucket_name", container))
        elif mode == "empty":
            deleted_count = 0
            async for page in client_s3.get_paginator("list_objects_v2").paginate(Bucket=container):    # up to 1000 keys a page, delete_objects' own limit
                if not (keys := [{"Key": item["Key"]} for item in page.get("Contents", [])]): continue
                response = await client_s3.delete_objects(Bucket=container, Delete={"Objects": keys, "Quiet": True})
                if response.get("Errors"): raise Exception(f"S3 delete failed: {response['Errors'][:3]}")
                deleted_count += len(keys)
            res = {"service": service, "mode": mode, "container": container, "deleted_count": deleted_count}
        elif mode == "delete":
            res = await client_s3.delete_bucket(Bucket=container)
    elif service == "azure":
        from azure.storage.blob import PublicAccess
        if mode == "create":
            await client_azure_blob.create_container(container)
            res = {"service": service, "mode": mode, "container": container}
        elif mode == "public":
            container_client = client_azure_blob.get_container_client(container)
            await container_client.set_container_access_policy(signed_identifiers={}, public_access=PublicAccess.Blob)
            res = {"service": service, "mode": mode, "container": container}
        elif mode == "empty":
            container_client = client_azure_blob.get_container_client(container)
            async def delete_batch(names):    # at most 256 blobs, Azure's batch limit
                delete_responses = await container_client.delete_blobs(*names, delete_snapshots="include")
                if hasattr(delete_responses, "__aiter__"):
                    async for _ in delete_responses: pass
                return len(names)
            deleted_count, batch = 0, []
            async for blob in container_client.list_blobs():
                batch.append(blob.name)
                if len(batch) >= 256: deleted_count, batch = deleted_count + await delete_batch(batch), []
            if batch: deleted_count += await delete_batch(batch)
            res = {"service": service, "mode": mode, "container": container, "deleted_count": deleted_count}
        elif mode == "delete":
            await client_azure_blob.delete_container(container)
            res = {"service": service, "mode": mode, "container": container}
        else:
            raise Exception(f"mode {mode} not supported for azure")
    return res
