"""Synchronous conversations with a project's agent, and the log of every request.

The public API (`POST /api/v1/agents/{project}/chat`) and the scenario tests both talk to
the agent through `ConversationService.turn`: it sends one customer message (or asks for
the greeting), waits until the agent is done, and returns the reply, tool calls, state and
the engine's steps. Every turn is written to `data/requests.db` (SQLite) so the Requests
page can filter them and replay a conversation step by step.

A conversation id is ours (`conv_…`) and maps to a Parlant session. Parlant sessions live
only as long as the agent process: when the flow or models change the agent is rebuilt
and older conversations can't continue (409).
"""

from __future__ import annotations

import asyncio
import json
import secrets
import sqlite3
import threading
import time
from typing import Any, Awaitable, Callable

import httpx

from app import timing
from app.graph import initial_state
from app.store import DATA_DIR, RUNTIME_DIR

DB_PATH = DATA_DIR / "requests.db"
TURN_TIMEOUT = 180
WAIT_MESSAGE_KEY = "wait_message"  # event metadata: a tool's fixed "while it runs" text

# Receives (event name, payload) while a turn runs; used by the streaming API.
OnEvent = Callable[[str, dict], None]


class ConversationError(Exception):
    def __init__(self, status: int, message: str):
        super().__init__(message)
        self.status = status


def simplify(e: dict) -> dict:
    """A Parlant event, reduced to what the UI and API callers need."""
    d = e.get("data") or {}
    out = {"id": e["id"], "offset": e["offset"], "kind": e["kind"], "source": e["source"],
           "trace": e.get("trace_id")}
    if e["kind"] == "message":
        out["text"] = d.get("message") if isinstance(d, dict) else str(d)
        chunks = d.get("chunks") if isinstance(d, dict) else None
        out["streaming"] = isinstance(chunks, list) and (not chunks or chunks[-1] is not None)
        out["wait"] = WAIT_MESSAGE_KEY in (e.get("metadata") or {})
    elif e["kind"] == "tool":
        out["tool_calls"] = [{
            "tool": (tc.get("tool_id") or "").split(":")[-1],
            "arguments": tc.get("arguments"),
            "result": (tc.get("result") or {}).get("data"),
        } for tc in d.get("tool_calls", [])]
    elif e["kind"] == "status":
        out["status"] = d.get("status")
    return out


# ── request log (SQLite) ─────────────────────────────────────────────────────

