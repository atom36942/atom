# Messaging

In-app messages and notifications, transactional email and OTP delivery by SMS or email.

## Messages

Table `message`: sender `created_by_id`, recipient `received_by_id`, `description`, `read_at`. It works through the generic `/my` routes because `message` and `notification` are in `control.tier.my` (`create`, `read`, `update`, `delete`, `delete_all`) of `config_postgres_schema_master`, and `received_by_id` has `"ownership": ["read", "delete"]` (not `update`, so `/my/object-update?ownership_column=received_by_id` is 403).

| Need | Route |
|---|---|
| Send | `POST /my/object-create?table=message {"received_by_id": 42, "description": "Hello"}` (sender from the token) |
| Inbox: latest message per conversation, newest first | `GET /my/message-inbox-read`: `mode` (`all` default, `unread`, `read`), `order` (default `id desc`), `limit`, `after` or `page`; returns `{"obj_list", "after"}` ([paging](crud.md#paging)) |
| One conversation, newest first | `GET /my/message-thread-read?user_id=42` (`order`, `limit`, `after`); marks the incoming unread ones read in the database it reads |
| Delete one | `DELETE /my/object-delete?table=message&ids=7`: own (`created_by_id`), or received with `&ownership_column=received_by_id` |
| Delete a conversation, both directions | `DELETE /my/message-thread-delete?user_id=42` → `{"deleted_count"}`; needs `message` in `control.tier.my.delete_all` |
| Delete all | `DELETE /my/object-delete-all?table=message`, then with `&ownership_column=received_by_id`; up to 5,000 rows a call, repeat while `has_more` |

Reads skip soft-deleted rows and need `message` in `control.tier.my.read` (403). A delete removes the row for both users.

### Live socket

`/my/message-socket` is a WebSocket, off by default: turn it on with `"WS /my/message-socket": {"id": 33, "is_active": True}` in `config_extend.py` (WebSocket entries take only `id` and `is_active`; the HTTP middleware never runs for them).

1. Connect, then send `{"token": "<access_token>"}` as the first message (never in the URL). A missing (after `auth_timeout_sec`), invalid, expired or refresh token, or a deleted or deactivated user (per the `config_api_global_user_check_*` modes), closes with 1008 (1011 on a server error). Reply: `{"type": "connected", "message": {"user_id": 1}}`.
2. Send `{"received_by_id": 42, "description": "Hello"}`: inserted into `message` on master, then `{"type": "message", "message": <row>}` goes to every open socket of both users. An offline recipient reads it later through the inbox and thread routes, which stay the source of truth.
3. Bad input, an unknown recipient or the rate limit answers `{"type": "error", "message": "..."}` and keeps the connection.
4. When the access token expires the socket closes with 1008 `token expired`: refresh and reconnect.

Limits are keyword defaults of `func_message_socket`: `auth_timeout_sec` 5, `description_length_max` 4000, `rate_limit_per_minute` 60 per connection, `connection_per_user_max` 5. Delivery reaches sockets in the same worker only, so startup refuses an active socket with `config_uvicorn_workers` > 1. Account status is checked at connect only.

`/page/message` is the reference client: inbox, new message (`/private/user-read`), conversation, the three deletes, live with the socket or re-reading every 15 s without it; unsent text is kept per conversation. It follows the page standard ([frontend.md](frontend.md#reference-code)).

## Notifications

Table `notification`: `received_by_id`, `type`, `title`, `description`, `reference_table`, `reference_id`, `read_at`.

| Need | Route |
|---|---|
| Create | `POST /admin/object-create?table=notification` |
| Unread | `GET /my/object-read?table=notification&ownership_column=received_by_id&filter=["read_at is null"]`; the read sets `read_at` on the fetched rows after the response |
| Delete some | `DELETE /my/object-delete?table=notification&ids=1,2&ownership_column=received_by_id` |
| Clear all | `DELETE /my/object-delete-all?table=notification&ownership_column=received_by_id` |

## Email

| Service | Settings |
|---|---|
| `ses` | `config_aws_access_key_id`, `config_aws_secret_access_key`, `config_aws_ses_region_name` |
| `resend` | `config_resend_url`, `config_resend_key` |
| `azure` | `config_azure_email_connection_string` |

`config_email_services` lists the allowed ones. `POST /private/email-send` (logged-in users) sends with `func_email_send`:

```json
{"service": "resend", "sender": "no-reply@example.com", "to": ["user@example.com"], "subject": "Order confirmed", "text": "Thank you for your order.", "cc": [], "bcc": [], "reply_to": ["support@example.com"]}
```

`cc`, `bcc` and `reply_to` are optional.

## OTP

| Route (public, body only, unknown keys 400) | Sends |
|---|---|
| `POST /public/otp-send-email {service, email}` | Email from `config_otp_email_sender` (500 when unset), plain text "Your OTP code is N." |
| `POST /public/otp-send-mobile {service, mobile}` | SMS through a `config_mobile_services` service |
| `POST /public/otp-send-mobile-sns-template {mobile}` | SNS with `config_sns_otp_template` (500 when unset) |

| SMS service | Settings |
|---|---|
| `sns` | `config_aws_access_key_id`, `config_aws_secret_access_key`, `config_aws_sns_region_name` |
| `fast2sms` | `config_fast2sms_url`, `config_fast2sms_key` (sent as a POST with the key in the `authorization` header, never the URL) |
| `azure` | `config_azure_sms_connection_string`, `config_azure_sms_from_number` (the only sender) |

- The caller never picks the sender or the text; one email or mobile gets at most `config_otp_send_per_hour_max` codes an hour (429, counted in the `otp` table).
- `config_sns_otp_template` must have exactly `message` (containing `{otp}`), `template_id`, `entity_id` and `sender_id`, all non-empty, or startup stops.
- Codes, expiry, attempts and login: [auth.md](auth.md#otp).
