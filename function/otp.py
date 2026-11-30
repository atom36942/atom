# import
import secrets
from typing import Any
import asyncpg
from starlette.datastructures import State
from .api import func_api_error
from .client import func_client_check
from .email import func_email_send

# function
def func_otp_generate(*, client_postgres: asyncpg.Pool | None, config_otp_length: int) -> int:
    """Return a random OTP code; checks the database first so no code is sent that could not be saved."""
    func_client_check(client=client_postgres, name="postgres")
    return secrets.SystemRandom().randint(10**(config_otp_length - 1), 10**config_otp_length - 1)

async def func_otp_send_limit_check(*, client_postgres: asyncpg.Pool | None, email: str | None, mobile: str | None, config_otp_send_per_hour_max: int) -> None:
    """Refuse a new code (429) for an email or mobile already sent config_otp_send_per_hour_max codes in the last hour, counted from the otp table (one indexed count, shared by every worker; a verified code is deleted, so it no longer counts)."""
    func_client_check(client=client_postgres, name="postgres")
    column, value = ("email", email.strip().lower()) if email else ("mobile", (mobile or "").strip())
    if not value: raise func_api_error(message=f"{column} missing", status_code=400)
    sent = await client_postgres.fetchval(f"SELECT count(*) FROM otp WHERE {column}=$1 AND created_at > now() - interval '1 hour'", value)  # noqa: S608 - column is email or mobile
    if sent >= config_otp_send_per_hour_max: raise func_api_error(message="too many codes sent to this recipient, try again later", status_code=429)

async def func_otp_save(*, client_postgres: asyncpg.Pool | None, otp: int, email: str, mobile: str) -> None:
    """Store an OTP after it was sent, so a failed delivery leaves no unused code behind."""
    func_client_check(client=client_postgres, name="postgres")
    sql = "INSERT INTO otp (otp, email, mobile) VALUES ($1, $2, $3);"
    async with client_postgres.acquire() as conn:
        await conn.execute(sql, otp, email.strip().lower() if email else None, mobile.strip() if mobile else None)

async def func_otp_verify(*, client_postgres: asyncpg.Pool | None, otp: int, email: str, mobile: str, config_otp_expire_sec: int, config_otp_static: int = None, config_otp_attempt_max: int = 5) -> None:
    """Verify an OTP for email or mobile within its expiration window; each code accepts at most config_otp_attempt_max guesses."""
    func_client_check(client=client_postgres, name="postgres")
    if not otp: raise Exception("otp code missing")
    if not email and not mobile: raise Exception("missing both email and mobile")
    if email and mobile: raise Exception("provide only one identifier")
    if config_otp_static is not None and otp == config_otp_static: return "done"    # a test setting: still for exactly one email or mobile
    if email:
        sql = "SELECT id, otp, (created_at > CURRENT_TIMESTAMP - make_interval(secs => $2)) as is_valid FROM otp WHERE email=$1 ORDER BY id DESC LIMIT 1"
        identifier = email.strip().lower()
    else:
        sql = "SELECT id, otp, (created_at > CURRENT_TIMESTAMP - make_interval(secs => $2)) as is_valid FROM otp WHERE mobile=$1 ORDER BY id DESC LIMIT 1"
        identifier = mobile.strip()
    async with client_postgres.acquire() as conn:
        records = await conn.fetch(sql, identifier, float(config_otp_expire_sec))
        if not records: raise Exception("otp not found")
        if not records[0]["is_valid"]: raise Exception("otp code expired")
        # Count the guess before comparing; the conditional update caps guesses even under concurrent requests.
        attempt = await conn.fetchval("UPDATE otp SET attempt = attempt + 1 WHERE id = $1 AND attempt < $2 RETURNING attempt;", records[0]["id"], config_otp_attempt_max)
        if attempt is None: raise func_api_error(message="otp attempts exceeded, request a new code", status_code=429)
        if records[0]["otp"] != otp: raise Exception("invalid otp code")
        await conn.execute("DELETE FROM otp WHERE id = $1;", records[0]["id"])
    return "done"

async def func_otp_send_email(*, app_state: State, service: str, sender: str, email: str, otp: int) -> str:
    """Send an OTP code by email through func_email_send (ses, resend, azure), as plain text."""
    await func_email_send(app_state=app_state, service=service, sender=sender, to=[email], subject="your otp code", text=f"Your OTP code is {otp}.")
    return "done"

