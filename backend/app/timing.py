"""Per-turn step timings for the test chat.

Runs inside each project's Parlant process. Parlant already traces its work (spans, plus
`gen.request_completed` / `embed.request_completed` events that carry a duration); this
module listens to that tracer and appends one JSON line per step to `trace.jsonl` in the
runtime folder. The platform backend reads the file and groups the lines by trace id,
which Parlant also stamps on every session event, so each agent reply gets its own list.
"""

from __future__ import annotations

import json
import threading
import time
from contextlib import contextmanager
from pathlib import Path
from typing import Any

from parlant.core.tracer import LocalTracer

# Spans worth showing, with a plain-English name. Everything else is internal detail.
SPANS = {
    "compass.engine.process": "Whole turn",
    "compass.tool_runner.run": "Run tools",
    "persistence.find_similar_documents": "Vector search",
}

_lock = threading.Lock()
_path: Path | None = None
_tracer: LocalTracer | None = None
_decision_at: float | None = None   # when the rule decision being flushed was actually made


def _write(rec: dict) -> None:
    if _path is None:
        return
    line = json.dumps(rec, ensure_ascii=False, default=str)
    with _lock, open(_path, "a", encoding="utf-8") as f:
        f.write(line + "\n")


def _ctx(tracer: LocalTracer) -> tuple[str, str]:
    attrs = tracer._attributes.get()
    return str(attrs.get("session_id") or ""), tracer._trace_id.get()


# Innermost engine step -> plain words, used to say what an LLM call was for.
STEP_WORDS = [
    ("compass.rule_ranker.prefill", "warming the rule matcher"),
    ("compass.rule_ranker", "matching rules"),
    ("compass.rule_recaller", "recalling rules"),
    ("compass.rule_pruner", "pruning rules"),
    ("compass.rule_function_evaluator", "checking rule conditions"),
    ("compass.matcher", "matching rules"),
    ("compass.relational_resolver", "resolving rule relations"),
    ("compass.glossary_recaller", "glossary lookup"),
    ("compass.reviewer.review_tools", "reviewing tool calls"),
    ("compass.reviewer.review_message", "reviewing the reply"),
    ("compass.tool_runner", "running tools"),
    ("compass.responder", "writing the reply"),
    ("compass.compacter", "compacting history"),
]


def _where(tracer: LocalTracer | None) -> str:
    if tracer is None:
        return ""
    for span_name in reversed(tracer._spans.get().split("::")):
        for prefix, words in STEP_WORDS:
            if span_name.startswith(prefix):
                return words
    return ""


def record(kind: str, name: str, duration: float, **extra: Any) -> None:
    """Record a step that just finished (used for our own work, e.g. knowledge search)."""
    if _tracer is None:
        return
    session, trace = _ctx(_tracer)
    if session or trace:
        _write({"s": session, "t": trace, "k": kind, "n": name, "end": time.time(), "d": duration, **extra})


def save_rule_map(mapping: dict[str, str]) -> None:
    """Parlant rule id -> canvas node id, so a turn's chosen rules can be shown on the canvas."""
    if _path is not None:
        (_path.parent / "rules.json").write_text(json.dumps(mapping), encoding="utf-8")


def install(path: Path) -> None:
    global _path
    _path = path
    path.write_text("", encoding="utf-8")

    original_span = LocalTracer.span.__wrapped__  # the generator function under @contextmanager
    original_add_event = LocalTracer.add_event

    @contextmanager
    def span(self: LocalTracer, span_id: str, attributes: Any = {}):  # noqa: B006
        global _tracer
        _tracer = self
        with contextmanager(original_span)(self, span_id, attributes):
            if span_id not in SPANS:
                yield
                return
            start = time.time()
            try:
                yield
            finally:
                session, trace = _ctx(self)
                if session or trace:
                    _write({"s": session, "t": trace, "k": "span", "n": SPANS[span_id],
                            "end": time.time(), "d": time.time() - start})

    def add_event(self: LocalTracer, name: str, attributes: Any = {}) -> None:  # noqa: B006
        original_add_event(self, name, attributes)
        try:
            session, trace = _ctx(self)
            if not (session or trace):
                return
            a = dict(attributes or {})
            now = time.time()
            if name in ("gen.request_completed", "gen.request_failed"):
                _write({"s": session, "t": trace, "k": "llm", "n": a.get("schema.name", ""), "why": _where(self),
                        "model": a.get("model.name"), "end": now, "d": float(a.get("duration") or 0),
                        "failed": name.endswith("failed")})
            elif name in ("embed.request_completed", "embed.request_failed"):
                _write({"s": session, "t": trace, "k": "embed", "n": "Embedding",
                        "model": a.get("model.name"), "end": now, "d": float(a.get("duration") or 0)})
            elif name == "tool.called":
                _write({"s": session, "t": trace, "k": "tool_start", "n": a.get("tool_name"),
                        "id": a.get("tool_call_id"), "end": now, "d": 0})
            elif name in ("rule.selected", "rule.ruled_out"):
                _write({"s": session, "t": trace, "k": "rule", "n": a.get("title", ""), "rule": a.get("rule_id"),
                        "sel": name == "rule.selected", "why": a.get("rationale", ""),
                        "end": _decision_at or now, "d": 0})
            elif name in ("tool.result", "tool.error"):
                _write({"s": session, "t": trace, "k": "tool_end", "n": a.get("tool_name"),
                        "id": a.get("tool_call_id"), "end": now, "d": 0})
        except Exception:
            pass

    _patch_llm_calls()
    _patch_rule_decisions()
    LocalTracer.span = span  # type: ignore[method-assign]
    LocalTracer.add_event = add_event  # type: ignore[method-assign]


