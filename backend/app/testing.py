"""Scenario tests: written once, re-run after every change to the flow.

A scenario describes a conversation to try against the saved flow:

    {
      "id", "name",
      "mode": "simulated" | "scripted",
      "persona": "Give the father's name wrong once, then the right birth year, promise to pay on Friday",
      "script": ["Hello", "My father's name is Ahmet", ...],      # scripted mode: the customer's messages
      "state": {"customer_name": "Ali"},                            # starting state (overrides defaults)
      "greeting": true,                                             # the agent speaks first
      "max_turns": 10,
      "tester_model": "",                                           # empty: the suite's default model
      "criteria": ["The agent asks the father's name again after the wrong answer", ...],   # judged by an LLM
      "checks": [{"variable": "outcome", "op": "equals", "value": "promise_to_pay"}]       # exact, on the final state
    }

In "simulated" mode an LLM plays the customer from the persona until it says [END] or
`max_turns` is reached; in "scripted" mode the script is sent message by message. Then an
LLM judge grades the criteria against the transcript (with tool calls and state changes),
and the checks are compared against the final state. When a scenario fails or errors, the judge
model also reads the project's JSON and suggests why it didn't work and what to fix (nothing is
changed automatically). Every turn goes through the same
ConversationService as the public API, so it also shows up on the Requests page.

Stored in data/tests/<project>.json (scenarios + settings) and data/tests/<project>.runs.json.
"""

from __future__ import annotations

import asyncio
import json
import re
import secrets
import time
from typing import Any

import httpx

from app import models_config
from app.conversations import ConversationError, ConversationService
from app.store import DATA_DIR

TESTS_DIR = DATA_DIR / "tests"
TESTS_DIR.mkdir(parents=True, exist_ok=True)
MAX_RUNS_KEPT = 30
CONCURRENCY = 3
OPS = ["equals", "not_equals", "contains", "greater_than", "less_than", "is_empty", "not_empty"]

DEFAULT_SETTINGS = {"provider": "openrouter", "tester_model": "", "judge_model": "", "base_url": ""}


def _suite_path(project_id: str):
    return TESTS_DIR / f"{project_id}.json"


def _runs_path(project_id: str):
    return TESTS_DIR / f"{project_id}.runs.json"


def load_suite(project_id: str) -> dict:
    p = _suite_path(project_id)
    suite = json.loads(p.read_text(encoding="utf-8")) if p.exists() else {}
    return {"settings": {**DEFAULT_SETTINGS, **(suite.get("settings") or {})}, "scenarios": suite.get("scenarios") or []}


def clean_scenario(s: dict) -> dict:
    return {
        "id": s.get("id") or "sc_" + secrets.token_hex(4),
        "name": str(s.get("name") or "Untitled scenario").strip(),
        "mode": "scripted" if s.get("mode") == "scripted" else "simulated",
        "persona": str(s.get("persona") or ""),
        "script": [str(x) for x in (s.get("script") or []) if str(x).strip()],
        "state": s.get("state") if isinstance(s.get("state"), dict) else {},
        "greeting": bool(s.get("greeting", True)),
        "max_turns": max(1, min(int(s.get("max_turns") or 10), 40)),
        "tester_model": str(s.get("tester_model") or "").strip(),
        "criteria": [str(x).strip() for x in (s.get("criteria") or []) if str(x).strip()],
        "checks": [{"variable": c.get("variable", ""), "op": c.get("op") if c.get("op") in OPS else "equals",
                    "value": c.get("value", "")} for c in (s.get("checks") or []) if c.get("variable")],
    }


def save_suite(project_id: str, suite: dict) -> dict:
    out = {"settings": {k: str((suite.get("settings") or {}).get(k) or DEFAULT_SETTINGS[k]).strip()
                        for k in DEFAULT_SETTINGS},
           "scenarios": [clean_scenario(s) for s in suite.get("scenarios") or []]}
    if out["settings"]["provider"] not in models_config.PROVIDERS:
        out["settings"]["provider"] = "openrouter"
    _suite_path(project_id).write_text(json.dumps(out, ensure_ascii=False, indent=2), encoding="utf-8")
    return out


def delete_project(project_id: str) -> None:
    _suite_path(project_id).unlink(missing_ok=True)
    _runs_path(project_id).unlink(missing_ok=True)
    (models_config.SECRETS_DIR / f"{project_id}.tester.json").unlink(missing_ok=True)


