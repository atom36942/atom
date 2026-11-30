# Storage

Files in AWS S3 (`service=s3`) or Azure Blob Storage (`service=azure`): uploads through Atom or straight from the browser, signed previews, deletes and container admin. Off until a service's credentials are set.

## Terms

| Term | Meaning |
|---|---|
| Container | Azure's container or S3's bucket; the `container` param |
| Key | The path in the container: `user_<id>/<uuid>.<ext>` (`public/<uuid>...` for an anonymous public upload) |
| `file_url` | The object's address, no authorization: store it (with `service`) in your data |
| `upload_url` | Temporary upload credentials; not a preview |
| Preview URL | A temporary signed read link for one object; ask again after expiry, never store it |
| SAS | Azure's signed query string; a blob SAS covers one blob, a container SAS a container |

Signed URLs are bearer credentials until they expire. A `public/` prefix makes nothing public; cloud permissions do.

## Settings

| Setting | Default | Meaning |
|---|---|---|
| `config_aws_s3_region_name`, `config_aws_access_key_id`, `config_aws_secret_access_key` | | S3 (AWS endpoints only; MinIO needs a project client) |
| `config_azure_account_name`, `config_azure_account_key` | | Azure |
| `config_blob_services` | `["s3", "azure"]` | Allowed `service` values |
| `config_blob_container_allowed` | `[]` | Containers the user routes (uploads, `/my/blob-preview-url-read`) may use; others 403. Admin routes: any |
| `config_blob_size_max_kb` | 500 | Per file, server uploads and the S3 POST policy |
| `config_blob_upload_max` | 100 | Files per upload, or upload slots per request |
| `config_blob_upload_expire_sec` | 3600 | Upload credentials |
| `config_blob_preview_expire_sec` | 3600 | Preview URLs |
| `config_blob_container_sas_expire_sec` | 900 | `/admin/blob-container-sas-create` |

Expiry is the requested lifetime; the provider may shorten it. Browser uploads need CORS on the bucket or container (Atom's CORS settings do not set it). Uploads record rows in the `blob` table of master.

## Routes

| Route | Input | Access |
|---|---|---|
| `POST /private/blob-upload-file` | form `service`, `container`, `file` (repeat for several) | Logged-in user |
| `POST /private/blob-upload-presigned` | query `service`, `container`, `count` (default 1) | Logged-in user |
| `POST /public/blob-upload-file`, `/public/blob-upload-presigned` | as above | Inactive by default |
| `POST /my/blob-preview-url-read` | body `{service, urls}` | Own keys (`user_<id>/`) only |
| `POST /admin/blob-preview-url-read` | body `{service, urls}` | Permission id 78, any key |
| `POST /my/blob-delete-url` | body `{service, url}` (a list, at most 500) | Own keys; others skipped |
| `POST /admin/blob-delete-url` | body `{service, url}` | Permission id 81, any key |
| `DELETE /my/blob-delete-all` | none | Own recorded files, 500 a call |
| `POST /admin/blob-container-sas-create` | query `service=azure`, `container` | Permission id 77 |
| `GET /admin/blob-container-read` | query `service` | Permission id 79 |
| `POST /admin/blob-container-update` | query `service`, `container`, `mode` | Permission id 80 |

Admin routes follow [auth-permission.md](auth-permission.md): the route's id in the user's `permissions` (root has them all), checked against the database on each write.

## Upload through Atom

```bash
curl -X POST http://localhost:8000/private/blob-upload-file -H 'Authorization: Bearer <token>' \
  -F service=s3 -F container=my-bucket -F file=@./photo.jpg -F file=@./invoice.pdf
```

Answer: `{"photo.jpg": "<file_url>", "invoice.pdf": "<file_url>"}`, so use distinct file names. Every file is read and size-checked (at most the limit plus one byte in memory) before any is uploaded; then they upload in parallel. Uploads and `blob` rows are not one transaction. The key's extension is the file's short alphanumeric suffix, else `bin`. Atom checks neither content type nor malware.

## Upload from the browser

`POST /private/blob-upload-presigned?service=...&container=...&count=2` returns one slot per file, keys `user_<id>/<uuid>.bin`; a `blob` row (`type` 2) is recorded when the slot is issued, which does not prove an upload happened.

S3 (presigned POST; the signing fields are flat in each slot; send `file` last, never Atom's token):
```javascript
const { upload_url, file_url, ...fields } = response.message[0];
const form = new FormData();
for (const [name, value] of Object.entries(fields)) form.append(name, value);
form.append("file", selectedFile);
if (!(await fetch(upload_url, { method: "POST", body: form })).ok) throw new Error("upload failed");
```

Azure (slot is `{upload_url, key, file_url}`, a blob SAS for create and write):
```javascript
await fetch(upload_url, { method: "PUT", headers: { "x-ms-blob-type": "BlockBlob" }, body: selectedFile });
```

The S3 policy enforces the size limit; an Azure direct upload does not (use server uploads when the limit matters).

## Preview

`POST /my/blob-preview-url-read {"service": "s3", "urls": ["<file_url>", ...]}` → a list of signed URLs in the same order. One service per request; an entry that is not the caller's (or under `public/`) fails the whole request, even for an admin, who uses `/admin/blob-preview-url-read` instead. Signing does not check that the object exists.

`POST /admin/blob-container-sas-create?service=azure&container=documents` → `{"sas_token", "expiry_sec"}`: append `?<sas_token>` to any blob URL in that container to read it (no list, write or delete). S3 has no container token; use admin previews.

## Finding files

`blob` columns: `id`, `created_at`, `created_by_id` (none for anonymous), `service`, `type` (1 server upload, 2 issued slot), `file_url`, `deleted_at`, `deleted_by_id`. It is in `control.tier.my` of master, so `GET /my/object-read?table=blob&filter=["deleted_at is null"]` lists one's own files ([paging](crud.md#paging)); `/admin/object-read?table=blob` (id 67) lists everyone's.

## Delete

- `/my/blob-delete-url`, `/admin/blob-delete-url`: the body field is `url` (a list; previews use `urls`). The answer `"N s3 URLs processed"` counts URLs sent, not objects deleted; `blob` rows are not marked.
- `DELETE /my/blob-delete-all`: deletes the objects of up to 500 of the caller's undeleted `blob` rows and marks the rows; returns `{"deleted_count", "has_more"}`, call again while `has_more`. A storage error raises.
- `/admin/blob-container-update?mode=`: `create`, `public` (anonymous read where the provider allows), `empty` (deletes every object, returns `deleted_count`), `delete`. These do not touch `blob` rows.

## Errors

Atom's errors are 400 `{"status": 0, "message": ...}` (e.g. `blob preview allowed only for own files`, `file size exceeds 500kb`); a missing client is 500 (`s3 blob client not initialized`, `azure storage credentials not configured`); a container not in `config_blob_container_allowed` is 403. A signed URL can still fail later at the provider (expiry, missing object, CORS), outside Atom's envelope.