class RequestLog:
    def __init__(self, path=DB_PATH) -> None:
        self._lock = threading.Lock()
        self.db = sqlite3.connect(str(path), check_same_thread=False)
        self.db.row_factory = sqlite3.Row
        self.db.executescript("""
            CREATE TABLE IF NOT EXISTS conversations (
                id TEXT PRIMARY KEY, project_id TEXT, session_id TEXT, source TEXT,
                created REAL, last REAL, turns INTEGER DEFAULT 0, initial_state TEXT, label TEXT);
            CREATE TABLE IF NOT EXISTS requests (
                id TEXT PRIMARY KEY, project_id TEXT, conversation_id TEXT, trace_id TEXT, source TEXT,
                ts REAL, duration_ms INTEGER, status TEXT, http_status INTEGER,
                message TEXT, reply TEXT, error TEXT, detail TEXT);
            CREATE INDEX IF NOT EXISTS req_project_ts ON requests(project_id, ts);
            CREATE INDEX IF NOT EXISTS req_conv ON requests(conversation_id);
            CREATE INDEX IF NOT EXISTS req_trace ON requests(trace_id);
        """)

    def _exec(self, sql: str, args: tuple = ()) -> list[sqlite3.Row]:
        with self._lock:
            rows = self.db.execute(sql, args).fetchall()
            self.db.commit()
            return rows

    def new_conversation(self, project_id: str, session_id: str, source: str, state: dict, label: str = "") -> str:
        cid = "conv_" + secrets.token_hex(6)
        now = time.time()
        self._exec("INSERT INTO conversations VALUES (?,?,?,?,?,?,0,?,?)",
                   (cid, project_id, session_id, source, now, now, json.dumps(state, ensure_ascii=False), label))
        return cid

    def conversation(self, cid: str) -> dict | None:
        rows = self._exec("SELECT * FROM conversations WHERE id=?", (cid,))
        return dict(rows[0]) if rows else None

    def add(self, rec: dict) -> None:
        self._exec("INSERT INTO requests VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)", (
            rec["id"], rec["project_id"], rec.get("conversation_id"), rec.get("trace_id"), rec.get("source"),
            rec["ts"], rec.get("duration_ms"), rec["status"], rec.get("http_status"), rec.get("message"),
            rec.get("reply"), rec.get("error"), json.dumps(rec.get("detail") or {}, ensure_ascii=False, default=str)))
        if rec.get("conversation_id"):
            self._exec("UPDATE conversations SET last=?, turns=turns+1 WHERE id=?", (rec["ts"], rec["conversation_id"]))

    def search(self, project_id: str, *, trace_id: str = "", conversation_id: str = "", source: str = "",
               status: str = "", text: str = "", date_from: float | None = None, date_to: float | None = None,
               limit: int = 200, offset: int = 0) -> dict:
        where, args = ["project_id=?"], [project_id]
        if trace_id:
            where.append("trace_id LIKE ?"); args.append(f"%{trace_id}%")
        if conversation_id:
            where.append("conversation_id LIKE ?"); args.append(f"%{conversation_id}%")
        if source:
            where.append("source=?"); args.append(source)
        if status:
            where.append("status=?"); args.append(status)
        if text:
            where.append("(message LIKE ? OR reply LIKE ? OR error LIKE ?)"); args += [f"%{text}%"] * 3
        if date_from is not None:
            where.append("ts>=?"); args.append(date_from)
        if date_to is not None:
            where.append("ts<=?"); args.append(date_to)
        w = " AND ".join(where)
        total = self._exec(f"SELECT COUNT(*) AS n FROM requests WHERE {w}", tuple(args))[0]["n"]
        rows = self._exec(f"""SELECT id, conversation_id, trace_id, source, ts, duration_ms, status, http_status,
                              message, reply, error FROM requests WHERE {w} ORDER BY ts DESC LIMIT ? OFFSET ?""",
                          tuple(args) + (limit, offset))
        return {"total": total, "items": [dict(r) for r in rows]}

    def turns(self, cid: str) -> list[dict]:
        rows = self._exec("SELECT * FROM requests WHERE conversation_id=? ORDER BY ts", (cid,))
        out = []
        for r in rows:
            d = dict(r)
            d["detail"] = json.loads(d["detail"] or "{}")
            out.append(d)
        return out

    def delete_project(self, project_id: str) -> None:
        self._exec("DELETE FROM requests WHERE project_id=?", (project_id,))
        self._exec("DELETE FROM conversations WHERE project_id=?", (project_id,))


def _publish(raw: list[dict], after: int, sent: set[str], on_event: OnEvent, final: bool) -> None:
    """Report this turn's new tool calls and finished messages, in order, each once."""
    for e in raw:
        if e["offset"] <= after or e["id"] in sent:
            continue
        s = simplify(e)
        if s["kind"] == "message" and s["source"] == "ai_agent":
            if s["streaming"] and not final:
                return  # still being written: wait, so later events don't overtake it
            if s.get("text"):
                on_event("message", {"type": "wait" if s["wait"] else "reply", "text": s["text"]})
        elif s["kind"] == "tool":
            for tc in s["tool_calls"]:
                on_event("tool", tc)
        sent.add(e["id"])


# ── talking to the agent ─────────────────────────────────────────────────────

def _diff(a: dict, b: dict) -> list[dict]:
    return [{"key": k, "from": a.get(k), "to": b.get(k)} for k in {**a, **b}
            if json.dumps(a.get(k), sort_keys=True, default=str) != json.dumps(b.get(k), sort_keys=True, default=str)]