# ── the tester's key ─────────────────────────────────────────────────────────

def _tester_key_path(project_id: str):
    return models_config.SECRETS_DIR / f"{project_id}.tester.json"


def set_tester_key(project_id: str, key: str | None) -> None:
    if not key:
        return
    p = _tester_key_path(project_id)
    if key == "__clear__":
        p.unlink(missing_ok=True)
    else:
        p.write_text(json.dumps({"key": key.strip()}), encoding="utf-8")


def tester_key_status(project_id: str) -> str:
    """'own' (a key for tests), 'reply' (falls back to the Reply role's key) or 'none'."""
    if _tester_key_path(project_id).exists():
        return "own"
    return "reply" if models_config.load_keys(project_id).get("reply") else "none"


def _tester_key(project_id: str) -> str:
    p = _tester_key_path(project_id)
    if p.exists():
        return json.loads(p.read_text(encoding="utf-8")).get("key") or "EMPTY"
    return models_config.load_keys(project_id).get("reply") or "EMPTY"


# ── LLM calls ────────────────────────────────────────────────────────────────

async def _chat(settings: dict, key: str, model: str, messages: list[dict], json_mode: bool = False) -> str:
    url = "https://openrouter.ai/api/v1" if settings["provider"] == "openrouter" else settings["base_url"]
    if not url:
        raise RuntimeError("Tests › settings: enter the server address of the tester model.")
    if not model:
        raise RuntimeError("Tests › settings: choose a tester / judge model.")
    body: dict[str, Any] = {"model": model, "messages": messages, "temperature": 0.3}
    if json_mode:
        body["response_format"] = {"type": "json_object"}
    async with httpx.AsyncClient(timeout=120) as c:
        r = await c.post(f"{url.rstrip('/')}/chat/completions", json=body,
                         headers={"Authorization": f"Bearer {key}"})
        if r.status_code >= 400 and json_mode:  # some models refuse response_format: retry without
            body.pop("response_format")
            r = await c.post(f"{url.rstrip('/')}/chat/completions", json=body,
                             headers={"Authorization": f"Bearer {key}"})
        if r.status_code >= 400:
            raise RuntimeError(f"Tester model error {r.status_code}: {r.text[:300]}")
        return (r.json()["choices"][0]["message"].get("content") or "").strip()


def _json(text: str) -> dict:
    m = re.search(r"\{.*\}", text, re.S)
    if not m:
        raise ValueError("no JSON object")
    return json.loads(m.group(0))


def _transcript(turns: list[dict], with_details: bool) -> str:
    lines = []
    for t in turns:
        if t.get("customer"):
            lines.append(f"CUSTOMER: {t['customer']}")
        if with_details:
            for tc in t.get("tool_calls") or []:
                lines.append(f"  [tool {tc['tool']}({json.dumps(tc.get('arguments'), ensure_ascii=False)}) "
                             f"-> {json.dumps(tc.get('result'), ensure_ascii=False)}]")
            for ch in t.get("state_changes") or []:
                lines.append(f"  [state {ch['key']}: {json.dumps(ch['from'], ensure_ascii=False)} -> "
                             f"{json.dumps(ch['to'], ensure_ascii=False)}]")
        for m in t.get("agent") or []:
            lines.append(f"AGENT: {m}")
    return "\n".join(lines)


SIMULATOR_PROMPT = """You are role-playing the CUSTOMER in a conversation with an AI agent, in order to test the agent.

Scenario you must play:
---
{persona}
---

Rules:
- Reply with ONLY the customer's next message: no quotes, no labels, no explanations.
- Write in the same language the agent uses. Keep it short and natural, like a real person on the phone or chat.
- Follow the scenario's steps in order. Don't reveal that this is a test. Don't help the agent more than the scenario says.
- When the scenario is complete, or the agent has ended the conversation, reply with exactly: [END]"""

JUDGE_PROMPT = """You are grading a conversation between an AI agent and a (simulated) customer.

Scenario the customer followed:
---
{persona}
---

Conversation (lines in [brackets] are tool calls and state changes made by the agent's system):
---
{transcript}
---

Final state:
{state}

Grade each criterion below strictly against what actually happened in the conversation.
Criteria:
{criteria}

Answer with a JSON object only:
{{"results": [{{"criterion": "<the criterion text>", "pass": true or false, "reason": "<one short sentence>"}}]}}"""


