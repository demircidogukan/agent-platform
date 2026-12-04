"""Turn a saved project (canvas JSON) into a live Parlant agent.

Runs inside a project's own Parlant process (see runner.py). Nothing here is
project-specific: every behavior comes from the project's nodes and edges.
"""

from __future__ import annotations

import time
from typing import Annotated, Any, Optional

import parlant.sdk as p

from app import timing
from app.conversations import WAIT_MESSAGE_KEY
from app.graph import PARAM_TYPES, Graph, initial_state, agent_of, terms_of
from app.templating import base_context, evaluate, is_template, parse_output, placeholder_context, render

STATE_KEY = "state"
WEIGHTS = {"low": p.Weight.LOW, "medium": p.Weight.MEDIUM, "high": p.Weight.HIGH}


# ── session state ────────────────────────────────────────────────────────────

class StateStore:
    def __init__(self, defaults: dict):
        self.defaults = defaults

    async def load(self, session: Any) -> dict:
        stored = await session.metadata.get(STATE_KEY) or {}
        return {**self.defaults, **stored}

    async def save(self, session: Any, state: dict) -> None:
        await session.metadata.set(STATE_KEY, state)


# ── tools ────────────────────────────────────────────────────────────────────

def make_tool(spec: dict, store: StateStore):
    """Create a Parlant tool from a tool node: its parameters become the function
    signature Parlant reads; its cases decide the mock output and state changes."""
    name = spec["name"]
    params = spec.get("parameters", [])
    cases = spec.get("cases", [])

    wait_message = (spec.get("wait_message") or "").strip()

    async def run(args: dict) -> p.ToolResult:
        session = p.Session.current
        state = await store.load(session)
        ctx = base_context(state, args)
        if wait_message:
            # Fixed text shown the moment the tool starts, before its result; no LLM involved.
            text = render(wait_message, ctx).strip()
            if text:
                await session.emit_message(text, metadata={WAIT_MESSAGE_KEY: name})
        chosen = None
        for case in cases:
            cond = (case.get("when") or "").strip()
            try:
                if not cond or evaluate(cond, ctx):
                    chosen = case
                    break
            except Exception as e:  # a broken condition should be visible, not fatal
                return p.ToolResult(data={"error": f"Condition error ({case.get('label') or cond}): {e}"})
        if chosen is None:
            return p.ToolResult(data={"error": "No mock output matches this input."})

        changed = False
        for upd in chosen.get("set_state", []):
            var = upd.get("variable")
            if var:
                ctx["state"][var] = evaluate(upd.get("value", ""), ctx)
                changed = True
        if changed:
            await store.save(session, ctx["state"])
        return p.ToolResult(data=parse_output(render(chosen.get("output", ""), ctx)))

    # Build the signature Parlant introspects: required params first.
    ordered = sorted(params, key=lambda prm: not prm.get("required", True))
    ns: dict[str, Any] = {"p": p, "Annotated": Annotated, "Optional": Optional, "_run": run}
    sig, collect = [], []
    for i, prm in enumerate(ordered):
        pname, ptype = prm["name"], PARAM_TYPES.get(prm.get("type", "string"), str)
        ns[f"_t{i}"] = ptype
        ns[f"_o{i}"] = p.ToolParameterOptions(
            source=prm.get("source") or "customer",
            description=prm.get("description") or None,
            display_name=prm.get("display_name") or None,
        )
        if prm.get("required", True):
            sig.append(f"{pname}: Annotated[_t{i}, _o{i}]")
        else:
            sig.append(f"{pname}: Annotated[Optional[_t{i}], _o{i}] = None")
        collect.append(f"{pname!r}: {pname}")
    src = (
        f"async def {name}({', '.join(sig)}) -> p.ToolResult:\n"
        f"    return await _run({{{', '.join(collect)}}})\n"
    )
    exec(compile(src, f"<tool {name}>", "exec", dont_inherit=True), ns)  # noqa: S102 - platform-generated signature only
    fn = ns[name]
    fn.__doc__ = spec.get("description", "")
    return p.tool(fn)


# ── knowledge ────────────────────────────────────────────────────────────────

def make_knowledge_retriever(node: dict, kb: dict, store: StateStore, embed_target: dict):
    """Semantic search in the node's Qdrant knowledge base, with payload filters
    whose values may use {{ state.* }}."""
    import asyncio

    from app import knowledge

    d = node["data"]

    async def retriever(ctx: p.RetrieverContext) -> p.RetrieverResult | None:
        msg = ctx.interaction.last_customer_message
        state = await store.load(ctx.session)
        jctx = base_context(state, last_message=msg.content if msg else "")
        query = render(d.get("query") or "", jctx).strip() or (msg.content if msg else "")
        if not query:
            return None
        filters = [{**f, "value": render(str(f.get("value", "")), jctx)} for f in d.get("filters", [])]
        started = time.time()
        try:
            hits = await asyncio.to_thread(
                knowledge.search, kb, query, filters, d.get("top_k") or 3, d.get("threshold") or 0.3,
                target=embed_target)
            timing.record("kb", f"Knowledge search · {kb['name']} (embedding + Qdrant)",
                          time.time() - started, hits=len(hits))
        except Exception as e:
            ctx.logger.error(f"Knowledge search failed: {e}")
            return None
        if not hits:
            return None
        return p.RetrieverResult(data={"knowledge_base": {"source": kb["name"], "results": hits}})

    return retriever


