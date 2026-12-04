"""Platform API: projects, validation, the on-demand agent processes, and the chat proxy.

    uvicorn app.main:app --port 8000
"""

from __future__ import annotations

import asyncio
import json
import os
from contextlib import asynccontextmanager
from datetime import datetime

import httpx
import yaml
from dotenv import load_dotenv
from fastapi import FastAPI, Header, HTTPException, Response
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import StreamingResponse
from pydantic import BaseModel

load_dotenv()

from app import knowledge, models_config, store, testing, timing, tool_spec  # noqa: E402
from app.conversations import ConversationError, ConversationService, RequestLog, simplify  # noqa: E402
from app.store import RUNTIME_DIR  # noqa: E402
from app.graph import validate as _validate  # noqa: E402
from app.templating import base_context, render  # noqa: E402
from app.graph import initial_state  # noqa: E402


def _kbs(project_id: str) -> dict:
    return {kb["id"]: kb for kb in knowledge.list_kbs(project_id)}


def validate(project: dict) -> list[dict]:
    return _validate(project, _kbs(project["id"])) + [{"message": m} for m in models_config.validate(project, project["id"])]


def _embedding_target(project: dict) -> dict:
    return models_config.embedding_target(project, models_config.resolved_keys(project["id"], project))
from app.processes import ProcessManager  # noqa: E402

procs = ProcessManager()


@asynccontextmanager
async def lifespan(_: FastAPI):
    reaper = asyncio.create_task(procs.reap_idle())
    yield
    reaper.cancel()
    procs.stop_all()


app = FastAPI(title="Agent Platform", lifespan=lifespan)
app.add_middleware(
    CORSMiddleware, allow_origins=["http://localhost:5173", "http://127.0.0.1:5173"],
    allow_methods=["*"], allow_headers=["*"],
)


def _project(project_id: str) -> dict:
    try:
        return store.get(project_id)
    except KeyError:
        raise HTTPException(404, "Project not found")


# ── projects ─────────────────────────────────────────────────────────────────

class NewProject(BaseModel):
    name: str
    team: str = "General"
    template: str | None = None


@app.get("/api/templates")
def templates():
    return store.list_templates()


@app.get("/api/projects")
def projects():
    return store.list_all()


@app.post("/api/projects")
def create_project(body: NewProject):
    try:
        project = store.create(body.name.strip() or "New project", body.team.strip() or "General", body.template)
    except KeyError:
        raise HTTPException(400, "Template not found")
    # Templates may ship knowledge bases: create them and point the nodes at them.
    key_to_id = {}
    for tkb in project.pop("knowledge_bases", []):
        kb = knowledge.create_kb(project["id"], tkb["name"], tkb.get("description", ""))
        records = knowledge.parse_file("t.json", __import__("json").dumps(tkb["records"]))
        knowledge.import_records(project["id"], kb["id"], records, "replace", _embedding_target(project))
        key_to_id[tkb["key"]] = kb["id"]
    for n in project["nodes"]:
        if n["type"] == "knowledge" and n["data"].get("kb_id") in key_to_id:
            n["data"]["kb_id"] = key_to_id[n["data"]["kb_id"]]
    return store.save(project)


@app.post("/api/projects/import")
def import_project(body: dict):
    """Create a new project from an exported project JSON; nothing existing is overwritten."""
    if body.get("models") and isinstance(body["models"], dict):
        # Keep only known model settings, so a hand-edited file can't carry keys into the project.
        if not all(isinstance(m, dict) for m in body["models"].values() if m):
            raise HTTPException(400, "Not a project file: 'models' is not in the expected format.")
        body["models"] = models_config.clean(body["models"])
    try:
        project = store.import_project(body)
    except ValueError as e:
        raise HTTPException(400, str(e))
    return {"id": project["id"], "name": project["name"], "errors": validate(project)}


@app.get("/api/projects/{project_id}")
def get_project(project_id: str):
    return _project(project_id)