class ConversationService:
    """`ensure_agent(project_id) -> base url` builds/reuses the agent; `get_project` loads the saved flow."""

    def __init__(self, ensure_agent: Callable[[str], Awaitable[str]], base_url: Callable[[str], str | None],
                 get_project: Callable[[str], dict], log: RequestLog) -> None:
        self.ensure_agent = ensure_agent
        self.base_url = base_url
        self.get_project = get_project
        self.log = log

    async def _events(self, c: httpx.AsyncClient, base: str, sid: str) -> list[dict]:
        r = await c.get(f"{base}/sessions/{sid}/events", params={"min_offset": 0})
        if r.status_code == 404:
            raise ConversationError(409, "This conversation's agent was rebuilt (the flow or models changed) or "
                                         "stopped. Start a new conversation.")
        r.raise_for_status()
        return r.json()

    async def _state(self, c: httpx.AsyncClient, base: str, sid: str, defaults: dict) -> dict:
        s = await c.get(f"{base}/sessions/{sid}")
        stored = ((s.json().get("metadata") or {}).get("state")) if s.status_code == 200 else None
        return {**defaults, **(stored or {})}

    async def _wait_done(self, c: httpx.AsyncClient, base: str, sid: str, after: int,
                         on_event: OnEvent | None = None) -> list[dict]:
        """Wait until the agent has finished the turn that follows offset `after`."""
        deadline = time.time() + TURN_TIMEOUT
        sent: set[str] = set()
        while True:
            raw = await self._events(c, base, sid)
            new = [e for e in raw if e["offset"] > after]
            statuses = [(e.get("data") or {}).get("status") for e in new if e["kind"] == "status"]
            # Done once the agent is back to ready and it either worked on the turn or answered.
            # A fixed reply (e.g. a canned greeting) comes as acknowledged → message → ready,
            # with no "processing" in between.
            replied = any(e["kind"] == "message" and e["source"] == "ai_agent" for e in new)
            done = bool(statuses) and statuses[-1] in ("ready", "error", "cancelled") and \
                (replied or any(s in ("processing", "typing", "error") for s in statuses))
            if on_event:
                _publish(raw, after, sent, on_event, final=done)
            if done:
                return raw
            if time.time() > deadline:
                raise ConversationError(504, f"The agent didn't answer within {TURN_TIMEOUT} s.")
            try:
                await c.get(f"{base}/sessions/{sid}/events",
                            params={"min_offset": (raw[-1]["offset"] + 1) if raw else 0, "wait_for_data": 5},
                            timeout=10)
            except httpx.HTTPError:
                pass

    def _steps(self, project_id: str, sid: str, traces: list[str], node_titles: dict) -> dict:
        all_t = timing.steps_for(RUNTIME_DIR / project_id / "trace.jsonl", sid)
        steps, rules, total, first = [], [], 0.0, None
        offset = 0.0
        for t in traces:
            info = all_t.get(t)
            if not info:
                continue
            for s in info["steps"]:
                steps.append({**s, "start": round(s["start"] + offset, 3)})
            for nid, why in (info.get("rules") or {}).items():
                rules.append({"node_id": nid, "title": node_titles.get(nid, nid), "why": why})
            if first is None and info.get("first_token") is not None:
                first = round(info["first_token"] + offset, 3)
            span = info.get("total") or max((s["start"] + s["duration"] for s in info["steps"]), default=0)
            total += span
            offset += span
        return {"steps": steps, "rules": rules, "total": round(total, 3) if steps else None, "first_token": first}

    async def turn(self, project_id: str, *, conversation_id: str | None, message: str | None,
                   trace_id: str | None = None, state: dict | None = None, source: str = "api",
                   label: str = "", on_event: OnEvent | None = None) -> dict:
        """One request: start a conversation and/or send a message, wait for the agent's answer.
        `on_event` gets "start", then each "message" / "tool" as soon as it exists."""
        trace_id = trace_id or ("tr_" + secrets.token_hex(8))
        req_id = "req_" + secrets.token_hex(8)
        t0 = time.time()
        rec: dict[str, Any] = {"id": req_id, "project_id": project_id, "conversation_id": conversation_id,
                               "trace_id": trace_id, "source": source, "ts": t0, "message": message or ""}
        try:
            result = await self._turn(project_id, conversation_id, message, state, source, label, rec, on_event)
            rec.update(status="ok", http_status=200, duration_ms=int((time.time() - t0) * 1000),
                       reply=result["reply"], detail=result["_detail"])
            self.log.add(rec)
            out = {k: v for k, v in result.items() if not k.startswith("_")}
            return {"conversation_id": rec["conversation_id"], "trace_id": trace_id, "request_id": req_id,
                    **out, "duration_ms": rec["duration_ms"]}
        except ConversationError as e:
            rec.update(status="error", http_status=e.status, error=str(e), duration_ms=int((time.time() - t0) * 1000))
            self.log.add(rec)
            raise
        except Exception as e:  # agent build failures, HTTP errors…
            status = getattr(e, "status_code", 500)
            msg = getattr(e, "detail", None) or str(e) or type(e).__name__
            rec.update(status="error", http_status=status, error=msg, duration_ms=int((time.time() - t0) * 1000))
            self.log.add(rec)
            raise ConversationError(status, msg) from e

    async def _turn(self, project_id, conversation_id, message, state, source, label, rec, on_event=None) -> dict:
        project = self.get_project(project_id)
        defaults = initial_state(project)
        node_titles = {n["id"]: (n["data"].get("title") or n["data"].get("name") or n["id"]) for n in project["nodes"]}
        async with httpx.AsyncClient(timeout=30) as c:
            if conversation_id:
                conv = self.log.conversation(conversation_id)
                if not conv or conv["project_id"] != project_id:
                    raise ConversationError(404, f"Conversation {conversation_id} not found.")
                if state:
                    raise ConversationError(400, "`state` can only be set when a conversation starts.")
                if not message:
                    raise ConversationError(400, "`message` is required when continuing a conversation.")
                base = self.base_url(project_id)
                if not base:
                    raise ConversationError(409, "This conversation's agent has stopped (idle or rebuilt). "
                                                 "Start a new conversation.")
                sid = conv["session_id"]
                raw = await self._events(c, base, sid)
                after = raw[-1]["offset"] if raw else -1
                before = await self._state(c, base, sid, defaults)
            else:
                unknown = sorted(set(state or {}) - set(defaults))
                if unknown:
                    raise ConversationError(400, "Unknown state variables: " + ", ".join(unknown)
                                            + ". Known: " + ", ".join(sorted(defaults)))
                base = await self.ensure_agent(project_id)
                body = {"agent_id": "agent", "metadata": {"state": state}} if state else {"agent_id": "agent"}
                greet = "false" if message else "true"
                r = await c.post(f"{base}/sessions?allow_greeting={greet}", json=body)
                r.raise_for_status()
                sid = r.json()["id"]
                rec["conversation_id"] = self.log.new_conversation(project_id, sid, source, state or {}, label)
                after = -1
                before = {**defaults, **(state or {})}

            if on_event:
                on_event("start", {"conversation_id": rec["conversation_id"], "trace_id": rec["trace_id"],
                                   "request_id": rec["id"]})

            if message:
                r = await c.post(f"{base}/sessions/{sid}/events",
                                 json={"kind": "message", "source": "customer", "message": message})
                if r.status_code == 404:
                    raise ConversationError(409, "This conversation's agent was rebuilt. Start a new conversation.")
                r.raise_for_status()
                after = r.json()["offset"]

            raw = await self._wait_done(c, base, sid, after, on_event)
            after_state = await self._state(c, base, sid, defaults)

        new = [simplify(e) for e in raw if e["offset"] > after]
        msgs = [e["text"] for e in new if e["kind"] == "message" and e["source"] == "ai_agent" and e.get("text")]
        tools = [tc for e in new if e["kind"] == "tool" for tc in e["tool_calls"]]
        failed = [e for e in new if e["kind"] == "status" and e.get("status") == "error"]
        traces = list(dict.fromkeys(e["trace"] for e in new if e.get("trace")))
        # The step timings are written just after the reply: give them a moment.
        steps = self._steps(project_id, sid, traces, node_titles)
        for _ in range(10):
            if steps["total"] is not None or not traces:
                break
            await asyncio.sleep(0.3)
            steps = self._steps(project_id, sid, traces, node_titles)
        if failed and not msgs:
            raise ConversationError(502, "The agent failed while answering (see the server log).")
        detail = {"request": {"message": message, "state": state}, "messages": msgs, "tool_calls": tools,
                  "state_before": before, "state": after_state, "state_changes": _diff(before, after_state),
                  "events": new, "session_id": sid, **steps}
        return {"messages": msgs, "reply": "\n\n".join(msgs), "tool_calls": tools, "state": after_state,
                "state_changes": detail["state_changes"], "_detail": detail}

    async def history(self, project_id: str, cid: str) -> dict:
        conv = self.log.conversation(cid)
        if not conv or conv["project_id"] != project_id:
            raise ConversationError(404, f"Conversation {cid} not found.")
        conv["initial_state"] = json.loads(conv["initial_state"] or "{}")
        return {"conversation": conv, "turns": self.log.turns(cid)}
