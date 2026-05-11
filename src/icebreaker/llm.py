"""Provider-agnostic LLM client.

Configure via environment variables:

  LLM_PROVIDER       one of: groq, openai, openrouter, anthropic, gemini
                     (if unset: auto-detect by which *_API_KEY is present)

  LLM_MODEL_DEEP     override the heavy/quality model (used for the briefing)
  LLM_MODEL_FAST     override the lightweight model (used for prompt parsing)
  LLM_BASE_URL       override the base URL (only meaningful for OpenAI-compatible providers)
  LLM_API_KEY        override the API key (otherwise the provider-specific key is used)

  GROQ_API_KEY       free tier, no credit card -- console.groq.com
  OPENROUTER_API_KEY free tier with :free models -- openrouter.ai
  GEMINI_API_KEY     free tier via AI Studio -- aistudio.google.com
  ANTHROPIC_API_KEY  paid -- console.anthropic.com
  OPENAI_API_KEY     paid -- platform.openai.com
"""

import os

import httpx

PROVIDER_PRESETS: dict[str, dict[str, str]] = {
    "groq": {
        "kind": "openai",
        "base_url": "https://api.groq.com/openai/v1",
        "env_key": "GROQ_API_KEY",
        "fast": "llama-3.1-8b-instant",
        "deep": "llama-3.3-70b-versatile",
    },
    "openai": {
        "kind": "openai",
        "base_url": "https://api.openai.com/v1",
        "env_key": "OPENAI_API_KEY",
        "fast": "gpt-4o-mini",
        "deep": "gpt-4o",
    },
    "openrouter": {
        "kind": "openai",
        "base_url": "https://openrouter.ai/api/v1",
        "env_key": "OPENROUTER_API_KEY",
        "fast": "google/gemini-2.0-flash-exp:free",
        "deep": "meta-llama/llama-3.3-70b-instruct:free",
    },
    "anthropic": {
        "kind": "anthropic",
        "base_url": "",
        "env_key": "ANTHROPIC_API_KEY",
        "fast": "claude-haiku-4-5-20251001",
        "deep": "claude-sonnet-4-6",
    },
    "gemini": {
        "kind": "gemini",
        "base_url": "https://generativelanguage.googleapis.com/v1beta",
        "env_key": "GEMINI_API_KEY",
        "fast": "gemini-2.0-flash",
        "deep": "gemini-2.5-pro",
    },
}

_AUTO_DETECT_ORDER = ["groq", "anthropic", "openai", "openrouter", "gemini"]


class LLMConfigError(RuntimeError):
    pass


def resolve_provider() -> tuple[str, dict[str, str]]:
    """Return (provider_name, resolved_config) honoring LLM_* overrides."""
    explicit = (os.environ.get("LLM_PROVIDER") or "").strip().lower()
    if explicit:
        if explicit not in PROVIDER_PRESETS:
            raise LLMConfigError(
                f"LLM_PROVIDER={explicit!r} is not a known provider. "
                f"Pick one of: {', '.join(PROVIDER_PRESETS)}"
            )
        name = explicit
    else:
        name = _auto_detect()
        if name is None:
            raise LLMConfigError(
                "No LLM provider configured. Set one of these in .env: "
                "GROQ_API_KEY (free, console.groq.com), OPENROUTER_API_KEY (free), "
                "GEMINI_API_KEY (free, aistudio.google.com), ANTHROPIC_API_KEY, "
                "or OPENAI_API_KEY. Or set LLM_PROVIDER explicitly."
            )

    preset = PROVIDER_PRESETS[name]
    api_key = os.environ.get("LLM_API_KEY") or os.environ.get(preset["env_key"])
    if not api_key:
        raise LLMConfigError(
            f"LLM_PROVIDER={name} but no key found. "
            f"Set {preset['env_key']} (or LLM_API_KEY) in .env."
        )

    config = {
        "kind": preset["kind"],
        "base_url": os.environ.get("LLM_BASE_URL") or preset["base_url"],
        "api_key": api_key,
        "model_fast": os.environ.get("LLM_MODEL_FAST") or preset["fast"],
        "model_deep": os.environ.get("LLM_MODEL_DEEP") or preset["deep"],
    }
    return name, config


def _auto_detect() -> str | None:
    for name in _AUTO_DETECT_ORDER:
        env_key = PROVIDER_PRESETS[name]["env_key"]
        if os.environ.get(env_key):
            return name
    return None


def provider_name() -> str:
    try:
        name, cfg = resolve_provider()
        return f"{name} (deep={cfg['model_deep']}, fast={cfg['model_fast']})"
    except LLMConfigError:
        return "(unconfigured)"


async def complete(
    *,
    system: str,
    user: str,
    fast: bool = False,
    max_tokens: int = 1500,
) -> str:
    _, cfg = resolve_provider()
    model = cfg["model_fast"] if fast else cfg["model_deep"]
    kind = cfg["kind"]

    if kind == "openai":
        return await _openai_compatible(
            base_url=cfg["base_url"],
            api_key=cfg["api_key"],
            model=model,
            system=system,
            user=user,
            max_tokens=max_tokens,
        )
    if kind == "anthropic":
        return await _anthropic(
            api_key=cfg["api_key"],
            model=model,
            system=system,
            user=user,
            max_tokens=max_tokens,
        )
    if kind == "gemini":
        return await _gemini(
            base_url=cfg["base_url"],
            api_key=cfg["api_key"],
            model=model,
            system=system,
            user=user,
            max_tokens=max_tokens,
        )
    raise LLMConfigError(f"Unknown provider kind: {kind}")


async def _openai_compatible(
    base_url: str, api_key: str, model: str, system: str, user: str, max_tokens: int
) -> str:
    payload = {
        "model": model,
        "max_tokens": max_tokens,
        "messages": [
            {"role": "system", "content": system},
            {"role": "user", "content": user},
        ],
    }
    headers = {
        "Authorization": f"Bearer {api_key}",
        "Content-Type": "application/json",
    }
    async with httpx.AsyncClient(timeout=30.0) as client:
        resp = await client.post(
            f"{base_url.rstrip('/')}/chat/completions", json=payload, headers=headers
        )
        resp.raise_for_status()
        data = resp.json()
    return data["choices"][0]["message"]["content"]


async def _anthropic(
    api_key: str, model: str, system: str, user: str, max_tokens: int
) -> str:
    from anthropic import AsyncAnthropic

    client = AsyncAnthropic(api_key=api_key)
    response = await client.messages.create(
        model=model,
        max_tokens=max_tokens,
        system=system,
        messages=[{"role": "user", "content": user}],
    )
    return "".join(b.text for b in response.content if hasattr(b, "text"))


async def _gemini(
    base_url: str, api_key: str, model: str, system: str, user: str, max_tokens: int
) -> str:
    url = f"{base_url.rstrip('/')}/models/{model}:generateContent?key={api_key}"
    payload = {
        "system_instruction": {"parts": [{"text": system}]},
        "contents": [{"role": "user", "parts": [{"text": user}]}],
        "generationConfig": {"maxOutputTokens": max_tokens},
    }
    async with httpx.AsyncClient(timeout=30.0) as client:
        resp = await client.post(url, json=payload)
        resp.raise_for_status()
        data = resp.json()
    candidates = data.get("candidates") or []
    if not candidates:
        return ""
    parts = (candidates[0].get("content") or {}).get("parts") or []
    return "".join(p.get("text", "") for p in parts)