DIAGNOSIS_PROMPT = """A scenario test of an AI agent did not pass. Find out why, using the agent's definition, and say what to fix.

The agent's project JSON. "nodes" are the building blocks (policy = rule, observation = condition, tool = mock tool whose
"cases" are checked top to bottom, knowledge, canned = example reply, term = glossary, reply = fixed text);
"edges" connect them (rule-tool: may call it; condition-rule: the rule applies only when it holds; rule->rule: dependency;
rule-reply: the fixed text is the whole answer):
---
{project}
---

The test scenario:
---
{scenario}
---

What happened (lines in [brackets] are tool calls and state changes):
---
{transcript}
---

Final state:
{state}

What failed:
{failures}

Rules:
- Base every finding on something in the project JSON and the conversation. Don't invent nodes, tools or variables.
- The cause may also be the scenario itself (wrong expectation, unclear customer steps, too few turns) or something
  outside the project (model, server, key). Then say so instead of blaming the flow.
- If you can't tell, say what you can't tell.
- Write in the language of the scenario.

Answer with a JSON object only:
{{"summary": "<one or two sentences: what didn't work>",
"fixes": [{{"node_id": "<id of the node to change, or empty if it isn't a node>", "where": "<what to change: node title, agent instructions, variable, scenario...>",
"why": "<why it didn't work>", "suggestion": "<the concrete change, with new wording if it is text>"}}]}}"""


def _project_view(project: dict) -> dict:
    """The parts of a project that decide behaviour (no canvas positions, no model settings)."""
    return {"agent": project.get("agent"), "variables": project.get("variables", []),
            "nodes": [{k: n.get(k) for k in ("id", "type", "data")} for n in project.get("nodes", [])],
            "edges": [{k: e.get(k) for k in ("source", "target")} for e in project.get("edges", [])]}


def _failures(res: dict) -> str:
    if res.get("error"):
        return f"The test stopped with an error: {res['error']}"
    lines = [f"- Expectation: {c['criterion']} (judge: {c['reason']})" for c in res.get("criteria") or [] if not c["pass"]]
    lines += [f"- State check: {c['variable']} {c['op']} {c.get('value', '')!r}, actual: "
              f"{json.dumps(c.get('actual'), ensure_ascii=False, default=str)}"
              for c in res.get("checks") or [] if not c["pass"]]
    return "\n".join(lines)


def _check(c: dict, state: dict) -> dict:
    actual = state.get(c["variable"])
    want = c.get("value", "")
    op = c["op"]

    def num(x):
        try:
            return float(x)
        except (TypeError, ValueError):
            return None

    a_s = actual if isinstance(actual, str) else json.dumps(actual, ensure_ascii=False)
    if op in ("equals", "not_equals"):
        same = (num(actual) is not None and num(want) is not None and num(actual) == num(want)) or \
               str(a_s).strip().lower() == str(want).strip().lower() or \
               (isinstance(actual, bool) and str(want).strip().lower() in (("true", "yes", "1") if actual else ("false", "no", "0")))
        ok = same if op == "equals" else not same
    elif op == "contains":
        ok = str(want).lower() in str(a_s).lower()
    elif op in ("greater_than", "less_than"):
        a, w = num(actual), num(want)
        ok = a is not None and w is not None and (a > w if op == "greater_than" else a < w)
    elif op == "is_empty":
        ok = actual in (None, "", [], {}, 0, False)
    else:
        ok = actual not in (None, "", [], {})
    return {**c, "actual": actual, "pass": bool(ok)}


# ── running ──────────────────────────────────────────────────────────────────

