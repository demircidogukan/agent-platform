"""One project's Parlant server. Started and stopped by the platform backend.

    python -m app.runner <project.json> <port> <tool_service_port>

Model keys arrive in the STUDIO_MODEL_KEYS environment variable (role -> key),
never through project.json.
"""

import asyncio
import json
import os
import sys
from pathlib import Path

import httpx
import parlant.sdk as p

from app import models_config, timing
from app.builder import build

# OpenAI-compatible roles get this placeholder as their api_key; the patched client
# factory below swaps it for the role's real key and server address.
ROLE_TOKEN = "studio-role:"


def _patch_openai_client(cfg: dict, keys: dict) -> None:
    """Parlant's OpenAI adapter has no base_url option, so point its clients at the
    role's server here (vLLM, Ollama, LM Studio, …)."""
    from parlant.adapters.nlp import openai_service

    original = openai_service.AsyncClient

    def client(*args, api_key=None, base_url=None, **kwargs):
        if isinstance(api_key, str) and api_key.startswith(ROLE_TOKEN):
            role = api_key[len(ROLE_TOKEN):]
            base_url, api_key = cfg[role]["base_url"], keys.get(role) or "EMPTY"
        return original(*args, api_key=api_key, base_url=base_url, **kwargs)

    openai_service.AsyncClient = client


def _no_decision_models() -> None:
    """vLLM has no Decisions endpoint. A decision model is optional in Parlant (the
    ranker then scores rules with the matching model), but the bare "*" provider
    would still offer its default one, so switch decisions off."""
    from parlant.core.nlp.model_routing import ModelRouter

    async def none(self, **kwargs):
        return None

    ModelRouter.get_decision_maker = none


def _detect_dimensions(m: dict, key: str) -> int:
    r = httpx.post(f"{m['base_url']}/embeddings", json={"model": m["model"], "input": ["dimension check"]},
                   headers={"Authorization": f"Bearer {key}"}, timeout=60)
    r.raise_for_status()
    return len(r.json()["data"][0]["embedding"])


def model_routes(project: dict, keys: dict) -> dict:
    """Every role is pinned to the model the user chose; nothing falls back to a
    Parlant default. "*" must name a bare provider, but with all routes pinned it
    only covers the token estimator (a local estimate, no model call)."""
    cfg = models_config.config_of(project)
    routes: dict = {"*": "openrouter"}
    os.environ.pop("OPENROUTER_API_KEY", None)  # no silent .env key: each role brings its own
    any_compatible = False
    for role, m in cfg.items():
        spec = models_config.ROLES[role]
        if not m["model"]:
            raise SystemExit(f"Models > {spec['label']}: no model chosen.")
        reasoning = (m["reasoning"] or None) if spec["kind"] == "llm" else None
        if m["provider"] == "openrouter":
            model = f"openrouter:{m['model']}"
            args: dict = {"api_key": p.SecretValue(keys[role])}
            if role == "matching":
                # Rule ranking runs on OpenRouter's Decisions endpoint with its own model.
                routes["matching.rank[capability=decision]"] = p.ModelConfig(
                    f"openrouter:{m['decision_model']}", args={"api_key": p.SecretValue(keys[role])})
        else:
            any_compatible = True
            model = f"openai:{m['model']}"
            args = {"api_key": p.SecretValue(ROLE_TOKEN + role)}
            if spec["kind"] == "llm" and role != "reply":
                args["tokenizer_model_name"] = "gpt-4o"  # token estimate only; vLLM models aren't in tiktoken
        if spec["kind"] == "embedding":
            dims = m["dimensions"]
            if m["provider"] == "openai_compatible":
                args["dimensions"] = int(dims) if dims.isdigit() else _detect_dimensions(m, keys.get(role, ""))
            elif dims.isdigit():
                args["dimensions"] = int(dims)
        config = p.ModelConfig(model, args=args, reasoning=reasoning) if reasoning else p.ModelConfig(model, args=args)
        for route in spec["routes"]:
            routes[route] = config
    if cfg["matching"]["provider"] == "openai_compatible":
        _no_decision_models()
    if any_compatible:
        _patch_openai_client(cfg, keys)
        routes["tokenizer"] = p.ModelConfig("openai:gpt-4o")
    return routes


async def main(project_path: str, port: int, tool_port: int) -> None:
    timing.install(Path(project_path).parent / "trace.jsonl")
    with open(project_path, encoding="utf-8") as f:
        project = json.load(f)
    keys = json.loads(os.environ.pop("STUDIO_MODEL_KEYS", "{}"))
    project["_embed_target"] = models_config.embedding_target(project, keys)  # in memory only
    async with p.Server(
        port=port,
        tool_service_port=tool_port,
        models=model_routes(project, keys),
        hot_reload=False,
        diagnostic_reports=False,
        # STUDIO_LOG_LEVEL=TRACE logs each turn's matched rules and prompt notes (debugging).
        log_level=p.LogLevel[os.environ.get("STUDIO_LOG_LEVEL", "INFO").upper()],
    ) as server:
        await build(server, project)


if __name__ == "__main__":
    asyncio.run(main(sys.argv[1], int(sys.argv[2]), int(sys.argv[3])))