# ── rules ────────────────────────────────────────────────────────────────────

def make_expression_check(expression: str, store: StateStore):
    async def check(context: p.RuleEvaluationContext, rule) -> p.RuleEvaluation:
        state = await store.load(context.session)
        try:
            value = bool(evaluate(expression, base_context(state)))
            why = f"{expression} → {value}"
        except Exception as e:
            value, why = False, f"expression error: {e}"
        return p.RuleEvaluation(id=rule.id, is_relevant=value, reasoning=why)

    return check


def make_live_text_retriever(title: str, template: str, store: StateStore):
    """For rule text with {{ }}: give the model the text rendered with the live state."""
    async def retriever(ctx: p.RetrieverContext) -> p.RetrieverResult | None:
        state = await store.load(ctx.session)
        return p.RetrieverResult(data={"rule_with_current_values": {
            "rule": title, "text": render(template, base_context(state)),
        }})

    return retriever


def make_state_retriever(instructions: str | None, store: StateStore):
    async def retriever(ctx: p.RetrieverContext) -> p.RetrieverResult | None:
        state = await store.load(ctx.session)
        data: dict = {"session_state": state}
        if instructions:
            # The fixed instructions only point at state values; this is the text with this conversation's values.
            data["agent_instructions_with_current_values"] = render(instructions, base_context(state))
            data["note"] = ("Your instructions mention values marked 'see current session state': use the values "
                            "in agent_instructions_with_current_values and session_state for this conversation.")
        return p.RetrieverResult(data=data)

    return retriever


# ── rule state updates ───────────────────────────────────────────────────────
#
# A rule may update state whenever it applies ("When it applies, update state"),
# e.g. guardrail_hits = state.guardrail_hits + 1. Counted once per turn, however many
# times the rule is re-checked in that turn. A condition on that value (say
# guardrail_hits >= 3) with a fixed reply then answers in the same turn.

class RuleActions:
    def __init__(self, store: StateStore):
        self.store = store
        self.applied: dict[str, set[str]] = {}   # trace id -> rule node ids already applied
        self.changed: dict[str, dict] = {}       # trace id -> state after this turn's updates

    def handler(self, rid: str, updates: list[dict], also=None):
        async def handler(ctx, evaluation) -> None:
            if also is not None:
                await also(ctx, evaluation)
            trace = ctx.tracer.trace_id
            done = self.applied.setdefault(trace, set())
            if rid in done:
                return
            done.add(rid)
            session = p.Session.current
            jctx = base_context(await self.store.load(session))
            for upd in updates:
                var = upd.get("variable")
                if var:
                    try:
                        jctx["state"][var] = evaluate(upd.get("value", ""), jctx)
                    except Exception as e:
                        ctx.logger.error(f"State update of rule {rid} ({var}) failed: {e}")
            await self.store.save(session, jctx["state"])
            self.changed[trace] = dict(jctx["state"])
        return handler

    def finish(self, trace: str) -> dict | None:
        """The state this turn's rule updates left, if any; forgets the turn."""
        self.applied.pop(trace, None)
        return self.changed.pop(trace, None)


# ── fixed replies ────────────────────────────────────────────────────────────
#
# A fixed reply is sent word for word and replaces the model's answer for that turn.
#   - "on_start": the conversation's opening message (the greeting turn).
#   - tied to a rule decided in code (state checks): checked the moment the customer's
#     message is acknowledged, before rule matching, so no model is called at all.
#   - tied to a rule the AI judges: matching still runs, but writing the answer is skipped.

FIXED_REPLY_KEY = "fixed_reply"