async def func_otp_send_mobile_sns(*, app_state: State, mobile: str, otp: int, sns_template: dict = None) -> str:
    """An OTP code by SMS through Amazon SNS (client_sns); sns_template (config_sns_otp_template) sends the text registered with the carrier (DLT), its {otp} replaced."""
    client = func_client_check(client=app_state.client_sns, name="SNS")
    if not sns_template:
        await client.publish(PhoneNumber=mobile, Message=str(otp))
        return "done"
    attributes = {"AWS.SNS.SMS.SenderID": sns_template["sender_id"], "AWS.MM.SMS.TemplateId": sns_template["template_id"], "AWS.MM.SMS.EntityId": sns_template["entity_id"], "AWS.SNS.SMS.SMSType": "Transactional"}
    await client.publish(PhoneNumber=mobile, Message=sns_template["message"].replace("{otp}", str(otp)), MessageAttributes={name: {"DataType": "String", "StringValue": value} for name, value in attributes.items()})
    return "done"

async def func_otp_send_mobile_fast2sms(*, app_state: State, mobile: str, otp: int, sns_template: dict = None) -> dict:
    """An OTP code by SMS through Fast2SMS (config_fast2sms_url, config_fast2sms_key, on client_http): its JSON answer; 502 when it refuses."""
    if not app_state.config_fast2sms_key: raise func_api_error(message="fast2sms API key not configured", status_code=500)
    if not app_state.config_fast2sms_url: raise func_api_error(message="fast2sms URL not configured", status_code=500)
    response = await func_client_check(client=app_state.client_http, name="http").post(app_state.config_fast2sms_url, headers={"authorization": app_state.config_fast2sms_key}, json={"route": "otp", "variables_values": str(otp), "numbers": mobile})    # the key in a header, the code in the body: nothing secret in the URL (proxy and client logs keep URLs)
    if not response.is_success: raise func_api_error(message=f"SMS delivery service failed (HTTP {response.status_code})", status_code=502)
    result = response.json()
    if result.get("return") is not True: raise func_api_error(message="SMS delivery service rejected request", status_code=502)
    return result

async def func_otp_send_mobile_azure(*, app_state: State, mobile: str, otp: int, sns_template: dict = None) -> str:
    """An OTP code by SMS through Azure Communication Services (client_azure_sms), from config_azure_sms_from_number."""
    client = func_client_check(client=app_state.client_azure_sms, name="azure sms")
    if not app_state.config_azure_sms_from_number: raise func_api_error(message="azure sms from_number not configured", status_code=500)
    await client.send(from_=app_state.config_azure_sms_from_number, to=[mobile], message=f"Your OTP code is {otp}")
    return "done"

OTP_SEND_MOBILE = {"sns": func_otp_send_mobile_sns, "fast2sms": func_otp_send_mobile_fast2sms, "azure": func_otp_send_mobile_azure}    # one implementation per SMS service

async def func_otp_send_mobile(*, app_state: State, service: str, mobile: str, otp: int, sns_template: dict = None) -> Any:
    """Send an OTP code by SMS through one service of OTP_SEND_MOBILE (sns, fast2sms, azure); sns_template only for sns."""
    if service not in OTP_SEND_MOBILE: raise Exception(f"mobile service {service} not supported")
    return await OTP_SEND_MOBILE[service](app_state=app_state, mobile=mobile, otp=otp, sns_template=sns_template)

async def func_otp_send(*, app_state: State, client_postgres: Any, service: str, email: str = None, mobile: str = None, is_sns_template: bool = False) -> Any:
    """The public OTP send routes: one code to email or mobile, from Atom's own settings only (config_otp_email_sender; config_sns_otp_template for is_sns_template; config_azure_sms_from_number), never a caller's sender or text.
    A route whose setting is None answers 500 not configured; a recipient sent config_otp_send_per_hour_max codes in the last hour gets 429 (counted in the otp table, so every worker agrees); the code is saved only after it was sent."""
    if email is not None and not app_state.config_otp_email_sender: raise func_api_error(message="config_otp_email_sender not configured", status_code=500)
    if is_sns_template and not app_state.config_sns_otp_template: raise func_api_error(message="config_sns_otp_template not configured", status_code=500)
    await func_otp_send_limit_check(client_postgres=client_postgres, email=email, mobile=mobile, config_otp_send_per_hour_max=app_state.config_otp_send_per_hour_max)
    otp = func_otp_generate(client_postgres=client_postgres, config_otp_length=app_state.config_otp_length)
    if email is not None: result = await func_otp_send_email(app_state=app_state, service=service, sender=app_state.config_otp_email_sender, email=email, otp=otp)
    else: result = await func_otp_send_mobile(app_state=app_state, service=service, mobile=mobile, otp=otp, sns_template=app_state.config_sns_otp_template if is_sns_template else None)
    await func_otp_save(client_postgres=client_postgres, otp=otp, email=email, mobile=mobile)
    return result