def _patch_llm_calls() -> None:
    """The reply and the rule matcher stream through ReactGenerator, and typed decisions go
    through the DecisionMaker; neither emits a timing event, so time them here."""
    from parlant.core.nlp.react import ReactGenerator

    original_attempt = ReactGenerator._stream_attempt

    async def _stream_attempt(self: Any, request: Any):  # one provider request
        start = time.time()
        why = _where(_tracer)
        ok = False
        first = None
        try:
            async for ev in original_attempt(self, request):
                if first is None and type(ev).__name__ in ("TextDelta", "ReasoningDelta", "ToolCallStarted"):
                    first = time.time() - start
                    if type(ev).__name__ == "TextDelta":
                        _mark_first_text()
                yield ev
            ok = True
        finally:
            _record_llm(why, getattr(self, "model", ""), time.time() - start, not ok, ttft=first)

    ReactGenerator._stream_attempt = _stream_attempt  # type: ignore[method-assign]

    try:
        from parlant.adapters.nlp.openrouter_service import OpenRouterDecisionMaker
    except ImportError:
        return
    original_decide = OpenRouterDecisionMaker.decide

    async def decide(self: Any, *args: Any, **kwargs: Any):
        start = time.time()
        why = _where(_tracer)
        ok = False
        try:
            result = await original_decide(self, *args, **kwargs)
            ok = True
            return result
        finally:
            _record_llm(why or "decision", getattr(self, "model_name", ""), time.time() - start, not ok, "decision")

    OpenRouterDecisionMaker.decide = decide  # type: ignore[method-assign]


def _patch_rule_decisions() -> None:
    """Parlant stages every rule decision and reports them all when the turn ends, which hides
    the round each rule came on in (before a tool call, after its result, ...). Stamp each
    decision when it's made, and report that time when it's flushed."""
    from dataclasses import dataclass, field

    from parlant.core.engines.compass import engine as engine_mod, matcher as matcher_mod
    from parlant.core.engines.compass.tracing import RuleDecision

    @dataclass(frozen=True)
    class TimedRuleDecision(RuleDecision):
        at: float = field(default_factory=time.time)

    matcher_mod.RuleDecision = TimedRuleDecision  # type: ignore[misc]

    def flush(self: Any, context: Any) -> None:
        global _decision_at
        try:
            for decision in context.state.matcher.pending_rule_decisions:
                _decision_at = getattr(decision, "at", None)
                self._compass_tracer.rule_decision(
                    decision.rule, selected=decision.selected, rationale=decision.rationale)
        finally:
            _decision_at = None
        context.state.matcher.pending_rule_decisions.clear()

    engine_mod.CompassEngine._flush_rule_decisions = flush  # type: ignore[method-assign]


def _mark_first_text() -> None:
    """The moment the reply's first words exist (time to first token for the turn)."""
    if _tracer is None:
        return
    session, trace = _ctx(_tracer)
    if session or trace:
        _write({"s": session, "t": trace, "k": "first", "n": "", "end": time.time(), "d": 0})


def _record_llm(why: str, model: str, duration: float, failed: bool, kind: str = "", ttft: float | None = None) -> None:
    if _tracer is None:
        return
    session, trace = _ctx(_tracer)
    if session or trace:
        _write({"s": session, "t": trace, "k": "llm", "n": kind, "why": why, "model": model,
                "end": time.time(), "d": duration, "failed": failed, "ttft": ttft})


# ── reading (platform backend side) ─────────────────────────────────────────

def _label_llm(r: dict) -> str:
    base = (r.get("n") or "").removesuffix("Schema")
    words = "".join(f" {c}" if c.isupper() else c for c in base).strip().lower()
    return "LLM · " + (r.get("why") or words or "call")