class FixedReplies:
    def __init__(self, store: StateStore, actions: RuleActions):
        self.store = store
        self.actions = actions
        self.start: list[dict] = []                         # reply nodes sent on the greeting turn
        self.coded: list[tuple[str, dict, list[str]]] = []  # (expression, reply node, rule node ids), in canvas order
        self.pending: dict[str, list[dict]] = {}            # trace id -> replies of AI-matched rules

    @staticmethod
    def _state(ctx) -> dict:
        return dict(ctx.session.metadata.get(STATE_KEY) or {})

    @staticmethod
    def _already_sent(ctx, node_id: str) -> bool:
        for e in ctx.interaction.events:
            if e.kind == p.EventKind.MESSAGE and (e.metadata or {}).get(FIXED_REPLY_KEY) == node_id:
                return True
        return False

    async def _send(self, ctx, replies: list[dict], by: dict[str, list[str]] | None = None,
                    state: dict | None = None) -> bool:
        """Emit the first reply that may still be sent; True if one went out.
        `by`: reply node id -> canvas ids of the rules decided in code that sent it (so the
        canvas can light them: Parlant's rule matching never ran for this turn).
        `state`: the state to render with, when this turn changed it after the turn began."""
        from parlant.core.sessions import StatusEventData

        state = state or {**self.store.defaults, **self._state(ctx)}
        for node in replies:
            d = node["data"]
            if d.get("once") and self._already_sent(ctx, node["id"]):
                continue
            text = render(d.get("text") or "", base_context(state)).strip()
            if not text:
                continue
            started = time.time()
            await ctx.session_event_emitter.emit_message_event(
                trace_id=ctx.tracer.trace_id, data=text, metadata={FIXED_REPLY_KEY: node["id"]})
            await ctx.session_event_emitter.emit_status_event(
                trace_id=ctx.tracer.trace_id, data=StatusEventData(status="ready", data={"stage": "completed"}))
            timing.record("reply", "Fixed reply (no model)", time.time() - started,
                          node=node["id"], rules=(by or {}).get(node["id"], []))
            timing.record("first", "First word", 0.0)
            return True
        return False

    def _due(self, state: dict) -> tuple[list[dict], dict[str, list[str]]]:
        """Fixed replies whose state-check condition holds."""
        due, by = [], {}
        for expression, node, rule_ids in self.coded:
            try:
                if evaluate(expression, base_context(state)):
                    due.append(node)
                    by.setdefault(node["id"], rule_ids)
            except Exception:
                continue
        return due, by

    async def on_acknowledged(self, ctx, payload, exc):
        from parlant.core.engines.compass.hooks import CompassHookResult as R

        if ctx.interaction.last_customer_message is None:
            return R.BAIL if self.start and await self._send(ctx, self.start) else R.CALL_NEXT
        state = {**self.store.defaults, **self._state(ctx)}
        due, by = self._due(state)
        return R.BAIL if due and await self._send(ctx, due, by) else R.CALL_NEXT

    def matched_handler(self, replies: list[dict]):
        async def handler(ctx, evaluation) -> None:
            self.pending.setdefault(ctx.tracer.trace_id, []).extend(replies)
        return handler

    async def on_generating_messages(self, ctx, payload, exc):
        from parlant.core.engines.compass.hooks import CompassHookResult as R

        trace = ctx.tracer.trace_id
        due = self.pending.pop(trace, None)
        changed = self.actions.finish(trace)
        if due and await self._send(ctx, due, state=changed):
            return R.BAIL
        if changed:
            # A rule updated state while matching: state-check replies that just became
            # true (e.g. guardrail_hits >= 3) answer this turn instead of the next one.
            state = {**self.store.defaults, **changed}
            coded_due, by = self._due(state)
            if coded_due and await self._send(ctx, coded_due, by, state=state):
                return R.BAIL
        return R.CALL_NEXT

    def install(self, server: p.Server) -> None:
        from parlant.core.engines.compass.hooks import CompassHooks

        hooks = server.container[CompassHooks]
        hooks.on_acknowledged.insert(0, self.on_acknowledged)
        hooks.on_generating_messages.insert(0, self.on_generating_messages)


# ── build ────────────────────────────────────────────────────────────────────

