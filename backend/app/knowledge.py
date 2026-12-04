"""Knowledge bases: import JSON/CSV in a fixed format into Qdrant, search with payload filters.

File format (fixed):
  * `question` (required, text)   - what a customer might ask
  * `answer`   (required, text)   - the answer the agent may use
  * `id`       (optional)         - stable id; re-importing the same id updates the record
  * any other field/column        - a filterable payload field (text, number or true/false)

  JSON: a list of objects, or {"records": [...]}.
  CSV : a header row with the same names; UTF-8, comma or semicolon separated.
"""

from __future__ import annotations

import csv
import io
import json
import os
import re
import secrets
import uuid
from datetime import datetime
from typing import Any

import httpx
from qdrant_client import QdrantClient, models

from app.store import DATA_DIR

QDRANT_URL = os.environ.get("QDRANT_URL", "http://localhost:6333")
RESERVED = {"question", "answer", "id"}
FIELD_NAME = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*$")
OPS = {"eq", "neq", "in", "not_in", "gt", "gte", "lt", "lte"}
KB_DIR = DATA_DIR / "kbs"
KB_DIR.mkdir(parents=True, exist_ok=True)

EXAMPLE_JSON = json.dumps([
    {"id": "faq-1", "question": "I lost my card, what should I do?",
     "answer": "You can block your card right away from the mobile app.", "category": "card", "segment": "retail"},
    {"id": "faq-2", "question": "What is the interest rate on business loans?",
     "answer": "Please contact your corporate relationship manager for current rates.", "category": "loan", "segment": "corporate"},
], ensure_ascii=False, indent=2)
EXAMPLE_CSV = (
    "id,question,answer,category,segment\n"
    "faq-1,\"I lost my card, what should I do?\",You can block your card right away from the mobile app.,card,retail\n"
    "faq-2,What is the interest rate on business loans?,Please contact your corporate relationship manager for current rates.,loan,corporate\n"
)


def client() -> QdrantClient:
    return QdrantClient(url=QDRANT_URL, timeout=30)


# ── embeddings ───────────────────────────────────────────────────────────────

LEGACY_EMBEDDING = "https://openrouter.ai/api/v1|openai/text-embedding-3-small"


def signature(target: dict) -> str:
    return f"{target['url']}|{target['model']}"


def embed(texts: list[str], target: dict) -> list[list[float]]:
    """target: {url, model, key} from models_config.embedding_target (OpenAI-style /embeddings)."""
    headers = {"Authorization": f"Bearer {target['key']}"} if target.get("key") else {}
    vectors: list[list[float]] = []
    for i in range(0, len(texts), 64):
        r = httpx.post(f"{target['url']}/embeddings", headers=headers,
                       json={"model": target["model"], "input": texts[i:i + 64]}, timeout=60)
        if r.status_code >= 400:
            raise RuntimeError(f"Embedding request failed ({r.status_code}) at {target['url']}: {r.text[:200]}")
        vectors += [d["embedding"] for d in sorted(r.json()["data"], key=lambda d: d["index"])]
    return vectors


# ── metadata (one file per project) ─────────────────────────────────────────

def _meta_path(project_id: str):
    return KB_DIR / f"{project_id}.json"


def list_kbs(project_id: str) -> list[dict]:
    path = _meta_path(project_id)
    return json.loads(path.read_text(encoding="utf-8")) if path.exists() else []


def _save_kbs(project_id: str, kbs: list[dict]) -> None:
    _meta_path(project_id).write_text(json.dumps(kbs, ensure_ascii=False, indent=2), encoding="utf-8")


def get_kb(project_id: str, kb_id: str) -> dict:
    for kb in list_kbs(project_id):
        if kb["id"] == kb_id:
            return kb
    raise KeyError(kb_id)


def create_kb(project_id: str, name: str, description: str = "") -> dict:
    kb_id = f"kb-{secrets.token_hex(3)}"
    kb = {"id": kb_id, "name": name or "Knowledge base", "description": description,
          "collection": f"{project_id}--{kb_id}", "count": 0, "fields": {},
          "updated_at": datetime.now().isoformat(timespec="seconds")}
    # The collection is created on first import, sized for the embedding model in use.
    _save_kbs(project_id, list_kbs(project_id) + [kb])
    return kb