def _stages(recs: list[dict], rule_nodes: dict[str, str], t0: float) -> list[dict]:
    """Split a turn into the rounds the engine went through, in order: the rules that came on,
    then the tools called because of them; a rule that comes on after a tool starts a new round.
    A last round with no boxes marks the reply written after the final tool result.
    -> [{"at": seconds from the turn start, "rules": {node id: reason}, "tools": [names],
         "reply": True when the turn's answer went out in this round}]"""
    events = []
    for r in recs:
        if r["k"] == "rule" and r.get("sel") and r.get("rule") in rule_nodes:
            events.append((r["end"], 0, "rule", r))
        elif r["k"] == "tool_start":
            events.append((r["end"], 1, "tool", r))
        elif r["k"] == "reply" and r.get("node"):
            events.append((r["end"], 2, "fixed", r))
    if not events:
        return []
    events.sort(key=lambda x: (x[0], x[1]))
    stages: list[dict] = []
    cur: dict | None = None
    for at, _, kind, r in events:
        if cur is None or (kind in ("rule", "fixed") and cur["tools"]):
            cur = {"at": round(max(0.0, at - t0), 3), "rules": {}, "tools": [], "reply": False}
            stages.append(cur)
        if kind == "rule":
            cur["rules"].setdefault(rule_nodes[r["rule"]], r.get("why") or "")
        elif kind == "tool":
            if r["n"] not in cur["tools"]:
                cur["tools"].append(r["n"])
        else:
            for rid in r.get("rules") or []:
                cur["rules"].setdefault(rid, "Condition held (checked in code, no model)")
            cur["rules"].setdefault(r["node"], "Fixed reply sent word for word")
            cur["reply"] = True
    if not stages[-1]["reply"]:
        if stages[-1]["tools"]:
            stages.append({"at": None, "rules": {}, "tools": [], "reply": True})
        else:
            stages[-1]["reply"] = True
    return stages


def steps_for(path: Path, session_id: str) -> dict[str, dict]:
    """trace id -> {"total": seconds, "steps": [{kind, name, start, duration, model}]}"""
    if not path.exists():
        return {}
    # Some work (e.g. LLM calls run by background jobs) carries only the trace id,
    # so find the session's traces first, then take every line of those traces.
    recs_all = []
    for line in path.read_text(encoding="utf-8", errors="replace").splitlines():
        try:
            recs_all.append(json.loads(line))
        except ValueError:
            continue
    traces = {r["t"] for r in recs_all if r.get("s") == session_id and r.get("t")}
    by_trace: dict[str, list[dict]] = {}
    for r in recs_all:
        if r.get("t") in traces:
            by_trace.setdefault(r["t"], []).append(r)

    try:
        rule_nodes = json.loads((path.parent / "rules.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        rule_nodes = {}

    out: dict[str, dict] = {}
    for trace, recs in by_trace.items():
        # Rules Parlant chose this turn (canvas node id -> its reason).
        chosen = {rule_nodes[r["rule"]]: r.get("why") or "" for r in recs
                  if r["k"] == "rule" and r.get("sel") and r.get("rule") in rule_nodes}
        # Fixed replies sent before rule matching (greeting, rules decided in code): the reply
        # box and the rules that sent it take part in the turn too.
        for r in recs:
            if r["k"] == "reply" and r.get("node"):
                for rid in r.get("rules") or []:
                    chosen.setdefault(rid, "Condition held (checked in code, no model)")
                chosen.setdefault(r["node"], "Fixed reply sent word for word")
        turn = next((r for r in recs if r["k"] == "span" and r["n"] == "Whole turn"), None)
        steps = []
        open_tools: dict[str, dict] = {}
        for r in recs:
            k = r["k"]
            if k == "tool_start":
                open_tools[r.get("id") or r["n"]] = r
            elif k == "tool_end":
                st = open_tools.pop(r.get("id") or r["n"], None)
                if st:
                    steps.append({"kind": "tool", "name": f"Tool · {r['n']}", "end": r["end"], "d": r["end"] - st["end"]})
            elif k == "llm":
                steps.append({"kind": "llm", "name": _label_llm(r) + (" (failed)" if r.get("failed") else ""),
                              "end": r["end"], "d": r["d"], "model": r.get("model"),
                              **({"ttft": round(r["ttft"], 3)} if r.get("ttft") is not None else {})})
            elif k == "span" and r["n"] != "Whole turn":
                steps.append({"kind": "tool" if r["n"] == "Run tools" else "search", "name": r["n"], "end": r["end"], "d": r["d"]})
            elif k in ("embed", "kb", "reply"):
                steps.append({"kind": k, "name": r["n"], "end": r["end"], "d": r["d"], "model": r.get("model")})
        if not steps and not turn:
            continue
        t0 = (turn["end"] - turn["d"]) if turn else min(s["end"] - s["d"] for s in steps)
        for s in steps:
            s["start"] = round(max(0.0, s["end"] - s["d"] - t0), 3)
            s["duration"] = round(s.pop("d"), 3)
            s.pop("end")
        steps.sort(key=lambda s: s["start"])
        firsts = [r["end"] for r in recs if r["k"] == "first"]
        first_token = round(min(firsts) - t0, 3) if firsts else None
        out[trace] = {"total": round(turn["d"], 3) if turn else None, "first_token": first_token, "steps": steps,
                      "rules": chosen, "stages": _stages(recs, rule_nodes, t0)}
    return out