class TestRunner:
    def __init__(self, convs: ConversationService) -> None:
        self.convs = convs
        self.live: dict[str, dict] = {}   # run id -> run (while running)

    def runs(self, project_id: str) -> list[dict]:
        p = _runs_path(project_id)
        saved = json.loads(p.read_text(encoding="utf-8")) if p.exists() else []
        live = [r for r in self.live.values() if r["project_id"] == project_id]
        ids = {r["id"] for r in live}
        return sorted(live + [r for r in saved if r["id"] not in ids], key=lambda r: r["started"], reverse=True)

    def get(self, project_id: str, run_id: str) -> dict | None:
        return next((r for r in self.runs(project_id) if r["id"] == run_id), None)

    def _persist(self, run: dict) -> None:
        p = _runs_path(run["project_id"])
        saved = json.loads(p.read_text(encoding="utf-8")) if p.exists() else []
        saved = [r for r in saved if r["id"] != run["id"]] + [run]
        saved = sorted(saved, key=lambda r: r["started"])[-MAX_RUNS_KEPT:]
        p.write_text(json.dumps(saved, ensure_ascii=False, default=str), encoding="utf-8")

    def start(self, project_id: str, scenario_ids: list[str] | None, project_updated_at: str = "") -> dict:
        suite = load_suite(project_id)
        scenarios = [s for s in suite["scenarios"] if not scenario_ids or s["id"] in scenario_ids]
        if not scenarios:
            raise ValueError("No scenarios to run.")
        run = {"id": "run_" + secrets.token_hex(5), "project_id": project_id, "started": time.time(),
               "finished": None, "status": "running", "flow_version": project_updated_at,
               "settings": suite["settings"],
               "results": [{"scenario_id": s["id"], "name": s["name"], "status": "queued", "scenario": s}
                           for s in scenarios]}
        self.live[run["id"]] = run
        asyncio.create_task(self._run(run))
        return run

    async def _run(self, run: dict) -> None:
        sem = asyncio.Semaphore(CONCURRENCY)

        async def one(res: dict) -> None:
            async with sem:
                await self._scenario(run, res)

        try:
            await asyncio.gather(*(one(r) for r in run["results"]))
        finally:
            run["finished"] = time.time()
            counts = [r["status"] for r in run["results"]]
            run["status"] = "passed" if all(c == "passed" for c in counts) else "failed"
            run["summary"] = {k: counts.count(k) for k in ("passed", "failed", "error")}
            self._persist(run)
            self.live.pop(run["id"], None)

    async def _scenario(self, run: dict, res: dict) -> None:
        sc, settings, pid = res["scenario"], run["settings"], run["project_id"]
        key = _tester_key(pid)
        res.update(status="running", turns=[], started=time.time())
        label = f"test: {sc['name']}"
        try:
            # First turn: the greeting, or the first customer message.
            first = None
            if sc["mode"] == "scripted":
                script = list(sc["script"])
                if not sc["greeting"]:
                    if not script:
                        raise RuntimeError("Scripted scenario without greeting needs at least one message.")
                    first = script.pop(0)
            elif not sc["greeting"]:
                first = await self._next_customer(settings, key, sc, [])
            r = await self.convs.turn(pid, conversation_id=None, message=first, state=sc["state"] or None,
                                      source="test", label=label, trace_id=f"{run['id']}:{sc['id']}:0")
            cid = res["conversation_id"] = r["conversation_id"]
            res["turns"].append(self._turn_view(first, r))

            for i in range(1, sc["max_turns"] + 1):
                if sc["mode"] == "scripted":
                    if not script:
                        break
                    msg = script.pop(0)
                else:
                    msg = await self._next_customer(settings, key, sc, res["turns"])
                    if msg is None:
                        break
                r = await self.convs.turn(pid, conversation_id=cid, message=msg, source="test",
                                          trace_id=f"{run['id']}:{sc['id']}:{i}")
                res["turns"].append(self._turn_view(msg, r))
            state = res["final_state"] = res["turns"][-1]["state"]

            res["checks"] = [_check(c, state) for c in sc["checks"]]
            res["criteria"] = await self._judge(settings, key, sc, res["turns"], state) if sc["criteria"] else []
            ok = all(c["pass"] for c in res["checks"]) and all(c["pass"] for c in res["criteria"])
            res["status"] = "passed" if ok else "failed"
        except (ConversationError, RuntimeError, ValueError, httpx.HTTPError) as e:
            res.update(status="error", error=str(e))
        except Exception as e:
            res.update(status="error", error=f"{type(e).__name__}: {e}")
        res["duration"] = round(time.time() - res["started"], 1)
        if res["status"] != "passed":
            await self._diagnose(settings, key, pid, res)

    async def _diagnose(self, settings: dict, key: str, project_id: str, res: dict) -> None:
        """Suggest fixes for a failed scenario. Never changes the verdict or the project."""
        sc = res["scenario"]
        res["diagnosing"] = True
        try:
            project = self.convs.get_project(project_id)
            turns = res.get("turns") or []
            model = settings["judge_model"] or sc["tester_model"] or settings["tester_model"]
            prompt = DIAGNOSIS_PROMPT.format(
                project=json.dumps(_project_view(project), ensure_ascii=False),
                scenario=json.dumps({k: v for k, v in sc.items() if k not in ("id", "tester_model")}, ensure_ascii=False),
                transcript=_transcript(turns, True) or "(no conversation took place)",
                state=json.dumps(turns[-1]["state"] if turns else {}, ensure_ascii=False),
                failures=_failures(res))
            data = _json(await _chat(settings, key, model, [{"role": "user", "content": prompt}], json_mode=True))
            titles = {n["id"]: (n.get("data") or {}).get("title") or (n.get("data") or {}).get("name") or n["id"]
                      for n in project.get("nodes", [])}
            fixes = []
            for f in data.get("fixes") or []:
                if not isinstance(f, dict):
                    continue
                nid = str(f.get("node_id") or "")
                fixes.append({"node_id": nid if nid in titles else "",
                              "where": str(titles.get(nid) or f.get("where") or ""),
                              "why": str(f.get("why") or ""), "suggestion": str(f.get("suggestion") or "")})
            summary = str(data.get("summary") or "")
            if not summary and not fixes:
                raise ValueError("empty answer")
            res["diagnosis"] = {"summary": summary, "fixes": fixes}
        except Exception as e:
            res["diagnosis"] = {"error": str(e) or type(e).__name__}
        finally:
            res["diagnosing"] = False

    @staticmethod
    def _turn_view(customer: str | None, r: dict) -> dict:
        return {"customer": customer, "agent": r["messages"], "tool_calls": r["tool_calls"],
                "state_changes": r["state_changes"], "state": r["state"], "request_id": r["request_id"],
                "duration_ms": r["duration_ms"]}

    async def _next_customer(self, settings: dict, key: str, sc: dict, turns: list[dict]) -> str | None:
        model = sc["tester_model"] or settings["tester_model"]
        msgs = [{"role": "system", "content": SIMULATOR_PROMPT.format(persona=sc["persona"] or "A regular customer.")}]
        for t in turns:   # from the customer's point of view: the agent is "user", the customer is "assistant"
            if t.get("customer"):
                msgs.append({"role": "assistant", "content": t["customer"]})
            if t.get("agent"):
                msgs.append({"role": "user", "content": "\n\n".join(t["agent"])})
        if len(msgs) == 1:
            msgs.append({"role": "user", "content": "(The conversation starts. Write the customer's first message.)"})
        elif msgs[-1]["role"] == "assistant":
            msgs.append({"role": "user", "content": "(The agent said nothing. Write the customer's next message, or [END].)"})
        text = await _chat(settings, key, model, msgs)
        text = text.strip().strip('"').strip()
        return None if not text or "[END]" in text.upper() else text

    async def _judge(self, settings: dict, key: str, sc: dict, turns: list[dict], state: dict) -> list[dict]:
        model = settings["judge_model"] or sc["tester_model"] or settings["tester_model"]
        prompt = JUDGE_PROMPT.format(
            persona=sc["persona"] or ("Scripted messages: " + " / ".join(sc["script"])),
            transcript=_transcript(turns, True), state=json.dumps(state, ensure_ascii=False, indent=1),
            criteria="\n".join(f"{i + 1}. {c}" for i, c in enumerate(sc["criteria"])))
        last_err = None
        for _ in range(2):
            try:
                data = _json(await _chat(settings, key, model, [{"role": "user", "content": prompt}], json_mode=True))
                got = data.get("results") or []
                out = []
                for i, crit in enumerate(sc["criteria"]):
                    g = got[i] if i < len(got) and isinstance(got[i], dict) else {}
                    out.append({"criterion": crit, "pass": g.get("pass") is True,
                                "reason": str(g.get("reason") or "No verdict from the judge.")})
                return out
            except (ValueError, KeyError) as e:
                last_err = e
        raise RuntimeError(f"The judge model didn't return valid JSON ({last_err}).")
