"""Provider-agnostic JSON completion with failover.

Order: Gemini -> Groq -> OpenRouter (free router). Keys come only from
environment variables. If no provider is configured, an explicit offline
mode is used and every step that relied on it is labelled as such in the UI.
"""
import json
import os
import re
import time

import httpx

TIMEOUT = float(os.environ.get("SHOKO_LLM_TIMEOUT", "35"))


class LLMError(Exception):
    pass


def _escape_lone_backslashes(text):
    """Double every backslash that does not start a valid JSON escape."""
    out, i, n = [], 0, len(text)
    while i < n:
        c = text[i]
        if c == "\\" and i + 1 < n:
            nxt = text[i + 1]
            if nxt in '"\\/bfnrt':
                out.append(text[i:i + 2]); i += 2; continue
            if nxt == "u" and re.fullmatch(r"[0-9a-fA-F]{4}", text[i + 2:i + 6] or ""):
                out.append(text[i:i + 6]); i += 6; continue
            out.append("\\\\"); i += 1; continue
        out.append(c); i += 1
    return "".join(out)


def _extract_json(text):
    text = text.strip()
    if text.startswith("```"):
        text = re.sub(r"^```(?:json)?\s*|\s*```$", "", text, flags=re.S)
    try:
        return json.loads(text)
    except json.JSONDecodeError:
        m = re.search(r"\{.*\}", text, flags=re.S)
        if not m:
            raise
        body = m.group(0)
        try:
            return json.loads(body)
        except json.JSONDecodeError:
            # models often write regexes/code with lone backslashes (e.g. "\w") inside JSON strings
            return json.loads(_escape_lone_backslashes(body), strict=False)


def _gemini(system, user, key):
    models = os.environ.get("GEMINI_MODELS", "gemini-2.5-flash,gemini-flash-lite-latest,gemini-flash-latest").split(",")
    last = None
    for model in [m.strip() for m in models if m.strip()]:
        url = f"https://generativelanguage.googleapis.com/v1beta/models/{model}:generateContent"
        payload = {
            "systemInstruction": {"parts": [{"text": system}]},
            "contents": [{"role": "user", "parts": [{"text": user}]}],
            "generationConfig": {"responseMimeType": "application/json", "temperature": 0.2},
        }
        try:
            r = httpx.post(url, params={"key": key}, json=payload, timeout=TIMEOUT)
        except httpx.TimeoutException:
            last = f"{model}: timeout"
            continue
        if r.status_code in (404, 429, 500, 503):
            # unknown model, rate limit or overloaded: try the next model before giving up
            last = f"{model}: http {r.status_code}"
            continue
        if r.status_code != 200:
            raise LLMError(f"gemini {model} http {r.status_code}: {r.text[:200]}")
        data = r.json()
        try:
            text = "".join(p.get("text", "") for p in data["candidates"][0]["content"]["parts"])
        except (KeyError, IndexError):
            raise LLMError(f"gemini {model}: empty response")
        usage = data.get("usageMetadata", {})
        return text, f"gemini/{model}", usage.get("promptTokenCount", 0) + usage.get("candidatesTokenCount", 0)
    raise LLMError(f"gemini: no model available ({last})")


def _openai_compatible(base, key, model, system, user, name):
    r = httpx.post(
        f"{base}/chat/completions",
        headers={"Authorization": f"Bearer {key}"},
        json={"model": model, "temperature": 0.2, "response_format": {"type": "json_object"},
              "messages": [{"role": "system", "content": system}, {"role": "user", "content": user}]},
        timeout=TIMEOUT,
    )
    if r.status_code != 200:
        raise LLMError(f"{name} http {r.status_code}: {r.text[:200]}")
    data = r.json()
    usage = data.get("usage", {})
    return data["choices"][0]["message"]["content"], f"{name}/{model}", usage.get("total_tokens", 0)


def providers():
    out = []
    if os.environ.get("GEMINI_API_KEY"):
        out.append(("gemini", lambda s, u: _gemini(s, u, os.environ["GEMINI_API_KEY"])))
    if os.environ.get("GROQ_API_KEY"):
        out.append(("groq", lambda s, u: _openai_compatible(
            "https://api.groq.com/openai/v1", os.environ["GROQ_API_KEY"],
            os.environ.get("GROQ_MODEL", "openai/gpt-oss-120b"), s, u, "groq")))
    if os.environ.get("OPENROUTER_API_KEY"):
        out.append(("openrouter", lambda s, u: _openai_compatible(
            "https://openrouter.ai/api/v1", os.environ["OPENROUTER_API_KEY"],
            os.environ.get("OPENROUTER_MODEL", "openrouter/free"), s, u, "openrouter")))
    return out


def complete_json(system, user, offline=None):
    """Return (parsed_json, provider_label, tokens). Tries providers in order;
    falls back to `offline()` (deterministic analysis) if none works."""
    errors = []
    for name, fn in providers():
        for attempt in range(2):
            try:
                text, label, tokens = fn(system, user)
                return _extract_json(text), label, tokens
            except (LLMError, httpx.HTTPError, json.JSONDecodeError, KeyError) as exc:
                errors.append(f"{name}: {exc}")
                if "429" in str(exc) and attempt == 0:
                    time.sleep(2)
                    continue
                break
    if offline is None:
        raise LLMError("; ".join(errors) or "no LLM provider configured")
    result = offline()
    label = "offline-heuristics" + (f" (LLM failed: {errors[-1][:120]})" if errors else "")
    return result, label, 0
