# 💬 Messaging, Email & SMS Notifications

Atom provides a unified communications layer covering **in-app direct messaging**, **in-app notifications**, **transactional email**, and **SMS delivery**.

---

## 1. In-App Direct Messages

In-app conversations are backed by the `message` table. Each record connects a sender (`created_by_id`) to a recipient (`received_by_id`) with read timestamps (`read_at`).

### Sending a Message:
Messages are created using the standard create API:
```bash
POST /my/object-create?table=message
{"received_by_id": 42, "description": "Hello! Let's discuss the project."}
```
The sender ID is automatically stamped from the authenticated session token.

### Inbox View (`GET /my/message-inbox`):
Returns the **latest message per conversation** (one row per pair of users), ordered by newest activity. Both reads skip soft-deleted messages (`deleted_at` set) and are refused (403) when `message` is not in `control.tier.my.read`:
- Query parameters: `mode` (`"all"`, `"unread"`, `"read"`), `order` (default `id desc`), `limit`, `after` (or `page` to jump). Returns `{"obj_list", "after"}`; send `after` for the next page ([Paging](crud.md#paging)).

### Conversation Thread (`GET /my/message-thread?user_id=42`):
Fetches the back-and-forth conversation with another participant, newest first (`order`, `limit`, `after` as in [Paging](crud.md#paging): each `after` gives the messages before the oldest one shown):
- Automatically marks incoming unread messages as read (`read_at = now()`), in the database the request reads (`?connection=`).

### Deleting Messages:
A delete removes the row, so the message is gone for both users.
- **One message**: `POST /my/object-delete` with `{"table": "message", "ids": [7]}`: your own (default `ownership_column=created_by_id`) or one sent to you (`?ownership_column=received_by_id`).
- **A conversation** (`DELETE /my/message-delete-thread?user_id=42`): every message between you and user 42, both directions; returns `{"deleted_count"}`. Refused (403) when `message` is not in `control.tier.my.delete_all`.
- **All your messages**: `DELETE /my/object-delete-all?table=message`, then again with `&ownership_column=received_by_id`; each call deletes up to 5,000 rows and returns `{"deleted_count", "has_more"}`: repeat while `has_more`.

### Live Messages (`/my/message-socket` WebSocket):
Off by default; turn it on with `"/my/message-socket": {"id": 33, "is_active": True}` in `config_extend.py`. WebSocket entries in `config_api` accept only `id` and `is_active` (startup fails on any other key, since the HTTP middleware never runs for WebSockets), so the socket authenticates itself:

1. Connect to `ws://<host>/my/message-socket`, then send the access token as the first message (never in the URL, where proxies log it): `{"token": "<access_token>"}`. A missing (after `auth_timeout_sec`), invalid, expired, or refresh token closes with code 1008. Reply: `{"type": "connected", "message": {"user_id": 1}}`.
2. Send `{"received_by_id": 42, "description": "Hello"}`. The row is inserted into `message` on master with `created_by_id` from the token, then `{"type": "message", "message": <row>}` is pushed to every open socket of both users. A recipient who is offline reads it later through the inbox and thread APIs, which stay the source of truth.
3. Bad input, an unknown recipient, or the rate limit returns `{"type": "error", "message": "..."}` and keeps the connection open.
4. When the access token expires, the socket closes with 1008 `token expired`; refresh with `/my/token-refresh` and reconnect.

Reference client: `/page/message`. Log in with username and password (the standard login page) (`/auth/login-username-password`); the left side is the Inbox, your latest message per conversation, newest first (`/my/message-inbox`, unread marked, paged by cursor); its users icon opens New message, every other active user (`/private/user-read`, searched by username, paged by cursor); choosing a conversation or a user opens it on the right (history from `/my/message-thread`, new messages live from the socket). It deletes one message, a conversation or all your messages (the routes above), each after a confirmation. With the socket off it sends through `/my/object-create` and reads the inbox and the open conversation again every 15 seconds. It is built on the page standard ([Reference code](frontend.md#reference-code)): any role may log in (the role field is optional), a deactivated or deleted account is logged out, the login is renewed before it runs out and again before reconnecting, and it keeps `{v, token, user, synced_at, peer}` in one localStorage key, `message` (never the password), so a reload reopens the last conversation; Logout clears the key in every open tab. On a phone the inbox and the conversation take the screen in turn. localStorage is per browser, so use a second browser profile for the other user.

Limits are keyword defaults of `func_message_socket`: `auth_timeout_sec` (5), `description_length_max` (4000 characters), `rate_limit_per_minute` (60 messages per connection), `connection_per_user_max` (5 open sockets per user). Delivery reaches sockets in the same worker only, so startup fails if the socket is active with `config_uvicorn_workers` > 1. Account status (deactivated or deleted) is not rechecked during a connection.

---

## 2. In-App Notifications

Notifications live in the `notification` table, targeting `received_by_id` with metadata (`type`, `title`, `description`, `reference_table`, `reference_id`, `read_at`).

### Managing Notifications:
- **Create**: `POST /admin/object-create?table=notification`
- **Fetch Unread**: `GET /my/object-read?table=notification&ownership_column=received_by_id&filter=["read_at is null"]`.
- **Mark as Read**: The read request above schedules `read_at` updates for the fetched rows, after the response, on the same database the read used.
- **Delete Selected**: `POST /my/object-delete?ownership_column=received_by_id` with JSON body `{"table": "notification", "ids": [1, 2]}`.
- **Bulk Clear**: `DELETE /my/object-delete-all?table=notification&ownership_column=received_by_id`.

They work because `message` and `notification` are in `control.tier.my.create`, `read`, `update`, `delete` and `delete_all` of `config_postgres_schema_master`, and `received_by_id` has `"ownership": ["read", "delete"]` on both; it is intentionally not listed for `update`, so `/my/object-update?ownership_column=received_by_id` is refused (403).

---

## 3. Transactional Email Delivery

Atom supports pluggable email delivery via AWS SES, Resend, and Azure Communication Services.

| Provider | Service Key | Required Configurations |
| :--- | :--- | :--- |
| **AWS SES** | `ses` | `config_aws_access_key_id`, `config_aws_secret_access_key`, `config_aws_ses_region_name` |
| **Resend** | `resend` | `config_resend_url`, `config_resend_key` |
| **Azure ACS** | `azure` | `config_azure_email_connection_string` |

### Sending Transactional Emails (`POST /private/send-email`):
```bash
curl -X POST "http://localhost:8000/private/send-email"   -H "Authorization: Bearer <token>"   -H "Content-Type: application/json"   -d '{
    "service": "resend",
    "sender": "no-reply@example.com",
    "receiver": "user@example.com",
    "subject": "Order Confirmation",
    "body": "<h1>Thank you for your order!</h1>",
    "is_html": true
  }'
```

---

## 4. SMS & Mobile OTP Delivery

Atom provides SMS dispatch for login verification and text notifications across Azure, AWS SNS, and Fast2SMS.

| Provider | Service Key | Required Configurations |
| :--- | :--- | :--- |
| **Azure ACS** | `azure` | `config_azure_sms_connection_string`, `config_azure_sms_sender_number` |
| **AWS SNS** | `sns` | `config_aws_access_key_id`, `config_aws_secret_access_key` |
| **Fast2SMS** | `fast2sms` | `config_fast2sms_url`, `config_fast2sms_key` |

### Sending SMS (`POST /private/send-sms`):
```bash
curl -X POST "http://localhost:8000/private/send-sms"   -H "Authorization: Bearer <token>"   -H "Content-Type: application/json"   -d '{
    "service": "fast2sms",
    "mobile": "+1234567890",
    "message": "Your verification code is 482910"
  }'
```

### Mobile OTP Flow:
1. Client requests OTP: `POST /public/otp-send-mobile` with `mobile` and `role`.
2. Atom generates code of length `config_otp_length` (default 6) with expiration `config_otp_expiry_sec` (default 10m).
3. Client submits code: `POST /auth/login-mobile-otp` to authenticate.
