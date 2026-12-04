"""The project model: what the canvas saves, how edges are read, and validation.

A project is plain JSON:

    {
      "id", "name", "team", "description",
      "agent": {"name", "instructions"},
      "variables": [{"name", "type", "default", "description"}],
      "nodes": [{"id", "type", "position", "data"}],   # React Flow nodes
      "edges": [{"id", "source", "target"}]
    }

Node types and their data (the agent itself is project["agent"], not a node):
    policy       {title, content, weight, set_state[]}
    observation  {title, mode: "llm"|"expression", condition, expression, set_state[]}
    tool         {name, description, wait_message, parameters[], cases[]}
    knowledge    {title, kb_id, top_k, threshold, query, filters: [{field, op, value}]}
    canned       {template, note}
    term         {title, terms: [{name, description, synonyms}]}   (older: one {name, description, synonyms})
    reply        {text, on_start, once}   sent word for word, no model involved

set_state on a rule: [{variable, value}] applied once per turn in which the rule applies
(e.g. count guardrail hits).

Edges mean (direction does not matter, except rule -> rule):
    tool  — policy/observation    the rule may call the tool
    observation — policy          the policy applies only when the observation holds
    rule  -> rule                 the target depends on the source
    policy/observation — canned   a style example for that rule
    policy/observation — reply    when that rule applies, this text is the whole answer
    knowledge — policy/observation  the Q&A is looked up only when that rule applies
    (unconnected knowledge is looked up on every turn)
"""

from __future__ import annotations

import json
import keyword
import re
from dataclasses import dataclass, field

from app.templating import check_expression, check_template

RULE_TYPES = {"policy", "observation"}
NODE_TYPES = {"policy", "observation", "tool", "knowledge", "canned", "term", "reply"}
IDENT = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*$")
PARAM_TYPES = {"string": str, "number": float, "integer": int, "boolean": bool}


def parse_default(var: dict):
    raw = var.get("default", "")
    kind = var.get("type", "string")
    if raw is None or raw == "":
        return {"number": 0, "integer": 0, "boolean": False, "json": None}.get(kind, "")
    try:
        if kind == "number":
            return float(raw)
        if kind == "integer":
            return int(raw)
        if kind == "boolean":
            return str(raw).strip().lower() in ("true", "1", "evet", "yes")
        if kind == "json":
            return json.loads(raw) if isinstance(raw, str) else raw
    except (ValueError, json.JSONDecodeError):
        return raw
    return raw if isinstance(raw, str) else json.dumps(raw)


def initial_state(project: dict) -> dict:
    return {v["name"]: parse_default(v) for v in project.get("variables", []) if v.get("name")}


@dataclass
class Graph:
    project: dict
    nodes: dict[str, dict] = field(default_factory=dict)
    tools_of: dict[str, list[str]] = field(default_factory=dict)        # rule -> tools
    deps_of: dict[str, list[str]] = field(default_factory=dict)         # rule -> rules it depends on
    canned_of: dict[str, list[str]] = field(default_factory=dict)       # rule -> canned
    knowledge_of: dict[str, list[str]] = field(default_factory=dict)    # rule -> knowledge
    replies_of: dict[str, list[str]] = field(default_factory=dict)      # rule -> fixed replies
    scoped_knowledge: set[str] = field(default_factory=set)

    @classmethod
    def from_project(cls, project: dict) -> "Graph":
        g = cls(project=project)
        g.nodes = {n["id"]: n for n in project.get("nodes", [])}
        for rid, n in g.nodes.items():
            if n["type"] in RULE_TYPES:
                g.tools_of[rid], g.deps_of[rid], g.canned_of[rid], g.knowledge_of[rid] = [], [], [], []
                g.replies_of[rid] = []
        for e in project.get("edges", []):
            a, b = g.nodes.get(e["source"]), g.nodes.get(e["target"])
            if not a or not b:
                continue
            ta, tb = a["type"], b["type"]
            pair = {ta, tb}
            if ta in RULE_TYPES and tb in RULE_TYPES:
                # A policy always depends on a connected observation, whichever way the
                # edge was drawn; otherwise the target depends on the source.
                if ta == "policy" and tb == "observation":
                    g.deps_of[a["id"]].append(b["id"])
                else:
                    g.deps_of[b["id"]].append(a["id"])
            elif "tool" in pair and pair & RULE_TYPES:
                rule, tool = (a, b) if ta in RULE_TYPES else (b, a)
                g.tools_of[rule["id"]].append(tool["id"])
            elif "canned" in pair and pair & RULE_TYPES:
                rule, canned = (a, b) if ta in RULE_TYPES else (b, a)
                g.canned_of[rule["id"]].append(canned["id"])
            elif "reply" in pair and pair & RULE_TYPES:
                rule, reply = (a, b) if ta in RULE_TYPES else (b, a)
                g.replies_of[rule["id"]].append(reply["id"])
            elif "knowledge" in pair and pair & RULE_TYPES:
                rule, kb = (a, b) if ta in RULE_TYPES else (b, a)
                g.knowledge_of[rule["id"]].append(kb["id"])
                g.scoped_knowledge.add(kb["id"])
        return g

    def of_type(self, t: str) -> list[dict]:
        return [n for n in self.nodes.values() if n["type"] == t]

    def rules_in_order(self) -> list[dict]:
        """Rules ordered so dependencies come first. Raises on a cycle."""
        order, state = [], {}

        def visit(rid: str, path: list[str]):
            if state.get(rid) == "done":
                return
            if state.get(rid) == "visiting":
                names = " → ".join(label(self.nodes[x]) for x in path + [rid])
                raise ValueError(f"Rules depend on each other in a loop: {names}")
            state[rid] = "visiting"
            for dep in self.deps_of.get(rid, []):
                visit(dep, path + [rid])
            state[rid] = "done"
            order.append(self.nodes[rid])

        for rid, n in self.nodes.items():
            if n["type"] in RULE_TYPES:
                visit(rid, [])
        return order


