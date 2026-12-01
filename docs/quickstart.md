# Quickstart
Sign up, log in and write your first rows in five minutes.

## Before you start
1. Atom running on `http://localhost:8000` ([installation](../README.md#installation-new-project)).
2. In `.env`:
   ```dotenv
   config_postgres_url_master=postgresql://postgres:postgres@localhost:5432/postgres
   config_token_secret_key=your-long-secret-key-at-least-32-chars
   config_root_user_password=your-strong-root-password
   config_signup_allowed_roles=[2]
   ```

## 1. Sign up
```bash
curl -X POST http://localhost:8000/auth/signup-username-password \
  -H "Content-Type: application/json" \
  -d '{"role": 2, "username": "alice", "password": "secret123password"}'
```

```json
{
  "status": 1,
  "message": {
    "access_token": "eyJhbGciOi...",
    "refresh_token": "eyJhbGciOi...",
    "access_token_expires_at": 1756637400,
    "refresh_token_expires_at": 1759229400
  }
}
```

Keep the access token:
```bash
export TOKEN="eyJhbGciOi..."
```

## 2. Create a row
Atom's `test` table is open to `/my` creates (its schema lists it in `control.tier.my.create`):

```bash
curl -X POST "http://localhost:8000/my/object-create?table=test" \
  -H "Authorization: Bearer $TOKEN" \
  -H "Content-Type: application/json" \
  -d '{"title": "hello atom", "type": 1}'
```

```json
{"status": 1, "message": [1]}
```

The new row's id. `created_by_id` comes from your token; a request that sends it, or another audit column, gets 400.

## 3. Read your rows
```bash
curl "http://localhost:8000/my/object-read?table=test" \
  -H "Authorization: Bearer $TOKEN"
```

```json
{
  "status": 1,
  "message": {
    "obj_list": [
      {"id": 1, "title": "hello atom", "type": 1, "created_by_id": 2, "created_at": "2026-09-17T15:00:00Z"}
    ],
    "after": null
  }
}
```

`after` is the cursor of the next page; `null` means this was the last one.

## 4. Filter and sort
```bash
curl -G "http://localhost:8000/my/object-read" \
  -H "Authorization: Bearer $TOKEN" \
  --data-urlencode "table=test" \
  --data-urlencode "limit=10" \
  --data-urlencode "order=id desc" \
  --data-urlencode 'filter=["title ilike %hello%", "type = 1"]'
```

## 5. Update a row
```bash
curl -X PUT "http://localhost:8000/my/object-update?table=test" \
  -H "Authorization: Bearer $TOKEN" \
  -H "Content-Type: application/json" \
  -d '{"id": 1, "title": "updated atom title"}'
```

You update the rows you created. A row assigned to you is updated through a column whose `ownership` allows it, such as a project table's `assigned_to_id`: add `&ownership_column=assigned_to_id` ([ownership.md](ownership.md)).

## 6. Delete a row
```bash
curl -X DELETE "http://localhost:8000/my/object-delete?table=test&ids=1" \
  -H "Authorization: Bearer $TOKEN"
```

A soft delete is an update sending `deleted_at` instead, on a table that has it ([delete.md](delete.md)).

## Next
- [auth.md](auth.md): every login method, tokens, password reset.
- [crud.md](crud.md): filters, relations, paging, export.
- [admin.md](admin.md): the built-in pages and admin APIs.
- [config.md](config.md): every setting.
