"""Jinja2 for everything users type into the platform.

Users never write Python. They write:
  * templates  -> "Merhaba {{ state.customer_name }}"     (rendered to text)
  * expressions -> "state.wrong_count >= 2"                (evaluated to a value)

Both run in a sandbox, so a project can't reach the server's internals.
"""

from __future__ import annotations

import json
import unicodedata
from datetime import date, datetime, timedelta
from typing import Any

from jinja2 import StrictUndefined, TemplateSyntaxError, Undefined
from jinja2.sandbox import ImmutableSandboxedEnvironment


def normalize(value: Any) -> str:
    """Lenient compare for Turkish text: case, dotted/dotless i, accents, spaces."""
    text = str(value).replace("İ", "i").replace("I", "ı").lower().replace("ı", "i")
    text = unicodedata.normalize("NFKD", text)
    text = "".join(c for c in text if not unicodedata.combining(c))
    return " ".join(text.split())


def digits(value: Any) -> str:
    return "".join(c for c in str(value) if c.isdigit())


def _add_days(value: Any, days: int) -> str:
    d = value if isinstance(value, date) else date.fromisoformat(str(value))
    return (d + timedelta(days=int(days))).isoformat()


def _to_date(value: Any) -> date | None:
    try:
        return value if isinstance(value, date) else date.fromisoformat(str(value)[:10])
    except ValueError:
        return None


_env = ImmutableSandboxedEnvironment(undefined=Undefined, autoescape=False)
_env.filters.update(
    normalize=normalize,
    digits=digits,
    add_days=_add_days,
    to_date=_to_date,
    tojson=lambda v: json.dumps(v, ensure_ascii=False),
)

_strict_env = ImmutableSandboxedEnvironment(undefined=StrictUndefined, autoescape=False)
_strict_env.filters.update(_env.filters)


def base_context(state: dict | None = None, args: dict | None = None, **extra: Any) -> dict:
    today = date.today()
    return {
        "state": dict(state or {}),
        "args": dict(args or {}),
        "today": today.isoformat(),
        "today_weekday": today.strftime("%A"),
        "now": datetime.now().isoformat(timespec="seconds"),
        **extra,
    }


def placeholder_context(names) -> dict:
    """For text fixed when the agent is built (agent instructions, rule text, conditions):
    each state value becomes a pointer to the live value instead of its default, so a
    conversation that starts with other values (API / test `state`) isn't told the defaults.
    The live text comes from the per-turn retrievers in builder.py."""
    return base_context({n: f"[{n}: see current session state]" for n in names})


def render(template: str, context: dict) -> str:
    if not template or ("{{" not in template and "{%" not in template):
        return template or ""
    return _env.from_string(template).render(**context)


def evaluate(expression: str, context: dict) -> Any:
    expr = (expression or "").strip()
    if expr.startswith("{{") and expr.endswith("}}"):
        expr = expr[2:-2].strip()
    if not expr:
        return None
    return _env.compile_expression(expr, undefined_to_none=True)(**context)


def is_template(text: str | None) -> bool:
    return bool(text) and ("{{" in text or "{%" in text)


def check_template(text: str) -> str | None:
    try:
        _env.parse(text or "")
        return None
    except TemplateSyntaxError as e:
        return f"line {e.lineno}: {e.message}"


def check_expression(expr: str) -> str | None:
    expr = (expr or "").strip()
    if expr.startswith("{{") and expr.endswith("}}"):
        expr = expr[2:-2].strip()
    if not expr:
        return None
    try:
        _env.compile_expression(expr)
        return None
    except TemplateSyntaxError as e:
        return e.message or "invalid expression"


def parse_output(text: str) -> Any:
    """A rendered tool output: JSON if it parses, otherwise plain text."""
    stripped = text.strip()
    if stripped[:1] in "{[":
        try:
            return json.loads(stripped)
        except json.JSONDecodeError:
            pass
    return stripped
