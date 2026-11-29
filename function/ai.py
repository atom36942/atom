# import
import json
import re
from typing import Any
from .middleware import func_api_error

# function
async def func_anthropic_json(*, client_anthropic: Any, content: str | list, schema: dict, model: str = "claude-opus-5-5", max_tokens: int = 16000, system: str | None = None) -> dict:
    """Ask Claude for JSON that always matches schema (structured outputs). content is the user message: text, or content blocks (e.g. a base64 PDF document block, then a text block). A declined request is rerun on Anthropic's fallback model; if that declines too, returns {}."""
    if not client_anthropic: raise Exception("Claude client not initialized (config_anthropic_key)")
    kwargs = {"system": system} if system else {}
    response = await client_anthropic.beta.messages.create(model=model, max_tokens=max_tokens, betas=["server-side-fallback-2026-07-01"], fallbacks="default", output_config={"format": {"type": "json_schema", "schema": schema}}, messages=[{"role": "user", "content": content}], **kwargs)
    if response.stop_reason == "refusal": return {}
    if response.stop_reason == "max_tokens": raise Exception("Claude reply was cut off at max_tokens")
    text = next((block.text for block in response.content if block.type == "text"), "")
    return json.loads(text or "{}")

def func_ai_client_check(*, ai: str, client_gemini: Any, client_openai: Any, client_anthropic: Any) -> None:
    """Refuse an AI request whose model's client is not open (500), before any other work."""
    if ai == "gemini" and not client_gemini: raise func_api_error(message="Gemini client not initialized", status_code=500)
    if ai == "openai" and not client_openai: raise func_api_error(message="OpenAI client not initialized", status_code=500)
    if ai == "claude" and not client_anthropic: raise func_api_error(message="Claude client not initialized", status_code=500)

async def func_ai_sql_generate(*, ai: str, client_gemini: Any, client_openai: Any, client_anthropic: Any, prompt: str, name: str) -> dict:
    """Ask Gemini (gemini), Claude (claude) or OpenAI (any other ai) for {"sql", "message", "warnings"} as JSON in a fixed schema; name labels the OpenAI schema. The SQL is not checked here: each query AI validates it for its database."""
    from google.genai import types
    response_schema = {"type": "OBJECT", "properties": {"sql": {"type": "STRING", "nullable": True}, "message": {"type": "STRING"}, "warnings": {"type": "ARRAY", "items": {"type": "STRING"}}}}
    response_json_schema = {"type": "object", "additionalProperties": False, "properties": {"sql": {"type": ["string", "null"]}, "message": {"type": "string"}, "warnings": {"type": "array", "items": {"type": "string"}}}, "required": ["sql", "message", "warnings"]}
    if ai == "gemini":
        response = await client_gemini.aio.models.generate_content(model="gemini-2.5-flash", contents=prompt, config=types.GenerateContentConfig(response_mime_type="application/json", response_schema=response_schema, temperature=0.1))
        return json.loads(response.text or "{}")
    if ai == "claude": return await func_anthropic_json(client_anthropic=client_anthropic, content=prompt, schema=response_json_schema)
    response = await client_openai.responses.create(model="gpt-4.1-mini", input=prompt, text={"format": {"type": "json_schema", "name": name, "schema": response_json_schema, "strict": True}}, temperature=0.1)
    return json.loads(response.output_text or "{}")

def func_ai_sql_limit(*, sql: str, default_limit: int, max_limit: int) -> str:
    """An AI query's trailing LIMIT kept between 1 and max_limit, or LIMIT default_limit added when it has none."""
    limit_match = re.search(r"\blimit\s+(\d+)\s*$", sql, flags=re.IGNORECASE)
    if not limit_match: return f"{sql}\nLIMIT {default_limit}"
    return re.sub(r"\blimit\s+\d+\s*$", f"LIMIT {max(1, min(int(limit_match.group(1)), max_limit))}", sql, flags=re.IGNORECASE)
