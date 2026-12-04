"""Turns a project's mock tools into the API contract the real services must meet:
an OpenAPI 3.1 document and a Markdown hand-over for backend teams.

Each tool becomes `POST /tools/<name>`. Its inputs become the request body; every mock
case becomes a named response example (rendered with sample values), and the response
schema is inferred from those examples. What the mock reads from and writes to the
conversation state is listed too: that is logic the real API (or the platform) must own.
"""
from __future__ import annotations

import json
import re
from typing import Any

from app.graph import initial_state
from app.templating import base_context, evaluate, parse_output, render

JSON_TYPES = {"string": "string", "number": "number", "integer": "integer", "boolean": "boolean"}
_STATE_REF = re.compile(r"\bstate\.([A-Za-z_]\w*)")
_ARGS_REF = re.compile(r"\bargs\.([A-Za-z_]\w*)")


# ── helpers ──────────────────────────────────────────────────────────────────

def _tools(project: dict) -> list[dict]:
    return [n["data"] for n in project.get("nodes", []) if n.get("type") == "tool" and n.get("data", {}).get("name")]


def _texts(tool: dict) -> list[str]:
    out = [tool.get("wait_message") or ""]
    for case in tool.get("cases", []):
        out += [case.get("when") or "", case.get("output") or ""]
        out += [c.get("left") or "" for c in case.get("conditions", [])]
        out += [u.get("value") or "" for u in case.get("set_state", [])]
    return out


def _state_reads(tool: dict) -> list[str]:
    found: list[str] = []
    for text in _texts(tool):
        for name in _STATE_REF.findall(text):
            if name not in found:
                found.append(name)
    return found


def _state_writes(tool: dict) -> list[str]:
    found: list[str] = []
    for case in tool.get("cases", []):
        for upd in case.get("set_state", []):
            var = upd.get("variable")
            if var and var not in found:
                found.append(var)
    return found


def _coerce(value: Any, kind: str) -> Any:
    try:
        if kind == "integer":
            return int(float(value))
        if kind == "number":
            return float(value)
        if kind == "boolean":
            return str(value).lower() in ("true", "1", "yes")
    except (TypeError, ValueError):
        pass
    return value


def _sample(prm: dict) -> Any:
    kind = prm.get("type", "string")
    return {"number": 0.0, "integer": 0, "boolean": True}.get(kind, f"<{prm['name']}>")


def _other_value(description: str | None, value: str) -> str | None:
    """A value other than `value` from a description like "pending / passed / locked"."""
    text = description or ""
    if "/" not in text:
        return None
    text = text.split(":", 1)[-1]
    options = [o.strip() for o in text.split("/") if re.fullmatch(r"\s*[A-Za-z_][\w-]*\s*", o)]
    return next((o for o in options if o != str(value)), None)


def _case_inputs(tool: dict, case: dict, state: dict, variables: dict) -> tuple[dict, dict]:
    """Sample args and state for one case: placeholders, overridden by the values its
    `is` / `matches` / `is not` conditions ask for, so the example shows when the case applies."""
    var_types = {n: v.get("type", "string") for n, v in variables.items()}
    params = {p["name"]: p for p in tool.get("parameters", [])}
    args = {name: _sample(p) for name, p in params.items()}
    st = dict(state)
    for c in case.get("conditions", []):
        op, left = c.get("op"), c.get("left") or ""
        if op == "is_not" and left.startswith("state."):
            name = left[6:]
            if str(st.get(name)) == str(c.get("value", "")):
                other = _other_value(variables.get(name, {}).get("description"), c.get("value", ""))
                if other is not None:
                    st[name] = _coerce(other, var_types.get(name, "string"))
            continue
        if op not in ("is", "matches"):
            continue
        if left.startswith("args."):
            name = left[5:]
            args[name] = _coerce(c.get("value", ""), params.get(name, {}).get("type", "string"))
        elif left.startswith("state."):
            name = left[6:]
            st[name] = _coerce(c.get("value", ""), var_types.get(name, "string"))
    return args, st


def _render_output(case: dict, args: dict, state: dict) -> tuple[Any, str | None]:
    """The case's output as the agent would get it: state updates first, as at runtime."""
    template = case.get("output") or ""
    try:
        ctx = base_context(state, args)
        for upd in case.get("set_state", []):
            if upd.get("variable"):
                ctx["state"][upd["variable"]] = evaluate(upd.get("value", ""), ctx)
        return parse_output(render(template, ctx)), None
    except Exception as e:  # noqa: BLE001 - a broken template is reported, not fatal
        return template, f"Could not render the mock output: {e}"


