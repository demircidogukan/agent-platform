"""Start, stop and watch each project's Parlant server process.

Nothing runs after a save: a project's process is built on demand when a test chat
starts (`ensure`), reused while the saved flow and model settings stay the same,
and stopped after IDLE_SECONDS without chat traffic.
"""

from __future__ import annotations

import asyncio
import hashlib
import json
import os
import shutil
import socket
import subprocess
import sys
import time
from dataclasses import dataclass, field
from pathlib import Path

import httpx

from app.store import BACKEND_DIR, RUNTIME_DIR

PORT_RANGE = range(8900, 8999)
TOOL_PORT_OFFSET = 400  # tool service port = port + 400  (9300-9399)
IDLE_SECONDS = 15 * 60
READY_TIMEOUT = 300
# Canvas-only fields: moving a box doesn't change the agent, so it doesn't rebuild it.
_VIEW_KEYS = {"position", "positionAbsolute", "measured", "width", "height", "selected", "dragging"}


def fingerprint(project: dict, model_keys: dict[str, str]) -> str:
    """What the running agent was built from: the saved flow, its knowledge bases,
    model settings and keys (hashed, never stored)."""
    p = {k: v for k, v in project.items() if k != "updated_at"}
    p["nodes"] = [{k: v for k, v in n.items() if k not in _VIEW_KEYS} for n in project.get("nodes", [])]
    blob = json.dumps([p, model_keys], sort_keys=True, ensure_ascii=False, default=str)
    return hashlib.sha256(blob.encode("utf-8")).hexdigest()


def _port_free(port: int) -> bool:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        return s.connect_ex(("127.0.0.1", port)) != 0


def _clear_runtime(workdir: Path) -> None:
    """Delete the last run's data but keep Parlant's caches (keyed by content), so
    only new or changed rules are indexed and embedded again."""
    def clear(folder: Path) -> None:
        for item in folder.iterdir() if folder.exists() else []:
            if item.name.startswith(("indexing_cache", "embedding_cache")):
                continue
            if item.is_dir():
                if item.name == "parlant-data":
                    clear(item)
                else:
                    shutil.rmtree(item, ignore_errors=True)
            else:
                try:
                    item.unlink()
                except OSError:
                    pass  # still held by another process

    clear(workdir)


@dataclass
class Running:
    project_id: str
    port: int
    proc: subprocess.Popen
    log_path: Path
    fingerprint: str = ""
    started_at: float = field(default_factory=time.time)
    last_used: float = field(default_factory=time.time)
    ready: bool = False


class ProcessManager:
    def __init__(self) -> None:
        self.running: dict[str, Running] = {}
        self._locks: dict[str, asyncio.Lock] = {}

    def _allocate(self) -> int:
        used = {r.port for r in self.running.values()}
        for port in PORT_RANGE:
            if port not in used and _port_free(port) and _port_free(port + TOOL_PORT_OFFSET):
                return port
        raise RuntimeError("No free port left.")

    async def ensure(self, project: dict, model_keys: dict[str, str]) -> Running:
        """Return a ready process for this exact flow: the running one if nothing
        changed since it was built, otherwise a fresh build. Waits until it serves."""
        fp = fingerprint(project, model_keys)
        async with self._locks.setdefault(project["id"], asyncio.Lock()):
            run = self.running.get(project["id"])
            if not run or run.fingerprint != fp or run.proc.poll() is not None:
                run = self.start(project, model_keys, fp)
            deadline = time.time() + READY_TIMEOUT
            while not run.ready:
                if run.proc.poll() is not None:
                    raise RuntimeError(self.log_tail(project["id"]) or "The agent process exited.")
                if time.time() > deadline:
                    raise RuntimeError("The agent didn't start in time.\n" + self.log_tail(project["id"]))
                await self._probe(run)
                if not run.ready:
                    await asyncio.sleep(0.3)
            run.last_used = time.time()
            return run

    async def reap_idle(self) -> None:
        """Stop processes nobody has chatted with for IDLE_SECONDS."""
        while True:
            await asyncio.sleep(60)
            now = time.time()
            for pid, run in list(self.running.items()):
                if run.ready and now - run.last_used > IDLE_SECONDS:
                    self.stop(pid)

    def start(self, project: dict, model_keys: dict[str, str], fp: str = "") -> Running:
        self.stop(project["id"])
        workdir = RUNTIME_DIR / project["id"]
        # A fresh runtime per build: old sessions belong to the old flow.
        _clear_runtime(workdir)
        workdir.mkdir(parents=True, exist_ok=True)
        project_file = workdir / "project.json"
        project_file.write_text(json.dumps(project, ensure_ascii=False), encoding="utf-8")
        port = self._allocate()
        log_path = workdir / "server.log"
        env = {**os.environ, "PYTHONPATH": str(BACKEND_DIR), "PYTHONIOENCODING": "utf-8", "PYTHONUTF8": "1"}
        env.pop("PARLANT_DASHBOARD_PROJECT_TOKEN", None)
        # Keys go through the environment only: never into project.json or the log.
        env["STUDIO_MODEL_KEYS"] = json.dumps(model_keys)
        log = open(log_path, "w", encoding="utf-8")
        proc = subprocess.Popen(
            [sys.executable, "-m", "app.runner", str(project_file), str(port), str(port + TOOL_PORT_OFFSET)],
            cwd=workdir, env=env, stdout=log, stderr=subprocess.STDOUT,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
        run = Running(project["id"], port, proc, log_path, fp)
        self.running[project["id"]] = run
        return run

    def stop(self, project_id: str) -> None:
        run = self.running.pop(project_id, None)
        if run and run.proc.poll() is None:
            run.proc.terminate()
            try:
                run.proc.wait(timeout=10)
            except subprocess.TimeoutExpired:
                run.proc.kill()

    def stop_all(self) -> None:
        for pid in list(self.running):
            self.stop(pid)

    def log_tail(self, project_id: str, lines: int = 25) -> str:
        run = self.running.get(project_id)
        if not run or not run.log_path.exists():
            return ""
        text = run.log_path.read_text(encoding="utf-8", errors="replace")
        return "\n".join(text.splitlines()[-lines:])

    async def status(self, project_id: str) -> dict:
        run = self.running.get(project_id)
        if not run:
            return {"status": "stopped"}
        if run.proc.poll() is not None:
            return {"status": "error", "log": self.log_tail(project_id)}
        await self._probe(run)
        return {
            "status": "running" if run.ready else "starting",
            "port": run.port,
            "seconds": int(time.time() - run.started_at),
        }

    async def _probe(self, run: Running) -> None:
        if run.ready:
            return
        try:
            async with httpx.AsyncClient(timeout=2) as c:
                r = await c.get(f"http://127.0.0.1:{run.port}/agents")
                run.ready = r.status_code == 200
        except httpx.HTTPError:
            pass

    def base_url(self, project_id: str) -> str | None:
        run = self.running.get(project_id)
        if not run or not run.ready or run.proc.poll() is not None:
            return None
        run.last_used = time.time()
        return f"http://127.0.0.1:{run.port}"