def agent_of(project: dict) -> dict:
    """The agent's settings. Older projects kept them in an 'agent' node."""
    if project.get("agent"):
        return project["agent"]
    for n in project.get("nodes", []):
        if n.get("type") == "agent":
            return n.get("data", {})
    return {}


def migrate(project: dict) -> dict:
    """Move a legacy agent node into project['agent']."""
    nodes = project.get("nodes", [])
    legacy = [n for n in nodes if n.get("type") == "agent"]
    if legacy:
        project.setdefault("agent", legacy[0].get("data", {}))
        ids = {n["id"] for n in legacy}
        project["nodes"] = [n for n in nodes if n["id"] not in ids]
        project["edges"] = [e for e in project.get("edges", []) if e["source"] not in ids and e["target"] not in ids]
    project.setdefault("agent", {"name": project.get("name", "Agent"), "instructions": ""})
    return project


def terms_of(data: dict) -> list[dict]:
    """The entries of a glossary node. Older projects stored a single term flat in data."""
    if isinstance(data.get("terms"), list):
        return data["terms"]
    if data.get("name") or data.get("description"):
        return [{"name": data.get("name", ""), "description": data.get("description", ""),
                 "synonyms": data.get("synonyms", "")}]
    return []


def label(node: dict) -> str:
    d = node.get("data", {})
    return d.get("title") or d.get("name") or (d.get("template") or d.get("text") or "")[:30] or node["type"]


