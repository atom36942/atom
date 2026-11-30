# import
import json
import re
from typing import Any
from .api import func_api_error
from .client import func_client_check

# function
async def func_ai_anthropic_json(*, client_anthropic: Any, content: str | list, schema: dict, model: str = "claude-opus-5-5", max_tokens: int = 16000, system: str | None = None) -> dict:
    """Ask Claude for JSON that always matches schema (structured outputs). content is the user message: text, or content blocks (e.g. a base64 PDF document block, then a text block). A declined request is rerun on Anthropic's fallback model; if that declines too, returns {}."""
    if not client_anthropic: raise Exception("Claude client not initialized (config_anthropic_key)")
    kwargs = {"system": system} if system else {}
    response = await client_anthropic.beta.messages.create(model=model, max_tokens=max_tokens, betas=["server-side-fallback-2026-07-01"], fallbacks="default", output_config={"format": {"type": "json_schema", "schema": schema}}, messages=[{"role": "user", "content": content}], **kwargs)
    if response.stop_reason == "refusal": return {}
    if response.stop_reason == "max_tokens": raise Exception("Claude reply was cut off at max_tokens")
    text = next((block.text for block in response.content if block.type == "text"), "")
    return json.loads(text or "{}")

AI_CLIENT = {"gemini": "client_gemini", "openai": "client_openai", "anthropic": "client_anthropic"}    # each ai name's client on app_state (config_ai_services lists the names a route offers)
AI_SQL_SCHEMA = {"type": "object", "additionalProperties": False, "properties": {"sql": {"type": ["string", "null"]}, "message": {"type": "string"}, "warnings": {"type": "array", "items": {"type": "string"}}}, "required": ["sql", "message", "warnings"]}    # what func_ai_sql_generate asks every model for

def func_ai_client(*, app_state: Any, ai: str) -> Any:
    """The client of one ai name (gemini, openai, anthropic) from app_state, checked before any other work: 400 for an unknown name (never a silent fallback to another model), 500 when its key is not set."""
    if ai not in AI_CLIENT: raise func_api_error(message=f"unknown ai: {ai}, allowed: {', '.join(AI_CLIENT)}", status_code=400)
    return func_client_check(client=getattr(app_state, AI_CLIENT[ai], None), name=ai)

async def func_ai_gemini_sql_json(*, client: Any, model: str, prompt: str, name: str) -> dict:
    """AI_SQL_SCHEMA JSON from Gemini (client.aio, the async client); its SDK's types are imported only for a Gemini request."""
    from google.genai import types
    response_schema = {"type": "OBJECT", "properties": {"sql": {"type": "STRING", "nullable": True}, "message": {"type": "STRING"}, "warnings": {"type": "ARRAY", "items": {"type": "STRING"}}}}
    response = await client.aio.models.generate_content(model=model, contents=prompt, config=types.GenerateContentConfig(response_mime_type="application/json", response_schema=response_schema, temperature=0.1))
    return json.loads(response.text or "{}")

async def func_ai_openai_sql_json(*, client: Any, model: str, prompt: str, name: str) -> dict:
    """AI_SQL_SCHEMA JSON from OpenAI (AsyncOpenAI's Responses API, strict schema named name)."""
    response = await client.responses.create(model=model, input=prompt, text={"format": {"type": "json_schema", "name": name, "schema": AI_SQL_SCHEMA, "strict": True}}, temperature=0.1)
    return json.loads(response.output_text or "{}")

async def func_ai_anthropic_sql_json(*, client: Any, model: str, prompt: str, name: str) -> dict:
    """AI_SQL_SCHEMA JSON from Claude (func_ai_anthropic_json)."""
    return await func_ai_anthropic_json(client_anthropic=client, content=prompt, schema=AI_SQL_SCHEMA, model=model)

AI_SQL_JSON = {"gemini": func_ai_gemini_sql_json, "openai": func_ai_openai_sql_json, "anthropic": func_ai_anthropic_sql_json}    # one implementation per ai name, the same names as AI_CLIENT

async def func_ai_sql_generate(*, ai: str, client: Any, model: str, prompt: str, name: str) -> dict:
    """Ask one model (ai: gemini, openai or anthropic, with its client from func_ai_client and model from config_ai_model_<ai>) for {"sql", "message", "warnings"}; name labels the OpenAI schema.
    The SQL is not checked here: each query AI validates it for its database."""
    if ai not in AI_SQL_JSON: raise func_api_error(message=f"unknown ai: {ai}, allowed: {', '.join(AI_SQL_JSON)}", status_code=400)
    return await AI_SQL_JSON[ai](client=client, model=model, prompt=prompt, name=name)

def func_ai_sql_limit(*, sql: str, default_limit: int, max_limit: int) -> str:
    """An AI query's trailing LIMIT kept between 1 and max_limit, or LIMIT default_limit added when it has none."""
    limit_match = re.search(r"\blimit\s+(\d+)\s*$", sql, flags=re.IGNORECASE)
    if not limit_match: return f"{sql}\nLIMIT {default_limit}"
    return re.sub(r"\blimit\s+\d+\s*$", f"LIMIT {max(1, min(int(limit_match.group(1)), max_limit))}", sql, flags=re.IGNORECASE)