def _schema_of(value: Any) -> dict:
    if isinstance(value, bool):
        return {"type": "boolean"}
    if isinstance(value, int):
        return {"type": "integer"}
    if isinstance(value, float):
        return {"type": "number"}
    if isinstance(value, str):
        return {"type": "string"}
    if value is None:
        return {}
    if isinstance(value, list):
        items: dict = {}
        for v in value:
            items = _merge(items, _schema_of(v))
        return {"type": "array", "items": items}
    if isinstance(value, dict):
        return {"type": "object", "properties": {k: _schema_of(v) for k, v in value.items()}}
    return {}


def _merge(a: dict, b: dict) -> dict:
    """Union of two inferred schemas (fields seen in any case)."""
    if not a:
        return b
    if not b:
        return a
    ta, tb = a.get("type"), b.get("type")
    if ta == tb == "object":
        props = dict(a.get("properties", {}))
        for k, v in b.get("properties", {}).items():
            props[k] = _merge(props.get(k, {}), v)
        return {"type": "object", "properties": props}
    if ta == tb == "array":
        return {"type": "array", "items": _merge(a.get("items", {}), b.get("items", {}))}
    if ta == tb:
        return a
    if {ta, tb} == {"integer", "number"}:
        return {"type": "number"}
    variants = [s for s in (a.get("anyOf") or [a]) + (b.get("anyOf") or [b])]
    unique: list[dict] = []
    for s in variants:
        if s not in unique:
            unique.append(s)
    return {"anyOf": unique}


def _required_everywhere(examples: list[Any]) -> list[str]:
    """Top-level fields present in every case's output."""
    dicts = [e for e in examples if isinstance(e, dict)]
    if not dicts or len(dicts) != len(examples):
        return []
    keys = list(dicts[0].keys())
    return [k for k in keys if all(k in d for d in dicts)]


# ── analysis ─────────────────────────────────────────────────────────────────

def analyze(project: dict) -> list[dict]:
    """Everything the exports need, per tool."""
    state = initial_state(project)
    variables = {v["name"]: v for v in project.get("variables", [])}
    out = []
    for tool in _tools(project):
        cases = []
        for case in tool.get("cases", []):
            args, st = _case_inputs(tool, case, state, variables)
            example, warning = _render_output(case, args, st)
            cases.append({
                "label": case.get("label") or "(unnamed case)",
                "when": (case.get("when") or "").strip(),
                "set_state": [{"variable": u.get("variable"), "value": u.get("value")}
                              for u in case.get("set_state", []) if u.get("variable")],
                "output_template": case.get("output") or "",
                "example_request": args,
                "example_response": example,
                "warning": warning,
            })
        schema: dict = {}
        for c in cases:
            schema = _merge(schema, _schema_of(c["example_response"]))
        required = _required_everywhere([c["example_response"] for c in cases])
        if required and schema.get("type") == "object":
            schema["required"] = required
        reads, writes = _state_reads(tool), _state_writes(tool)
        out.append({
            "name": tool["name"],
            "description": tool.get("description") or "",
            "parameters": tool.get("parameters", []),
            "cases": cases,
            "response_schema": schema,
            "state_reads": [{"name": n, **{k: variables.get(n, {}).get(k) for k in ("type", "description")}} for n in reads],
            "state_writes": [{"name": n, **{k: variables.get(n, {}).get(k) for k in ("type", "description")}} for n in writes],
        })
    return out


# ── OpenAPI ──────────────────────────────────────────────────────────────────

def _request_schema(params: list[dict]) -> dict:
    props, required = {}, []
    for prm in params:
        s: dict = {"type": JSON_TYPES.get(prm.get("type", "string"), "string")}
        if prm.get("description"):
            s["description"] = prm["description"]
        if prm.get("display_name"):
            s["title"] = prm["display_name"]
        props[prm["name"]] = s
        if prm.get("required", True):
            required.append(prm["name"])
    schema: dict = {"type": "object", "properties": props, "additionalProperties": False}
    if required:
        schema["required"] = required
    return schema


def _example_key(label: str, used: set) -> str:
    key = re.sub(r"[^A-Za-z0-9]+", "_", label).strip("_").lower() or "case"
    base, i = key, 2
    while key in used:
        key, i = f"{base}_{i}", i + 1
    used.add(key)
    return key


