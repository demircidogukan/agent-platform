"""Which model does what, per project.

Four roles map onto Parlant's model routes. Each role picks a provider:
  - "openrouter"          OpenRouter
  - "openai_compatible"   any server speaking the OpenAI API: vLLM, LM Studio, Ollama, OpenAI…

The settings (provider, model, address) live in the project JSON under "models".
API keys never do: they live in data/secrets/<project>.json, are handed to the
project's process through an environment variable, and are never sent back to
the browser (only whether one is set).

There are no fallbacks: every role needs a model and (for OpenRouter) a key, or
the project does not run.
"""

from __future__ import annotations

import json
import os
import time
from typing import Any

import httpx

from app.store import DATA_DIR

SECRETS_DIR = DATA_DIR / "secrets"
SECRETS_DIR.mkdir(parents=True, exist_ok=True)

PROVIDERS = {"openrouter": "OpenRouter", "openai_compatible": "OpenAI-compatible (vLLM, Ollama, LM Studio, OpenAI…)"}
# "minimal" = off where the model allows it, else its lowest level. "" is only for
# models with no reasoning at all (nothing is chosen for them).
REASONING = ["minimal", "low", "medium", "high"]

ROLES: dict[str, dict[str, Any]] = {
    "reply": {
        "label": "Reply", "kind": "llm", "routes": ["react"],
        "help": "Writes the agent's messages and decides when to call tools.",
        "example": "anthropic/claude-haiku-5.5",
    },
    "matching": {
        "label": "Rule matching", "kind": "llm", "routes": ["matching.*"],
        "help": "Decides each turn which rules and conditions apply. Called several times per message, so a small fast model fits.",
        "example": "openai/gpt-oss-20b:nitro",
        "decision_example": "~typesafe/jev-latest",
    },
    "other": {
        "label": "Other engine tasks", "kind": "llm", "routes": ["review.*", "compaction", "indexing"],
        "help": "Reviews of tool calls and drafts, history compaction and start-up indexing.",
        "example": "openai/gpt-5.6-terra",
    },
    "embedding": {
        "label": "Embeddings", "kind": "embedding", "routes": ["embedding.*"],
        "help": "Turns text into vectors: rule and tool recall inside Parlant, and knowledge-base search.",
        "example": "openai/text-embedding-3-small",
    },
}

DEFAULT_ROLE = {"provider": "openrouter", "model": "", "decision_model": "", "base_url": "", "reasoning": "", "dimensions": ""}


def config_of(project: dict) -> dict[str, dict]:
    saved = project.get("models") or {}
    return {r: {**DEFAULT_ROLE, **(saved.get(r) or {})} for r in ROLES}


def clean(models: dict) -> dict:
    """Keep only known fields; never keep a key in the project file."""
    out = {}
    for role in ROLES:
        m = {**DEFAULT_ROLE, **((models or {}).get(role) or {})}
        provider = m["provider"] if m["provider"] in PROVIDERS else "openrouter"
        out[role] = {
            "provider": provider,
            "model": str(m["model"] or "").strip(),
            "decision_model": str(m["decision_model"] or "").strip(),
            "base_url": str(m["base_url"] or "").strip().rstrip("/"),
            "reasoning": m["reasoning"] if m["reasoning"] in REASONING and ROLES[role]["kind"] == "llm" else "",
            "dimensions": str(m["dimensions"] or "").strip(),
        }
    return out


# ── which OpenRouter models take a reasoning setting ─────────────────────────

_catalog: dict = {"at": 0.0, "known": set(), "reasoning": set()}


def openrouter_catalog() -> dict:
    """OpenRouter's public model list (no key needed), cached for an hour.
    Empty sets when it can't be reached: then nothing is checked."""
    if time.time() - _catalog["at"] > 3600:
        try:
            data = httpx.get("https://openrouter.ai/api/v1/models", timeout=10).json()["data"]
            _catalog["known"] = {m["id"] for m in data}
            _catalog["reasoning"] = {m["id"] for m in data if "reasoning" in (m.get("supported_parameters") or [])}
            _catalog["at"] = time.time()
        except Exception:
            pass
    return _catalog