def delete_kb(project_id: str, kb_id: str) -> None:
    kb = get_kb(project_id, kb_id)
    try:
        client().delete_collection(kb["collection"])
    except Exception:
        pass
    _save_kbs(project_id, [k for k in list_kbs(project_id) if k["id"] != kb_id])


def delete_project_kbs(project_id: str) -> None:
    for kb in list_kbs(project_id):
        delete_kb(project_id, kb["id"])
    _meta_path(project_id).unlink(missing_ok=True)


# ── import ───────────────────────────────────────────────────────────────────

def _coerce(value: str) -> Any:
    v = value.strip()
    if v.lower() in ("true", "false"):
        return v.lower() == "true"
    if re.fullmatch(r"-?\d+", v):
        return int(v)
    if re.fullmatch(r"-?\d+\.\d+", v):
        return float(v)
    return v


def parse_file(filename: str, content: str) -> list[dict]:
    """Parse and check a file. Raises ValueError with a readable, line-specific message."""
    content = content.lstrip("﻿")
    if filename.lower().endswith(".json"):
        try:
            data = json.loads(content)
        except json.JSONDecodeError as e:
            raise ValueError(f"Could not read JSON (line {e.lineno}): {e.msg}")
        if isinstance(data, dict):
            data = data.get("records")
        if not isinstance(data, list):
            raise ValueError("JSON must be a list or {\"records\": [...]}.")
        rows = data
    elif filename.lower().endswith(".csv"):
        sample = content[:2000]
        delimiter = ";" if sample.count(";") > sample.count(",") else ","
        reader = csv.DictReader(io.StringIO(content), delimiter=delimiter)
        rows = [{k.strip(): _coerce(v or "") if k.strip() not in RESERVED else (v or "").strip()
                 for k, v in r.items() if k} for r in reader]
    else:
        raise ValueError("Only .json or .csv files can be imported.")

    records = []
    for i, row in enumerate(rows, 1):
        where = f"Record {i}"
        if not isinstance(row, dict):
            raise ValueError(f"{where} is not an object.")
        q, a = str(row.get("question") or "").strip(), str(row.get("answer") or "").strip()
        if not q or not a:
            raise ValueError(f"{where}: 'question' and 'answer' are required.")
        fields = {}
        for k, v in row.items():
            if k in RESERVED or v is None or v == "":
                continue
            if not FIELD_NAME.match(k):
                raise ValueError(f"{where}: invalid field name '{k}' (use letters, digits, _).")
            if isinstance(v, (dict, list)):
                raise ValueError(f"{where}: field '{k}' must be a single value (text, number, true/false).")
            fields[k] = v
        records.append({"id": str(row.get("id") or "").strip() or None, "question": q, "answer": a, "fields": fields})
    if not records:
        raise ValueError("The file has no records.")
    return records


def _field_type(values: list[Any]) -> str:
    if all(isinstance(v, bool) for v in values):
        return "boolean"
    if all(isinstance(v, int) and not isinstance(v, bool) for v in values):
        return "integer"
    if all(isinstance(v, (int, float)) and not isinstance(v, bool) for v in values):
        return "number"
    return "text"


SCHEMA = {"text": models.PayloadSchemaType.KEYWORD, "integer": models.PayloadSchemaType.INTEGER,
          "number": models.PayloadSchemaType.FLOAT, "boolean": models.PayloadSchemaType.BOOL}