@app.put("/api/projects/{project_id}")
def save_project(project_id: str, body: dict):
    existing = _project(project_id)
    body["id"] = project_id
    # Model settings are saved through /models only, so a stale canvas save can't undo them.
    body["models"] = existing.get("models")
    saved = store.save(body)
    return {"project": saved, "errors": validate(saved)}


@app.delete("/api/projects/{project_id}")
def delete_project(project_id: str):
    procs.stop(project_id)
    request_log.delete_project(project_id)
    testing.delete_project(project_id)
    knowledge.delete_project_kbs(project_id)
    models_config.delete_keys(project_id)
    store.delete(project_id)
    return {"ok": True}


@app.post("/api/projects/{project_id}/validate")
def validate_project(project_id: str):
    return {"errors": validate(_project(project_id))}


# ── knowledge bases ──────────────────────────────────────────────────────────

class NewKB(BaseModel):
    name: str
    description: str = ""


class KBImport(BaseModel):
    filename: str
    content: str
    mode: str = "replace"  # replace | append


class KBSearch(BaseModel):
    query: str
    filters: list[dict] = []
    top_k: int = 3
    threshold: float = 0.3
    state: dict | None = None


@app.get("/api/kb-format")
def kb_format():
    return {"json": knowledge.EXAMPLE_JSON, "csv": knowledge.EXAMPLE_CSV,
            "rules": ["question and answer are required", "id is optional (re-importing the same id updates it)",
                      "every other field/column becomes a filterable field (text, number, true/false)"]}


def _kb(project_id: str, kb_id: str) -> dict:
    _project(project_id)
    try:
        return knowledge.get_kb(project_id, kb_id)
    except KeyError:
        raise HTTPException(404, "Knowledge base not found")


@app.get("/api/projects/{project_id}/kbs")
def list_kbs(project_id: str):
    _project(project_id)
    return knowledge.list_kbs(project_id)


@app.post("/api/projects/{project_id}/kbs")
def create_kb(project_id: str, body: NewKB):
    _project(project_id)
    return knowledge.create_kb(project_id, body.name.strip(), body.description)


@app.delete("/api/projects/{project_id}/kbs/{kb_id}")
def delete_kb(project_id: str, kb_id: str):
    _kb(project_id, kb_id)
    knowledge.delete_kb(project_id, kb_id)
    return {"ok": True}


@app.post("/api/projects/{project_id}/kbs/{kb_id}/import")
def import_kb(project_id: str, kb_id: str, body: KBImport):
    _kb(project_id, kb_id)
    try:
        records = knowledge.parse_file(body.filename, body.content)
    except ValueError as e:
        raise HTTPException(400, str(e))
    try:
        return knowledge.import_records(project_id, kb_id, records, "append" if body.mode == "append" else "replace",
                                        _embedding_target(_project(project_id)))
    except (ValueError, RuntimeError) as e:
        raise HTTPException(400, str(e))


@app.get("/api/projects/{project_id}/kbs/{kb_id}/records")
def kb_records(project_id: str, kb_id: str, limit: int = 50):
    _kb(project_id, kb_id)
    return knowledge.preview(project_id, kb_id, limit)


@app.post("/api/projects/{project_id}/kbs/{kb_id}/search")
def kb_search(project_id: str, kb_id: str, body: KBSearch):
    kb = _kb(project_id, kb_id)
    state = body.state if body.state is not None else initial_state(_project(project_id))
    ctx = base_context(state)
    filters = [{**f, "value": render(str(f.get("value", "")), ctx)} for f in body.filters]
    try:
        return {"results": knowledge.search(kb, body.query, filters, body.top_k, body.threshold,
                                            target=_embedding_target(_project(project_id))),
                "applied_filters": filters}
    except Exception as e:
        raise HTTPException(400, f"Search error: {e}")


# ── models ───────────────────────────────────────────────────────────────────

@app.get("/api/projects/{project_id}/models")
def get_models(project_id: str):
    project = _project(project_id)
    return {"roles": models_config.ROLES, "providers": models_config.PROVIDERS, "reasoning": models_config.REASONING,
            "config": models_config.config_of(project), "keys": models_config.key_status(project_id, project)}


