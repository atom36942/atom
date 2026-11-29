# 🚀 Quickstart

Get up and running with Atom in less than 5 minutes.

---

## Prerequisites

1. Server running on `http://localhost:8000` (see [Installation](../README.md#installation-new-project)).
2. PostgreSQL database connected via `config_postgres_url_master` in `.env`.
3. Required security keys set in `.env`:
   ```dotenv
   config_token_secret_key=your-long-secret-key-at-least-32-chars
   config_root_user_password=your-strong-root-password
   config_signup_allowed_roles=[2, 5]
   ```

---

## 1. Sign Up & Obtain Token

Register a new user account via `/auth/signup-username-password`:

```bash
curl -X POST http://localhost:8000/auth/signup-username-password \
  -H "Content-Type: application/json" \
  -d '{
    "role": 2,
    "username": "alice",
    "password": "secret123password"
  }'
```

**Response:**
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

Save the `access_token` from the response to use in subsequent requests:
```bash
export TOKEN="eyJhbGciOi..."
```

---

## 2. Create a Record

Insert a new record into a table open to `/my` creates (listed in its schema's `control.tier.my.create`; Atom's `test` is) using `/my/object-create`:

```bash
curl -X POST "http://localhost:8000/my/object-create?table=test" \
  -H "Authorization: Bearer $TOKEN" \
  -H "Content-Type: application/json" \
  -d '{"title": "hello atom", "type": 1}'
```

**Response:**
```json
{
  "status": 1,
  "message": [1]
}
```

The returned integer is the newly created row ID. Ownership (`created_by_id`) is automatically assigned from your token; a request that sends `created_by_id` or another audit column gets 400.

---

## 3. Read Your Records

Fetch records created by you using `/my/object-read`:

```bash
curl "http://localhost:8000/my/object-read?table=test" \
  -H "Authorization: Bearer $TOKEN"
```

**Response:**
```json
{
  "status": 1,
  "message": {
    "obj_list": [
      {
        "id": 1,
        "title": "hello atom",
        "type": 1,
        "created_by_id": 2,
        "created_at": "2026-09-17T15:00:00Z"
      }
    ],
    "after": null
  }
}
```

---

## 4. Filter and Paginate

Atom supports filtering and sorting directly in query parameters:

```bash
curl -G "http://localhost:8000/my/object-read" \
  -H "Authorization: Bearer $TOKEN" \
  --data-urlencode "table=test" \
  --data-urlencode "limit=10" \
  --data-urlencode "order=id desc" \
  --data-urlencode 'filter=["title ilike %hello%", "type = 1"]'
```

---

## 5. Update a Record

Update records using `/my/object-update`:

```bash
curl -X PUT "http://localhost:8000/my/object-update?table=test" \
  -H "Authorization: Bearer $TOKEN" \
  -H "Content-Type: application/json" \
  -d '{"id": 1, "title": "updated atom title"}'
```

Updates default to creator ownership. To update a row assigned to you, select an update-approved ownership relationship:

```bash
curl -X PUT "http://localhost:8000/my/object-update?table=task&ownership_column=assigned_to_id" \
  -H "Authorization: Bearer $TOKEN" \
  -H "Content-Type: application/json" \
  -d '{"id": 135, "status": 2}'
```

---

## 6. Delete a Record

Permanently delete records created by you using `/my/object-delete` (`?mode=soft` sets `deleted_at` instead, on a table that has it):

```bash
curl -X POST "http://localhost:8000/my/object-delete" \
  -H "Authorization: Bearer $TOKEN" \
  -H "Content-Type: application/json" \
  -d '{"table": "test", "ids": [1]}'
```

---

For records received by or assigned to you, pass an operation-approved `ownership_column`. The column's `ownership` key in the schema lists the actions it allows (`read`, `update`, `delete`). Keep `table` and `ids` in the JSON body for ID-based deletion. Omit `ownership_column` to use `created_by_id`. The user ID always comes from the authenticated token. See [ownership and account deletion rules](crud.md).

## Next Steps

- 🔐 **[Authentication Guide](auth.md)** — logins, OTP, tokens; single sign-on in [auth-oidc.md](auth-oidc.md).
- 🗃️ **[Object Read Engine](crud.md)** — Relational joins, advanced filters, and aggregation.
- 🛠️ **[Admin Toolkit](admin.md)** — Live SQL execution, AI query generation, and schema management.
- ⚙️ **[Configuration Reference](config.md)** — Complete reference of all Atom settings.
