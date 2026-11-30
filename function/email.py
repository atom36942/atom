# import
import orjson
from starlette.datastructures import State
from .api import func_api_error
from .client import func_client_check

# function
async def func_email_send_ses(*, app_state: State, sender: str, to: list, subject: str, text: str, cc: list, bcc: list, reply_to: list) -> dict:
    """One email through Amazon SES (client_ses): {"id"}."""
    params = {"Source": sender, "Destination": {"ToAddresses": to, "CcAddresses": cc, "BccAddresses": bcc}, "Message": {"Subject": {"Data": subject}, "Body": {"Text": {"Data": text}}}}
    if reply_to: params["ReplyToAddresses"] = reply_to
    response = await func_client_check(client=app_state.client_ses, name="SES").send_email(**params)
    return {"id": response.get("MessageId")}

async def func_email_send_resend(*, app_state: State, sender: str, to: list, subject: str, text: str, cc: list, bcc: list, reply_to: list) -> dict:
    """One email through Resend (config_resend_url, config_resend_key, on client_http): its JSON answer; 500 when it is not set up, 502 when Resend refuses."""
    func_client_check(client=app_state.client_http, name="http")
    if not app_state.config_resend_key: raise func_api_error(message="resend API key not configured", status_code=500)
    if not app_state.config_resend_url: raise func_api_error(message="resend URL not configured", status_code=500)
    payload = {"from": sender, "to": to, "subject": subject, "text": text, **({"cc": cc} if cc else {}), **({"bcc": bcc} if bcc else {}), **({"reply_to": reply_to} if reply_to else {})}
    response = await app_state.client_http.post(app_state.config_resend_url, headers={"Authorization": f"Bearer {app_state.config_resend_key}", "Content-Type": "application/json"}, content=orjson.dumps(payload))
    if response.status_code not in (200, 201): raise func_api_error(message=f"email delivery service failed (HTTP {response.status_code})", status_code=502)
    return response.json()

async def func_email_send_azure(*, app_state: State, sender: str, to: list, subject: str, text: str, cc: list, bcc: list, reply_to: list) -> dict:
    """One email through Azure Communication Services (client_azure_email): {"id", "status"}."""
    client = func_client_check(client=app_state.client_azure_email, name="azure email")
    message = {"senderAddress": sender, "recipients": {"to": [{"address": email} for email in to]}, "content": {"subject": subject, "plainText": text}}
    if cc: message["recipients"]["cc"] = [{"address": email} for email in cc]
    if bcc: message["recipients"]["bcc"] = [{"address": email} for email in bcc]
    if reply_to: message["replyTo"] = [{"address": email} for email in reply_to]
    result = await (await client.begin_send(message)).result()
    return dict(result) if isinstance(result, dict) else {"id": getattr(result, "id", None), "status": getattr(result, "status", None)}

EMAIL_SEND = {"ses": func_email_send_ses, "resend": func_email_send_resend, "azure": func_email_send_azure}    # one implementation per email service (config_email_services)

async def func_email_send(*, app_state: State, service: str, sender: str, to: list, subject: str, text: str, cc: list = None, bcc: list = None, reply_to: list = None) -> dict:
    """Send a plain-text email through one service of EMAIL_SEND (ses, resend, azure): the service's answer (its message id)."""
    if service not in EMAIL_SEND: raise Exception(f"email service {service} not supported")
    return await EMAIL_SEND[service](app_state=app_state, sender=sender, to=to, subject=subject, text=text, cc=cc or [], bcc=bcc or [], reply_to=reply_to or [])
