"""Thin client for the local Ollama server."""

import json
import re
from functools import lru_cache
from typing import Any

import httpx
import numpy as np

from .config import config

_client = httpx.Client(base_url=config.ollama_url, timeout=httpx.Timeout(300, connect=5))


@lru_cache(maxsize=16)
def capabilities(model: str) -> frozenset[str]:
    resp = _client.post("/api/show", json={"model": model})
    resp.raise_for_status()
    return frozenset(resp.json().get("capabilities", []))


def chat(
    messages: list[dict[str, str]],
    *,
    model: str | None = None,
    schema: dict | None = None,
    think: bool = False,
    temperature: float = 0.4,
    max_tokens: int | None = None,
) -> str:
    """One non-streaming chat completion. Returns the assistant text."""
    model = model or config.tutor_model
    body: dict[str, Any] = {
        "model": model,
        "messages": messages,
        "stream": False,
        "keep_alive": config.keep_alive,
        # Cap output so a model that starts looping can't stall a turn for minutes.
        "options": {"temperature": temperature, "num_ctx": 8192, "num_predict": max_tokens or (3000 if think else 1200)},
    }
    if schema is not None:
        body["format"] = schema
    # Only send `think` to models that understand it; others reject the field.
    if "thinking" in capabilities(model):
        body["think"] = think
    resp = _client.post("/api/chat", json=body)
    resp.raise_for_status()
    return resp.json()["message"]["content"].strip()


_no_structured: set[str] = set()


def chat_json(messages: list[dict[str, str]], schema: dict, **kw: Any) -> dict:
    """Chat that must return an object matching `schema`.

    Uses Ollama's constrained decoding where the model supports it. Some newer models
    don't ("structured output is unavailable"); for those the schema goes in the prompt
    and the reply is parsed and validated, with one retry.
    """
    model = kw.get("model") or config.tutor_model
    temperature = kw.pop("temperature", 0.0)
    if model not in _no_structured:
        try:
            return _validate(json.loads(chat(messages, schema=schema, temperature=temperature, **kw)), schema)
        except httpx.HTTPStatusError as e:
            if e.response.status_code != 501:
                raise
            _no_structured.add(model)

    instruction = (
        "Reply with ONLY a JSON object, no other text and no code fences, matching this JSON schema:\n"
        + json.dumps(schema)
    )
    prompt = [*messages[:-1], {**messages[-1], "content": f"{messages[-1]['content']}\n\n{instruction}"}]
    last_error: Exception | None = None
    for _ in range(2):
        raw = chat(prompt, temperature=temperature, **kw)
        try:
            return _validate(_extract_json(raw), schema)
        except ValueError as e:
            last_error = e
            prompt = [*prompt, {"role": "assistant", "content": raw},
                      {"role": "user", "content": f"That was not valid ({e}). {instruction}"}]
    raise ValueError(f"model did not return valid JSON: {last_error}")


def _extract_json(raw: str) -> dict:
    start = raw.find("{")
    if start < 0:
        raise ValueError("no JSON object found")
    text = raw[start:]
    for attempt in (text, _repair_backslashes(text)):
        try:
            obj, _ = json.JSONDecoder().raw_decode(attempt)  # ignore anything after the object
            return obj
        except json.JSONDecodeError as e:
            error = e
    raise ValueError(str(error))


# LaTeX commands whose first letter is also a JSON escape (\f, \b, \n, \r, \t).
_LATEX = r"frac|times|text|theta|tau|tan|neq|ne|nabla|nu|not|neg|rho|right|rightarrow|beta|bar|binom|boldsymbol|forall|bf"


def _repair_backslashes(text: str) -> str:
    """Models often put raw LaTeX in JSON strings. Double the backslashes that aren't real escapes."""
    text = re.sub(rf"(?<!\\)\\(?=({_LATEX})\b)", r"\\\\", text)
    return re.sub(r'(?<!\\)\\(?![\\"/bfnrtu])', r"\\\\", text)


def _validate(obj: Any, schema: dict) -> dict:
    if not isinstance(obj, dict):
        raise ValueError("not an object")
    props = schema.get("properties", {})
    for key in schema.get("required", []):
        if key not in obj:
            raise ValueError(f"missing '{key}'")
    for key, spec in props.items():
        if key not in obj:
            continue
        val = obj[key]
        if spec.get("type") == "boolean" and isinstance(val, str):
            val = obj[key] = val.strip().lower() == "true"
        if spec.get("type") == "string" and not isinstance(val, str):
            val = obj[key] = "" if val is None else str(val)
        if "enum" in spec and val not in spec["enum"]:
            raise ValueError(f"'{key}' must be one of {spec['enum']}")
    return obj


def embed(texts: list[str]) -> np.ndarray:
    """Unit-normalised embeddings, shape (len(texts), dim)."""
    resp = _client.post(
        "/api/embed",
        json={"model": config.embed_model, "input": texts, "keep_alive": config.keep_alive},
    )
    resp.raise_for_status()
    vecs = np.asarray(resp.json()["embeddings"], dtype=np.float32)
    return vecs / np.linalg.norm(vecs, axis=1, keepdims=True)