def openapi(project: dict) -> dict:
    tools = analyze(project)
    paths = {}
    for t in tools:
        used: set = set()
        examples = {}
        req_examples = {}
        for c in t["cases"]:
            key = _example_key(c["label"], used)
            desc = f"Mock applies when: `{c['when'] or 'always'}`"
            if c["set_state"]:
                desc += ". Mock then sets: " + ", ".join(f"`{u['variable']} = {u['value']}`" for u in c["set_state"])
            examples[key] = {"summary": c["label"], "description": desc, "value": c["example_response"]}
            if t["parameters"]:
                req_examples[key] = {"summary": c["label"], "value": c["example_request"]}
        op: dict = {
            "operationId": t["name"],
            "summary": t["description"] or t["name"],
            "tags": ["tools"],
            "responses": {"200": {"description": "Tool result, as the agent receives it.",
                                  "content": {"application/json": {"schema": t["response_schema"], "examples": examples}}}},
            "x-agent-state": {"reads": [s["name"] for s in t["state_reads"]],
                              "writes": [s["name"] for s in t["state_writes"]]},
        }
        if t["parameters"]:
            op["requestBody"] = {"required": True, "content": {"application/json": {
                "schema": _request_schema(t["parameters"]), "examples": req_examples}}}
        paths[f"/tools/{t['name']}"] = {"post": op}
    return {
        "openapi": "3.1.0",
        "info": {
            "title": f"{project.get('name') or project.get('id')} — tool APIs",
            "version": str(project.get("updated_at") or "draft"),
            "description": (
                "Generated from the agent's mock tools. Request bodies come from the tool inputs; responses are "
                "inferred from the mock outputs (one example per mock case). `x-agent-state` lists the conversation "
                "state each mock reads and changes: decide whether the real API receives/owns it."
            ),
        },
        "paths": paths,
    }


# ── Markdown ─────────────────────────────────────────────────────────────────

def _cell(text: Any) -> str:
    return str(text if text is not None else "").replace("|", "\\|").replace("\n", " ")


def markdown(project: dict) -> str:
    tools = analyze(project)
    name = project.get("name") or project.get("id")
    lines = [
        f"# {name}: tool APIs",
        "",
        "Generated from the agent's mock tools. Each tool needs a real endpoint; below is what the agent sends,",
        "what it expects back (one example per mock case) and which conversation state the mock uses.",
        "Response schemas are inferred from the mock outputs: review types, enums and optional fields.",
        "",
        "| Tool | Inputs | Cases | Reads state | Changes state |",
        "|---|---|---|---|---|",
    ]
    for t in tools:
        lines.append(f"| [`{t['name']}`](#{t['name'].lower()}) | {', '.join(p['name'] for p in t['parameters']) or '—'} | "
                     f"{len(t['cases'])} | {', '.join(s['name'] for s in t['state_reads']) or '—'} | "
                     f"{', '.join(s['name'] for s in t['state_writes']) or '—'} |")
    for t in tools:
        lines += ["", "---", "", f"## {t['name']}", "", t["description"] or "_No description._", "",
                  f"`POST /tools/{t['name']}`", "", "### Request", ""]
        if t["parameters"]:
            lines += ["| Field | Type | Required | Description |", "|---|---|---|---|"]
            for p in t["parameters"]:
                lines.append(f"| `{p['name']}` | {p.get('type', 'string')} | {'yes' if p.get('required', True) else 'no'} | "
                             f"{_cell(p.get('description'))} |")
        else:
            lines.append("No inputs (the agent calls it without arguments; identify the customer from context).")
        if t["state_reads"] or t["state_writes"]:
            lines += ["", "### Conversation state", "",
                      "The mock decides with / updates these values. The real API either needs them as input "
                      "(e.g. who the customer is) or owns this logic itself.", "",
                      "| Variable | Used as | Type | Description |", "|---|---|---|---|"]
            writes = {s["name"] for s in t["state_writes"]}
            reads = {s["name"] for s in t["state_reads"]}
            for s in t["state_reads"] + [w for w in t["state_writes"] if w["name"] not in reads]:
                use = " + ".join(x for x, on in (("read", s["name"] in reads), ("changed", s["name"] in writes)) if on)
                lines.append(f"| `{s['name']}` | {use} | {s.get('type') or ''} | {_cell(s.get('description'))} |")
        lines += ["", "### Response schema (inferred)", "", "```json", json.dumps(t["response_schema"], ensure_ascii=False, indent=2), "```",
                  "", "### Cases", ""]
        for i, c in enumerate(t["cases"], 1):
            lines += [f"**{i}. {c['label']}**", "", f"- When: `{c['when'] or 'always (fallback)'}`"]
            if c["set_state"]:
                lines.append("- Changes state: " + ", ".join(f"`{u['variable']} = {u['value']}`" for u in c["set_state"]))
            if c["warning"]:
                lines.append(f"- ⚠ {c['warning']}")
            if t["parameters"]:
                lines += ["", "Request:", "```json", json.dumps(c["example_request"], ensure_ascii=False, indent=2), "```"]
            lines += ["", "Response:", "```json", json.dumps(c["example_response"], ensure_ascii=False, indent=2), "```", ""]
    return "\n".join(lines).rstrip() + "\n"