@app.get("/api/openrouter/models")
def openrouter_models():
    cat = models_config.openrouter_catalog()
    return {"known": sorted(cat["known"]), "reasoning": sorted(cat["reasoning"])}


class ModelsUpdate(BaseModel):
    config: dict
    keys: dict[str, str | None] = {}


@app.put("/api/projects/{project_id}/models")
def put_models(project_id: str, body: ModelsUpdate):
    project = _project(project_id)
    project["models"] = models_config.clean(body.config)
    store.save(project)
    models_config.update_keys(project_id, body.keys)
    return {**get_models(project_id), "errors": models_config.validate(project, project_id)}


# ── agent process (built on demand) ─────────────────────────────────────────

async def _ensure_agent(project_id: str) -> str:
    """The saved flow's agent, built now if it isn't running yet or the flow,
    knowledge or models changed since it was built; reused otherwise."""
    project = _project(project_id)
    errors = validate(project)
    if errors:
        raise HTTPException(422, "The flow has problems: " + "; ".join(e["message"] for e in errors[:3]))
    project["_kbs"] = _kbs(project_id)
    try:
        run = await procs.ensure(project, models_config.resolved_keys(project_id, project))
    except RuntimeError as e:
        raise HTTPException(500, f"The agent couldn't start:\n{e}")
    return f"http://127.0.0.1:{run.port}"


@app.post("/api/projects/{project_id}/stop")
def stop_project(project_id: str):
    procs.stop(project_id)
    return {"status": "stopped"}


@app.get("/api/projects/{project_id}/status")
async def project_status(project_id: str):
    return await procs.status(project_id)


# ── chat proxy ───────────────────────────────────────────────────────────────

def _base(project_id: str) -> str:
    base = procs.base_url(project_id)
    if not base:
        raise HTTPException(409, "This conversation's agent has stopped. Start a new conversation.")
    return base


@app.post("/api/projects/{project_id}/sessions")
async def new_session(project_id: str):
    base = await _ensure_agent(project_id)
    async with httpx.AsyncClient(timeout=30) as c:
        r = await c.post(f"{base}/sessions?allow_greeting=true", json={"agent_id": "agent"})
        r.raise_for_status()
        return {"session_id": r.json()["id"]}


class Message(BaseModel):
    text: str


@app.post("/api/projects/{project_id}/sessions/{session_id}/messages")
async def send_message(project_id: str, session_id: str, body: Message):
    base = _base(project_id)
    async with httpx.AsyncClient(timeout=30) as c:
        r = await c.post(f"{base}/sessions/{session_id}/events",
                         json={"kind": "message", "source": "customer", "message": body.text})
        r.raise_for_status()
        return {"offset": r.json()["offset"]}


@app.get("/api/projects/{project_id}/sessions/{session_id}/events")
async def events(project_id: str, session_id: str, after: int = 0, wait: int = 0):
    """Long-poll for anything at/after `after`, then return the whole (final) list:
    streamed messages grow in place, so the full list is the reliable view."""
    base = _base(project_id)
    async with httpx.AsyncClient(timeout=wait + 15) as c:
        if wait:
            try:
                await c.get(f"{base}/sessions/{session_id}/events",
                            params={"min_offset": after, "wait_for_data": wait})
            except httpx.ReadTimeout:
                pass
        r = await c.get(f"{base}/sessions/{session_id}/events", params={"min_offset": 0})
        r.raise_for_status()
        evs = [simplify(e) for e in r.json()]
        s = await c.get(f"{base}/sessions/{session_id}")
        state = ((s.json().get("metadata") or {}).get("state")) if s.status_code == 200 else None
    timings = timing.steps_for(RUNTIME_DIR / project_id / "trace.jsonl", session_id)
    return {"events": evs, "state": state, "timings": timings}



# ── public API: talk to a flow from other systems ───────────────────────────

request_log = RequestLog()
conversations = ConversationService(_ensure_agent, procs.base_url, _project, request_log)
test_runner = testing.TestRunner(conversations)
PUBLIC_BASE_URL = os.environ.get("PUBLIC_BASE_URL", "http://127.0.0.1:8000")


