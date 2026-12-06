"""Apply an approved proposal to the CRM.

Safety rules:
1. Re-read every account the proposal touches and verify its preconditions. If the
   CRM changed since the proposal was generated (e.g. AR was paid off, someone else
   re-parented it), nothing is written and the proposal is marked `conflict`.
2. Multi-step proposals (CHOW = create + patch) checkpoint after each step, so a
   retry never creates a second account.
3. Creates are de-duplicated against the CRM (same street + zip under the target
   parent) before POSTing.
4. Notes are appended, never overwritten.
"""
from __future__ import annotations

from datetime import date
from typing import Any, Dict, List

from . import config
from . import normalize as N
from .crm import CRM
from .store import Store, now


class Conflict(Exception):
    def __init__(self, problems: List[str]):
        super().__init__("; ".join(problems))
        self.problems = problems


def check_preconditions(crm: CRM, pre: Dict[str, Dict[str, Any]]) -> None:
    problems = []
    for aid, expected in pre.items():
        cur = crm.account(aid)
        for f, v in expected.items():
            if (cur.get(f) or "") != (v or "") and cur.get(f) != v:
                problems.append(f"{aid}.{f} is now {cur.get(f)!r} (expected {v!r})")
    if problems:
        raise Conflict(problems)


def _resolve(value: Any, refs: Dict[str, str]) -> Any:
    if isinstance(value, str) and value.startswith("$ref:"):
        return refs[value[5:]]
    return value


def _find_existing(crm: CRM, dedupe: Dict[str, str]):
    """Return (account_id, is_void) for an account already at this address that we can reuse:
    a live one under the target parent, or one of our own voided test records."""
    void_hit = ""
    for a in crm.accounts(zip=dedupe["zip"]):
        if N.street(a.get("billing_street", "")) != N.street(dedupe["street"]):
            continue
        if a.get("parent_id") == dedupe["parent_id"] and config.VOID_MARK not in (a.get("note") or ""):
            return a["account_id"], False
        if a.get("created_by_candidate") and config.VOID_MARK in (a.get("note") or ""):
            void_hit = void_hit or a["account_id"]
    return void_hit, bool(void_hit)


def apply(store: Store, crm: CRM, row: Dict[str, Any], reviewer: str = "reviewer") -> Dict[str, Any]:
    p = row["payload"]
    progress = row.get("progress") or {}
    done: List[int] = progress.get("done", [])
    refs: Dict[str, str] = progress.get("refs", {})
    log: List[str] = progress.get("log", [])
    today = date.today().isoformat()

    if not done:  # preconditions only matter before the first write
        check_preconditions(crm, p.get("preconditions", {}))

    for i, op in enumerate(p["ops"]):
        if i in done:
            continue
        if op["op"] == "create":
            existing, is_void = _find_existing(crm, op["dedupe"]) if op.get("dedupe") else ("", False)
            fields = dict(op["fields"])
            if "note" in fields:
                fields["note"] = fields["note"].replace("{date}", today)
            if existing and is_void:
                # API has no delete: bring our own voided record back instead of creating another one.
                crm.update_account(existing, dict(fields, chow_current_account="", duplicate_of_account=""))
                refs[op["ref"]] = existing
                log.append(f"revived voided test account {existing} '{fields['name']}'")
            elif existing:
                refs[op["ref"]] = existing
                log.append(f"reused existing account {existing} (already present at this address)")
            else:
                created = crm.create_account(fields)
                refs[op["ref"]] = created["account_id"]
                log.append(f"created {created['account_id']} '{fields['name']}'")
        elif op["op"] == "patch":
            aid = op["account_id"]
            fields = {k: _resolve(v, refs) for k, v in op.get("set", {}).items()}
            if op.get("append_note"):
                current = crm.account(aid).get("note") or ""
                line = op["append_note"].replace("{date}", today)
                fields["note"] = f"{current}\n{line}" if current else line
            crm.update_account(aid, fields)
            log.append(f"patched {aid}: {', '.join(k for k in fields)}")
        done.append(i)
        store.save_progress(row["id"], {"done": done, "refs": refs, "log": log})

    result = {"refs": refs, "log": log}
    store.set_status(row["id"], "applied", decided_at=now(), decided_by=reviewer, result=result, error=None)
    return result


def approve(store: Store, crm: CRM, pid: int, reviewer: str = "reviewer") -> Dict[str, Any]:
    row = store.get(pid)
    if row is None:
        raise KeyError(pid)
    if row["status"] not in ("pending", "failed"):
        raise ValueError(f"proposal {pid} is {row['status']}")
    try:
        return apply(store, crm, row, reviewer)
    except Conflict as c:
        store.set_status(pid, "conflict", error=str(c))
        raise
    except Exception as e:  # keep checkpoint; can be retried
        store.set_status(pid, "failed", error=str(e))
        raise


def reject(store: Store, pid: int, reason: str = "", reviewer: str = "reviewer") -> None:
    store.set_status(pid, "rejected", decided_at=now(), decided_by=reviewer, reason=reason)