def supports_reasoning(model: str) -> bool | None:
    """True / False for a model OpenRouter lists, None when unknown. Variant suffixes
    like ':nitro' only change routing, so they're looked up without the suffix."""
    cat = openrouter_catalog()
    base = model.split(":", 1)[0]
    if base not in cat["known"]:
        return None
    return base in cat["reasoning"]


# ── keys ────────────────────────────────────────────────────────────────────

def _secrets_path(project_id: str):
    return SECRETS_DIR / f"{project_id}.json"


def load_keys(project_id: str) -> dict[str, str]:
    p = _secrets_path(project_id)
    return json.loads(p.read_text(encoding="utf-8")) if p.exists() else {}


def update_keys(project_id: str, changes: dict[str, str | None]) -> None:
    """changes: role -> new key, "" / None = leave as is, "__clear__" = remove."""
    keys = load_keys(project_id)
    for role, value in (changes or {}).items():
        if role not in ROLES or not value:
            continue
        if value == "__clear__":
            keys.pop(role, None)
        else:
            keys[role] = value.strip()
    _secrets_path(project_id).write_text(json.dumps(keys), encoding="utf-8")


def delete_keys(project_id: str) -> None:
    _secrets_path(project_id).unlink(missing_ok=True)


def key_status(project_id: str, project: dict) -> dict[str, str]:
    """'own' (a key was entered) or 'none'."""
    keys = load_keys(project_id)
    return {role: "own" if keys.get(role) else "none" for role in ROLES}


def resolved_keys(project_id: str, project: dict) -> dict[str, str]:
    """Keys per role for the project's process. An OpenAI-compatible server without
    a key (local vLLM) gets a placeholder; OpenRouter roles without one fail validation."""
    keys = load_keys(project_id)
    return {role: keys.get(role) or "EMPTY" for role in ROLES}


def validate(project: dict, project_id: str | None = None) -> list[str]:
    errors = []
    keys = load_keys(project_id) if project_id else None
    for role, m in config_of(project).items():
        label = ROLES[role]["label"]
        if not m["model"]:
            errors.append(f"Models › {label}: no model chosen (there is no default).")
        if m["provider"] == "openai_compatible":
            if not m["base_url"]:
                errors.append(f"Models › {label}: enter the server address (e.g. http://localhost:8000/v1).")
        elif keys is not None and not keys.get(role):
            errors.append(f"Models › {label}: no OpenRouter API key entered.")
        if ROLES[role]["kind"] == "llm" and m["model"]:
            support = supports_reasoning(m["model"]) if m["provider"] == "openrouter" else None
            if support and not m["reasoning"]:
                errors.append(f"Models › {label}: choose a reasoning level for {m['model']} (Off, Low, Medium or High).")
            elif support is False and m["reasoning"]:
                errors.append(f"Models › {label}: {m['model']} has no reasoning setting.")
        if role == "matching" and m["provider"] == "openrouter" and not m["decision_model"]:
            errors.append(f"Models › {label}: no ranking (decision) model chosen.")
        if role == "embedding" and m["dimensions"] and not m["dimensions"].isdigit():
            errors.append(f"Models › {label}: dimensions must be a whole number.")
        if role == "embedding" and m["provider"] == "openai_compatible" and not m["dimensions"]:
            errors.append(f"Models › {label}: enter the vector size (dimensions) of the embedding model.")
    return errors


# ── knowledge-base embeddings use the same role ─────────────────────────────

def embedding_target(project: dict, keys: dict[str, str]) -> dict:
    m = config_of(project)["embedding"]
    if not m["model"]:
        raise ValueError("Models › Embeddings: no model chosen (there is no default).")
    url = m["base_url"] if m["provider"] == "openai_compatible" else "https://openrouter.ai/api/v1"
    model = m["model"]
    dims = int(m["dimensions"]) if m["dimensions"].isdigit() else (1536 if "text-embedding-3-small" in model or "ada-002" in model else 3072 if "text-embedding-3-large" in model else 0)
    return {"url": url, "model": model, "key": keys.get("embedding", "EMPTY"), "dimensions": dims}
