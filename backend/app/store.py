"""Projects are JSON files: data/projects/<id>.json. Templates live in app/templates."""

from __future__ import annotations

import json
import re
import secrets
from datetime import datetime
from pathlib import Path

from app.graph import migrate

BACKEND_DIR = Path(__file__).resolve().parents[1]
DATA_DIR = BACKEND_DIR / "data"
PROJECTS_DIR = DATA_DIR / "projects"
RUNTIME_DIR = DATA_DIR / "runtime"
TEMPLATES_DIR = Path(__file__).resolve().parent / "templates"
PROJECTS_DIR.mkdir(parents=True, exist_ok=True)
RUNTIME_DIR.mkdir(parents=True, exist_ok=True)

_ID = re.compile(r"^[a-z0-9-]{3,64}$")


def _path(project_id: str) -> Path:
    if not _ID.match(project_id):
        raise KeyError(project_id)
    return PROJECTS_DIR / f"{project_id}.json"


def blank_project(name: str, team: str) -> dict:
    return {
        "name": name,
        "team": team,
        "description": "",
        "agent": {"name": name, "instructions": "You are a helpful assistant. Reply in the customer's language."},
        "variables": [],
        "nodes": [],
        "edges": [],
    }


def list_templates() -> list[dict]:
    out = []
    for f in sorted(TEMPLATES_DIR.glob("*.json")):
        t = json.loads(f.read_text(encoding="utf-8"))
        out.append({"id": f.stem, "name": t["name"], "description": t.get("description", "")})
    return out


def create(name: str, team: str, template: str | None = None) -> dict:
    if template:
        f = TEMPLATES_DIR / f"{template}.json"
        if not re.match(r"^[a-z0-9-]+$", template) or not f.exists():
            raise KeyError(template)
        project = json.loads(f.read_text(encoding="utf-8"))
        project["name"], project["team"] = name or project["name"], team
    else:
        project = blank_project(name, team)
    migrate(project)
    project["id"] = _new_id(name)
    return save(project)


def _new_id(name: str) -> str:
    slug = re.sub(r"[^a-z0-9]+", "-", name.lower()).strip("-")[:40] or "project"
    return f"{slug}-{secrets.token_hex(3)}"


def import_project(data: dict) -> dict:
    """Save an exported project under a new id. Raises ValueError if it isn't a project."""
    def objects(key: str, required: tuple[str, ...] = ()) -> list[dict]:
        items = data.get(key, [])
        if not isinstance(items, list) or not all(
                isinstance(x, dict) and all(isinstance(x.get(k), str) for k in required) for x in items):
            raise ValueError(f"Not a project file: '{key}' is not in the expected format.")
        return items

    if not isinstance(data.get("name"), str) or not data["name"].strip() or "nodes" not in data:
        raise ValueError("Not a project file: 'name' and 'nodes' are required.")
    nodes = objects("nodes", ("id", "type"))
    if not all(isinstance(n.get("position"), dict) and isinstance(n.get("data"), dict) for n in nodes):
        raise ValueError("Not a project file: every node needs 'position' and 'data'.")
    for key in ("agent", "models"):
        if data.get(key) is not None and not isinstance(data[key], dict):
            raise ValueError(f"Not a project file: '{key}' is not in the expected format.")

    name = data["name"].strip()
    taken = {p["name"] for p in list_all()}
    unique, i = name, 2
    while unique in taken:
        unique, i = f"{name} ({i})", i + 1
    project = {**blank_project(unique, str(data.get("team") or "General")),
               "description": str(data.get("description") or ""),
               "variables": objects("variables"), "nodes": nodes, "edges": objects("edges", ("source", "target"))}
    if data.get("agent"):
        project["agent"] = data["agent"]
    else:
        del project["agent"]  # older exports keep the agent in a node; migrate() moves it
    if data.get("models"):
        project["models"] = data["models"]
    migrate(project)
    project["id"] = _new_id(unique)
    return save(project)


def save(project: dict) -> dict:
    project["updated_at"] = datetime.now().isoformat(timespec="seconds")
    _path(project["id"]).write_text(json.dumps(project, ensure_ascii=False, indent=2), encoding="utf-8")
    return project


def get(project_id: str) -> dict:
    path = _path(project_id)
    if not path.exists():
        raise KeyError(project_id)
    return migrate(json.loads(path.read_text(encoding="utf-8")))


def list_all() -> list[dict]:
    items = []
    for f in PROJECTS_DIR.glob("*.json"):
        pj = json.loads(f.read_text(encoding="utf-8"))
        items.append({k: pj.get(k) for k in ("id", "name", "team", "description", "updated_at")})
    return sorted(items, key=lambda x: (x["team"] or "", x["name"] or ""))


def delete(project_id: str) -> None:
    _path(project_id).unlink(missing_ok=True)