class ChatRequest(BaseModel):
    conversation_id: str | None = None
    message: str | None = None
    trace_id: str | None = None
    state: dict | None = None
    stream: bool = False


STREAM_PING_SECONDS = 15
_stream_turns: set[asyncio.Task] = set()  # keeps running turns referenced if the caller disconnects


def _sse(event: str, data: dict) -> str:
    return f"event: {event}\ndata: {json.dumps(data, ensure_ascii=False, default=str)}\n\n"


def _stream_chat(project_id: str, **turn_args) -> StreamingResponse:
    """The same turn as Server-Sent Events: start, message / tool as they happen, then done or error."""
    queue: asyncio.Queue = asyncio.Queue()

    async def run() -> None:
        try:
            result = await conversations.turn(project_id, on_event=lambda e, d: queue.put_nowait((e, d)), **turn_args)
            queue.put_nowait(("done", result))
        except ConversationError as e:
            queue.put_nowait(("error", {"status": e.status, "detail": str(e)}))

    async def events_out():
        # A caller who disconnects doesn't cancel the turn: it finishes and is logged.
        task = asyncio.create_task(run())
        _stream_turns.add(task)
        task.add_done_callback(_stream_turns.discard)
        while True:
            try:
                event, data = await asyncio.wait_for(queue.get(), STREAM_PING_SECONDS)
            except asyncio.TimeoutError:
                yield ": ping\n\n"
                continue
            yield _sse(event, data)
            if event in ("done", "error"):
                return

    return StreamingResponse(events_out(), media_type="text/event-stream",
                             headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"})


@app.post("/api/v1/agents/{project_id}/chat")
async def public_chat(project_id: str, body: ChatRequest, x_trace_id: str | None = Header(default=None)):
    """Start a conversation (no conversation_id) or continue one, and get the agent's answer.
    Starting without a message returns the agent's greeting. With `"stream": true` the
    answer arrives as Server-Sent Events, so tool wait messages are received while the tool runs."""
    _project(project_id)
    args = dict(conversation_id=body.conversation_id, message=(body.message or "").strip() or None,
                trace_id=body.trace_id or x_trace_id, state=body.state, source="api")
    if body.stream:
        return _stream_chat(project_id, **args)
    try:
        return await conversations.turn(project_id, **args)
    except ConversationError as e:
        raise HTTPException(e.status, str(e))


@app.get("/api/v1/agents/{project_id}/conversations/{conversation_id}")
async def public_history(project_id: str, conversation_id: str):
    try:
        h = await conversations.history(project_id, conversation_id)
    except ConversationError as e:
        raise HTTPException(e.status, str(e))
    return {"conversation_id": conversation_id, "created": h["conversation"]["created"],
            "turns": [{"trace_id": t["trace_id"], "ts": t["ts"], "message": t["message"], "reply": t["reply"],
                       "status": t["status"], "error": t["error"], "state": t["detail"].get("state")}
                      for t in h["turns"]]}


@app.get("/api/projects/{project_id}/api-info")
def api_info(project_id: str):
    project = _project(project_id)
    return {"base_url": PUBLIC_BASE_URL, "path": f"/api/v1/agents/{project_id}/chat",
            "history_path": f"/api/v1/agents/{project_id}/conversations/{{conversation_id}}",
            "variables": project.get("variables", []), "state": initial_state(project)}


@app.get("/api/projects/{project_id}/tool-api")
def tool_api(project_id: str, format: str = "summary"):
    """The API contract the mock tools imply: a summary for the page, or a download
    (`openapi.json`, `openapi.yaml`, `md`)."""
    project = _project(project_id)
    if format == "summary":
        return {"tools": tool_spec.analyze(project)}
    if format == "json":
        body, media, ext = json.dumps(tool_spec.openapi(project), ensure_ascii=False, indent=2), "application/json", "openapi.json"
    elif format == "yaml":
        body = yaml.safe_dump(tool_spec.openapi(project), allow_unicode=True, sort_keys=False, width=120)
        media, ext = "application/yaml", "openapi.yaml"
    elif format == "md":
        body, media, ext = tool_spec.markdown(project), "text/markdown", "md"
    else:
        raise HTTPException(400, "format must be summary, json, yaml or md")
    return Response(body, media_type=f"{media}; charset=utf-8",
                    headers={"Content-Disposition": f'attachment; filename="{project_id}-tools.{ext}"'})


# ── request log ──────────────────────────────────────────────────────────────

def _ts(value: str | None, end: bool = False) -> float | None:
    if not value:
        return None
    try:
        d = datetime.fromisoformat(value)
    except ValueError:
        raise HTTPException(400, f"Bad date: {value}")
    if end and len(value) <= 10:  # a bare date includes the whole day
        return d.timestamp() + 86399.999
    return d.timestamp()


@app.get("/api/projects/{project_id}/requests")
def list_requests(project_id: str, trace_id: str = "", conversation_id: str = "", source: str = "", status: str = "",
                  q: str = "", date_from: str = "", date_to: str = "", limit: int = 100, offset: int = 0):
    _project(project_id)
    return request_log.search(project_id, trace_id=trace_id.strip(), conversation_id=conversation_id.strip(),
                              source=source, status=status, text=q.strip(), date_from=_ts(date_from),
                              date_to=_ts(date_to, end=True), limit=min(limit, 500), offset=offset)


@app.get("/api/projects/{project_id}/conversations/{conversation_id}")
async def conversation_detail(project_id: str, conversation_id: str):
    try:
        return await conversations.history(project_id, conversation_id)
    except ConversationError as e:
        raise HTTPException(e.status, str(e))


# ── scenario tests ───────────────────────────────────────────────────────────

class SuiteUpdate(BaseModel):
    settings: dict = {}
    scenarios: list[dict] = []
    tester_key: str | None = None


@app.get("/api/projects/{project_id}/tests")
def get_tests(project_id: str):
    project = _project(project_id)
    return {**testing.load_suite(project_id), "ops": testing.OPS, "key": testing.tester_key_status(project_id),
            "variables": project.get("variables", [])}


@app.put("/api/projects/{project_id}/tests")
def put_tests(project_id: str, body: SuiteUpdate):
    _project(project_id)
    testing.set_tester_key(project_id, body.tester_key)
    testing.save_suite(project_id, {"settings": body.settings, "scenarios": body.scenarios})
    return get_tests(project_id)


class RunRequest(BaseModel):
    scenario_ids: list[str] = []


@app.post("/api/projects/{project_id}/tests/run")
async def run_tests(project_id: str, body: RunRequest):
    project = _project(project_id)
    s = testing.load_suite(project_id)["settings"]
    if not (s["tester_model"] or s["judge_model"]):
        raise HTTPException(400, "Choose a tester model in the test settings first.")
    if testing.tester_key_status(project_id) == "none" and s["provider"] == "openrouter":
        raise HTTPException(400, "No key for the tester model: enter one in the test settings, or set the Reply key in ⚙ Models.")
    errors = validate(project)
    if errors:
        raise HTTPException(422, "The flow has problems: " + "; ".join(e["message"] for e in errors[:3]))
    try:
        run = test_runner.start(project_id, body.scenario_ids or None, project.get("updated_at", ""))
    except ValueError as e:
        raise HTTPException(400, str(e))
    return run


@app.get("/api/projects/{project_id}/tests/runs")
def list_runs(project_id: str):
    _project(project_id)
    return [{k: r.get(k) for k in ("id", "started", "finished", "status", "summary", "flow_version")}
            | {"count": len(r["results"]), "names": [x["name"] for x in r["results"]]}
            for r in test_runner.runs(project_id)]


@app.get("/api/projects/{project_id}/tests/runs/{run_id}")
def get_run(project_id: str, run_id: str):
    run = test_runner.get(project_id, run_id)
    if not run:
        raise HTTPException(404, "Run not found")
    return run