async def build(server: p.Server, project: dict) -> p.Agent:
    g = Graph.from_project(project)
    defaults = initial_state(project)
    store = StateStore(defaults)
    ctx0 = placeholder_context(defaults)   # state values are filled in live, per conversation

    agent_node = agent_of(project)
    instructions = agent_node.get("instructions", "")
    agent = await server.create_agent(
        id="agent",
        name=render(agent_node.get("name", "Agent"), base_context(defaults)),
        instructions=render(instructions, ctx0),
        # Model tool öncesi kendi "kontrol ediyorum" cümlesini yazmaz; bekleme metni
        # her tool'un sabit wait_message'ından gelir (make_tool).
        preamble_config=p.PreambleConfiguration.discourage(),
    )

    for n in g.of_type("term"):
        for d in terms_of(n["data"]):
            synonyms = [s.strip() for s in (d.get("synonyms") or "").split(",") if s.strip()]
            await agent.create_term(name=d["name"], description=d["description"], synonyms=synonyms)

    tools = {n["id"]: make_tool(n["data"], store) for n in g.of_type("tool")}
    state_tools = [tools[n["id"]] for n in g.of_type("tool")
                   if any(c.get("set_state") for c in n["data"].get("cases", []))]

    canned = {}
    for n in g.of_type("canned"):
        d = n["data"]
        canned[n["id"]] = await agent.create_canned_response(
            template=d["template"], note=d.get("note", "") or "")

    knowledge_by_id = {n["id"]: n for n in g.of_type("knowledge")}
    kb_meta = project.get("_kbs", {})
    rules: dict[str, Any] = {}
    state_driven: set[str] = set()
    actions = RuleActions(store)
    fixed = FixedReplies(store, actions)
    fixed.start = [n for n in g.of_type("reply") if n["data"].get("on_start")]
    uses_fixed = bool(fixed.start)

    for n in g.rules_in_order():
        d, rid = n["data"], n["id"]
        common = dict(
            tools=[tools[t] for t in g.tools_of[rid]],
            canned_responses=[canned[c] for c in g.canned_of[rid]],
            dependencies=[rules[x] for x in g.deps_of[rid]],
            weight=WEIGHTS.get(d.get("weight") or ""),
        )
        replies = [g.nodes[x] for x in g.replies_of[rid]]
        coded = None  # the rule's condition as code, when no model is needed to decide it
        if n["type"] == "observation" and d.get("mode") == "expression":
            coded = d["expression"]
        elif n["type"] == "policy":
            deps = [g.nodes[x] for x in g.deps_of[rid]]
            if deps and all(x["type"] == "observation" and x["data"].get("mode") == "expression" for x in deps):
                coded = " and ".join(f"({x['data']['expression']})" for x in deps)
        if replies:
            uses_fixed = True
            if coded:
                lit = [rid, *(g.deps_of[rid] if n["type"] == "policy" else [])]
                fixed.coded.extend((coded, r, lit) for r in replies)
            else:
                common["on_matched"] = fixed.matched_handler(replies)
        updates = [u for u in d.get("set_state") or [] if u.get("variable")]
        if updates:
            uses_fixed = True  # its hook applies state-check replies the update switched on
            common["on_matched"] = actions.handler(rid, updates, also=common.get("on_matched"))
        if n["type"] == "observation":
            if d.get("mode") == "expression":
                rule = await agent.create_observation(
                    condition=d.get("condition") or d.get("title") or d["expression"],
                    title=d.get("title") or None,
                    evaluation_func=make_expression_check(d["expression"], store),
                    **common,
                )
                state_driven.add(rid)
            else:
                rule = await agent.create_observation(
                    condition=render(d["condition"], ctx0), title=d.get("title") or None, **common)
            text = d.get("condition", "")
        else:
            # A rule switched on only by exact state checks is on exactly while they hold:
            # decided in code, so the matching model never spends tokens on it. (A dependency
            # alone isn't enough: with few rules Parlant evaluates everything in one pass and
            # applies dependencies afterwards.)
            deps = [g.nodes[x] for x in g.deps_of[rid]]
            exact = deps and all(x["type"] == "observation" and x["data"].get("mode") == "expression"
                                 for x in deps)
            if exact:
                common["evaluation_func"] = make_expression_check(
                    " and ".join(f"({x['data']['expression']})" for x in deps), store)
            rule = await agent.create_policy(
                title=d.get("title") or None, content=render(d["content"], ctx0), **common)
            text = d.get("content", "")
        rules[rid] = rule

        if any(x in state_driven for x in g.deps_of[rid]):
            state_driven.add(rid)
        if rid in state_driven and state_tools:
            # Same-turn re-check right after a tool changed the state.
            await rule.reevaluate_after(*state_tools)
        if is_template(text):
            await rule.attach_retriever(
                make_live_text_retriever(d.get("title") or n["type"], text, store), id=f"live-{rid}")
        for k in g.knowledge_of[rid]:
            kn = knowledge_by_id[k]
            await rule.attach_retriever(
                make_knowledge_retriever(kn, kb_meta[kn["data"]["kb_id"]], store, project["_embed_target"]), id=f"kb-{rid}-{k}")

    timing.save_rule_map({str(r.id): rid for rid, r in rules.items()})
    if uses_fixed:
        fixed.install(server)

    for kn in g.of_type("knowledge"):
        if kn["id"] not in g.scoped_knowledge:
            kb = kb_meta[kn["data"]["kb_id"]]
            await agent.attach_retriever(make_knowledge_retriever(kn, kb, store, project["_embed_target"]), id=f"kb-{kn['id']}",
                                         title=kn["data"].get("title") or kb["name"],
                                         description="Qdrant knowledge base search")
    if defaults or is_template(instructions):
        await agent.attach_retriever(
            make_state_retriever(instructions if is_template(instructions) else None, store),
            id="session-state", title="Session state", description="Current state values of this conversation")
    return agent
