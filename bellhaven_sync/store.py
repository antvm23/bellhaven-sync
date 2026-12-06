"""SQLite state: proposals and their decisions survive across daily runs.

Idempotency rule: a proposal's `key` encodes the account(s) and the target value.
Once a key is decided (applied / rejected), later runs never re-propose it. If the
website later changes the target value, the key changes and a new proposal appears.
"""
from __future__ import annotations

import json
import sqlite3
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional

from . import config

DECIDED = ("applied", "rejected")

SCHEMA = """
CREATE TABLE IF NOT EXISTS runs (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  started_at TEXT NOT NULL,
  finished_at TEXT,
  stats TEXT,
  warnings TEXT
);
CREATE TABLE IF NOT EXISTS proposals (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  key TEXT UNIQUE NOT NULL,
  kind TEXT NOT NULL,
  priority INTEGER NOT NULL,
  payload TEXT NOT NULL,
  status TEXT NOT NULL DEFAULT 'pending',   -- pending | applied | rejected | failed | conflict | stale
  first_run INTEGER,
  last_run INTEGER,
  decided_at TEXT,
  decided_by TEXT,
  reason TEXT,
  progress TEXT,                            -- executor checkpoint (refs, completed ops)
  result TEXT,
  error TEXT
);
"""


def now() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M:%SZ")


class Store:
    def __init__(self, path: Path = config.DB_PATH):
        Path(path).parent.mkdir(parents=True, exist_ok=True)
        self.db = sqlite3.connect(str(path), check_same_thread=False)
        self.db.row_factory = sqlite3.Row
        self.db.executescript(SCHEMA)

    # runs
    def start_run(self) -> int:
        cur = self.db.execute("INSERT INTO runs (started_at) VALUES (?)", (now(),))
        self.db.commit()
        return cur.lastrowid

    def finish_run(self, run_id: int, stats: Dict[str, Any], warnings: List[str]) -> None:
        self.db.execute("UPDATE runs SET finished_at=?, stats=?, warnings=? WHERE id=?",
                        (now(), json.dumps(stats), json.dumps(warnings), run_id))
        self.db.commit()

    def last_run(self) -> Optional[Dict[str, Any]]:
        r = self.db.execute("SELECT * FROM runs WHERE finished_at IS NOT NULL ORDER BY id DESC LIMIT 1").fetchone()
        if not r:
            return None
        d = dict(r)
        d["stats"] = json.loads(d["stats"] or "{}")
        d["warnings"] = json.loads(d["warnings"] or "[]")
        return d

    # proposals
    def upsert(self, run_id: int, p: Dict[str, Any]) -> str:
        """Returns 'new', 'refreshed' or 'already_decided'."""
        row = self.db.execute("SELECT status FROM proposals WHERE key=?", (p["key"],)).fetchone()
        if row is None:
            self.db.execute(
                "INSERT INTO proposals (key, kind, priority, payload, first_run, last_run) VALUES (?,?,?,?,?,?)",
                (p["key"], p["kind"], p["priority"], json.dumps(p), run_id, run_id))
            return "new"
        if row["status"] in DECIDED:
            self.db.execute("UPDATE proposals SET last_run=? WHERE key=?", (run_id, p["key"]))
            return "already_decided"
        # pending / stale / conflict / failed: refresh evidence, back to the queue
        self.db.execute("UPDATE proposals SET payload=?, priority=?, status='pending', last_run=?, error=NULL WHERE key=?",
                        (json.dumps(p), p["priority"], run_id, p["key"]))
        return "refreshed"

    def mark_stale(self, run_id: int) -> int:
        """Pending proposals the latest run no longer produces (CRM or site changed)."""
        cur = self.db.execute(
            "UPDATE proposals SET status='stale' WHERE status IN ('pending','conflict','failed') AND last_run < ?", (run_id,))
        return cur.rowcount

    def commit(self) -> None:
        self.db.commit()

    def get(self, pid: int) -> Optional[Dict[str, Any]]:
        r = self.db.execute("SELECT * FROM proposals WHERE id=?", (pid,)).fetchone()
        return self._row(r) if r else None

    def list(self, status: Optional[str] = None, kind: Optional[str] = None) -> List[Dict[str, Any]]:
        q, args = "SELECT * FROM proposals WHERE 1=1", []
        if status:
            q += " AND status=?"
            args.append(status)
        if kind:
            q += " AND kind=?"
            args.append(kind)
        q += " ORDER BY priority, json_extract(payload,'$.title'), id"
        return [self._row(r) for r in self.db.execute(q, args).fetchall()]

    def counts(self) -> Dict[str, int]:
        return {r["status"]: r["n"] for r in self.db.execute("SELECT status, COUNT(*) n FROM proposals GROUP BY status")}

    def kind_counts(self, status: str) -> Dict[str, int]:
        return {r["kind"]: r["n"] for r in self.db.execute(
            "SELECT kind, COUNT(*) n FROM proposals WHERE status=? GROUP BY kind", (status,))}

    def set_status(self, pid: int, status: str, **fields) -> None:
        sets = ["status=?"]
        args: List[Any] = [status]
        for k, v in fields.items():
            sets.append(f"{k}=?")
            args.append(json.dumps(v) if isinstance(v, (dict, list)) else v)
        args.append(pid)
        self.db.execute(f"UPDATE proposals SET {', '.join(sets)} WHERE id=?", args)
        self.db.commit()

    def save_progress(self, pid: int, progress: Dict[str, Any]) -> None:
        self.db.execute("UPDATE proposals SET progress=? WHERE id=?", (json.dumps(progress), pid))
        self.db.commit()

    @staticmethod
    def _row(r: sqlite3.Row) -> Dict[str, Any]:
        d = dict(r)
        d["payload"] = json.loads(d["payload"])
        d["progress"] = json.loads(d["progress"]) if d.get("progress") else {}
        d["result"] = json.loads(d["result"]) if d.get("result") else None
        return d