def validate(project: dict, kbs: dict | None = None) -> list[dict]:
    """Return a list of {node_id, message}. Empty means the project can run."""
    errors: list[dict] = []

    def err(node_id: str | None, msg: str):
        errors.append({"node_id": node_id, "message": msg})

    var_names = set()
    for v in project.get("variables", []):
        name = v.get("name", "")
        if not IDENT.match(name or ""):
            err(None, f"Invalid state variable name: '{name}' (use letters, digits, _)")
        elif name in var_names:
            err(None, f"State variable defined twice: '{name}'")
        var_names.add(name)

    nodes = project.get("nodes", [])
    for n in nodes:
        if n.get("type") not in NODE_TYPES:
            err(n.get("id"), f"Unknown node type: {n.get('type')}")

    agent = agent_of(project)
    if not (agent.get("name") or "").strip():
        err(None, "Agent name can't be empty (Agent settings).")
    if not (agent.get("instructions") or "").strip():
        err(None, "Agent instructions can't be empty (Agent settings).")
    problem = check_template(agent.get("instructions") or "")
    if problem:
        err(None, f"Jinja error in agent instructions: {problem}")

    tool_names = set()
    for n in nodes:
        d, nid, t = n.get("data", {}), n.get("id"), n.get("type")

        def tmpl(key: str, title: str, required: bool = False):
            val = d.get(key) or ""
            if required and not val.strip():
                err(nid, f"{title} can't be empty.")
            problem = check_template(val)
            if problem:
                err(nid, f"Jinja error in {title.lower()}: {problem}")

        if t in RULE_TYPES:
            for u in d.get("set_state") or []:
                if u.get("variable") not in var_names:
                    err(nid, f"Unknown state variable '{u.get('variable')}' in 'When it applies, update state'.")
                problem = check_expression(u.get("value", ""))
                if problem:
                    err(nid, f"Invalid state update ({u.get('variable')}): {problem}")

        if t == "policy":
            tmpl("content", "Rule text", True)
        elif t == "observation":
            if d.get("mode") == "expression":
                if not (d.get("expression") or "").strip():
                    err(nid, "The condition is empty.")
                problem = check_expression(d.get("expression", ""))
                if problem:
                    err(nid, f"Error in the condition: {problem}")
            else:
                tmpl("condition", "Situation description", True)
        elif t == "canned":
            tmpl("template", "Example reply", True)
        elif t == "reply":
            tmpl("text", "Fixed reply", True)
            connected = any(nid in (e.get("source"), e.get("target")) for e in project.get("edges", []))
            if not d.get("on_start") and not connected:
                err(nid, "Connect it to a rule, or tick 'Send when the conversation starts'.")
        elif t == "term":
            entries = terms_of(d)
            if not entries:
                err(nid, "Add at least one term.")
            for i, x in enumerate(entries, 1):
                if not (x.get("name") or "").strip() or not (x.get("description") or "").strip():
                    err(nid, f"Term {i} needs a name and a description.")
        elif t == "knowledge":
            kb = (kbs or {}).get(d.get("kb_id") or "")
            if not kb:
                err(nid, "Pick a knowledge base for this node.")
            elif not kb.get("count"):
                err(nid, f"Knowledge base '{kb['name']}' is empty; import a file first.")
            tmpl("query", "Search text")
            for f in d.get("filters", []):
                if kb and f.get("field") not in kb.get("fields", {}):
                    err(nid, f"Filter field '{f.get('field')}' doesn't exist in this knowledge base.")
                if f.get("op", "eq") not in ("eq", "neq", "in", "not_in", "gt", "gte", "lt", "lte"):
                    err(nid, f"Invalid filter operator: {f.get('op')}")
                problem = check_template(str(f.get("value", "")))
                if problem:
                    err(nid, f"Jinja error in a filter value: {problem}")
        elif t == "tool":
            name = d.get("name", "")
            if not IDENT.match(name or "") or keyword.iskeyword(name):
                err(nid, f"Invalid tool name: '{name}' (e.g. verify_birth_year)")
            elif name in tool_names:
                err(nid, f"Two tools share the name '{name}'")
            tool_names.add(name)
            if not (d.get("description") or "").strip():
                err(nid, f"Tool '{name}' needs a description.")
            tmpl("wait_message", "Message shown while it runs")
            seen = set()
            for prm in d.get("parameters", []):
                pn = prm.get("name", "")
                if not IDENT.match(pn or "") or keyword.iskeyword(pn) or pn in seen:
                    err(nid, f"Tool '{name}': invalid or duplicate input name '{pn}'")
                seen.add(pn)
                if prm.get("type", "string") not in PARAM_TYPES:
                    err(nid, f"Invalid input type: {prm.get('type')}")
            cases = d.get("cases", [])
            if not cases:
                err(nid, f"Tool '{name}' needs at least one mock response.")
            for i, c in enumerate(cases, 1):
                problem = check_expression(c.get("when", ""))
                if problem:
                    err(nid, f"Tool '{name}', response {i}: error in the condition: {problem}")
                problem = check_template(c.get("output", ""))
                if problem:
                    err(nid, f"Tool '{name}', response {i}: Jinja error in the output: {problem}")
                for u in c.get("set_state", []):
                    if u.get("variable") not in var_names:
                        err(nid, f"Tool '{name}', response {i}: unknown state variable '{u.get('variable')}'")
                    problem = check_expression(u.get("value", ""))
                    if problem:
                        err(nid, f"Tool '{name}', response {i}: invalid state update: {problem}")

    try:
        Graph.from_project(project).rules_in_order()
    except ValueError as e:
        err(None, str(e))
    return errors