def import_records(project_id: str, kb_id: str, records: list[dict], mode: str, target: dict) -> dict:
    kbs = list_kbs(project_id)
    kb = next(k for k in kbs if k["id"] == kb_id)
    qc = client()
    vectors = embed([f"{r['question']}\n{r['answer']}" for r in records], target)
    sig = signature(target)
    exists = qc.collection_exists(kb["collection"])
    if mode != "replace" and exists and kb.get("embedding", LEGACY_EMBEDDING) != sig:
        raise ValueError("This knowledge base was built with a different embedding model. Import with 'replace' instead.")
    if mode == "replace" or not exists:
        if exists:
            qc.delete_collection(kb["collection"])
        qc.create_collection(kb["collection"], vectors_config=models.VectorParams(
            size=len(vectors[0]) if vectors else 1, distance=models.Distance.COSINE))
        kb["fields"] = {}
    kb["embedding"] = sig
    points = []
    for r, vec in zip(records, vectors):
        key = r["id"] or r["question"]
        points.append(models.PointStruct(
            id=str(uuid.uuid5(uuid.NAMESPACE_URL, f"{kb['collection']}/{key}")), vector=vec,
            payload={"question": r["question"], "answer": r["answer"], "record_id": r["id"], **r["fields"]}))
    qc.upsert(kb["collection"], points=points, wait=True)

    # Field catalog: type + a few sample values, so the canvas can offer them as filters.
    seen: dict[str, list] = {}
    for r in records:
        for k, v in r["fields"].items():
            seen.setdefault(k, []).append(v)
    for k, values in seen.items():
        old = kb["fields"].get(k, {})
        ftype = _field_type(values + old.get("values", []))
        samples = sorted({str(v) for v in values} | set(map(str, old.get("values", []))))[:25]
        kb["fields"][k] = {"type": ftype, "values": samples}
        qc.create_payload_index(kb["collection"], field_name=k, field_schema=SCHEMA[ftype], wait=True)

    kb["count"] = qc.count(kb["collection"], exact=True).count
    kb["updated_at"] = datetime.now().isoformat(timespec="seconds")
    _save_kbs(project_id, kbs)
    return kb


def preview(project_id: str, kb_id: str, limit: int = 50) -> list[dict]:
    kb = get_kb(project_id, kb_id)
    if not client().collection_exists(kb["collection"]):
        return []
    points, _ = client().scroll(kb["collection"], limit=limit, with_payload=True, with_vectors=False)
    return [p.payload for p in points]


# ── search (used by the runner and the "test" button) ───────────────────────

def _cast(value: Any, ftype: str) -> Any:
    if ftype == "integer":
        return int(float(value))
    if ftype == "number":
        return float(value)
    if ftype == "boolean":
        return str(value).strip().lower() in ("true", "1", "evet", "yes")
    return str(value)


def build_filter(filters: list[dict], fields: dict) -> models.Filter | None:
    """filters: [{field, op, value}] with value already rendered to text."""
    must, must_not = [], []
    for f in filters:
        field, op, raw = f.get("field"), f.get("op", "eq"), f.get("value")
        if not field or raw is None or str(raw).strip() == "":
            continue  # empty value (e.g. state not set yet) -> filter is skipped
        ftype = fields.get(field, {}).get("type", "text")
        if op in ("in", "not_in"):
            vals = [_cast(v.strip(), ftype) for v in str(raw).split(",") if v.strip()]
            cond = models.FieldCondition(key=field, match=models.MatchAny(any=vals))
            (must if op == "in" else must_not).append(cond)
        elif op in ("gt", "gte", "lt", "lte"):
            must.append(models.FieldCondition(key=field, range=models.Range(**{op: float(raw)})))
        else:
            cond = models.FieldCondition(key=field, match=models.MatchValue(value=_cast(raw, ftype)))
            (must if op == "eq" else must_not).append(cond)
    if not must and not must_not:
        return None
    return models.Filter(must=must or None, must_not=must_not or None)


def search(kb: dict, query: str, filters: list[dict], top_k: int = 3, threshold: float = 0.3, *, target: dict) -> list[dict]:
    if not client().collection_exists(kb["collection"]):
        return []
    built_with = kb.get("embedding", LEGACY_EMBEDDING)
    if built_with != signature(target):
        raise RuntimeError(f"'{kb['name']}' was imported with {built_with.split('|')[-1]}; "
                           f"re-import it to search with {target['model']}.")
    vec = embed([query], target)[0]
    res = client().query_points(
        kb["collection"], query=vec, limit=int(top_k or 3),
        query_filter=build_filter(filters, kb.get("fields", {})),
        score_threshold=float(threshold or 0), with_payload=True)
    out = []
    for pt in res.points:
        payload = dict(pt.payload or {})
        payload.pop("record_id", None)
        out.append({**payload, "score": round(pt.score, 3)})
    return out
