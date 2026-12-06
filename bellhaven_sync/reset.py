"""Put the sandbox back the way it was received.

The API offers no reset and no delete, so:
* every account that existed at baseline gets its mutable fields PATCHed back to the baseline values;
* accounts this tool created are voided (renamed with a VOID prefix, Inactive, detached from any parent,
  marked in the note). The matcher ignores them, and a later approval for the same facility revives the
  record instead of creating a new one, so repeated resets don't pile up junk accounts;
* the local decision history is archived to data/archive/ and cleared.
"""
from __future__ import annotations

import json
import sqlite3
from datetime import datetime
from typing import Any, Dict

from . import config
from .crm import CRM
from .store import Store


def capture_baseline_if_missing(crm: CRM) -> bool:
    if config.BASELINE_PATH.exists():
        return False
    config.BASELINE_PATH.parent.mkdir(parents=True, exist_ok=True)
    config.BASELINE_PATH.write_text(json.dumps(crm.accounts(), indent=1))
    return True


def reset(store: Store, crm: CRM, dry_run: bool = False) -> Dict[str, Any]:
    if not config.BASELINE_PATH.exists():
        raise RuntimeError("No baseline snapshot found; nothing to reset to.")
    baseline = {a["account_id"]: a for a in json.loads(config.BASELINE_PATH.read_text())}
    restored, voided, already_void, errors = [], [], 0, []

    for a in crm.accounts():
        aid = a["account_id"]
        if aid in baseline:
            b = baseline[aid]
            diff = {f: b.get(f, "") for f in config.MUTABLE_FIELDS if (a.get(f) or "") != (b.get(f) or "")}
            if diff:
                try:
                    if not dry_run:
                        crm.update_account(aid, diff)
                    restored.append(f"{b['name']} ({', '.join(diff)})")
                except Exception as e:  # noqa: BLE001
                    errors.append(f"{aid}: {e}")
            continue
        if config.VOID_MARK in (a.get("note") or ""):
            already_void += 1
            continue
        fields = {"name": f"[VOID] {a['name']}", "status": "Inactive", "parent_id": "",
                  "chow_current_account": "", "duplicate_of_account": "",
                  "note": f"{config.VOID_MARK} Test record created by bellhaven-sync and voided by a sandbox reset "
                          f"on {datetime.now():%Y-%m-%d %H:%M}. The API has no delete. Ignore."}
        if dry_run:
            voided.append(f"{a['name']} ({aid})")
            continue
        try:
            crm.update_account(aid, fields)
        except Exception:  # noqa: BLE001  - some APIs reject an empty parent; void without detaching
            fields.pop("parent_id")
            crm.update_account(aid, fields)
        voided.append(f"{a['name']} ({aid})")

    archive = "(dry run: local history untouched)" if dry_run else archive_and_clear(store)
    return {"restored": restored, "voided": voided, "already_void": already_void, "errors": errors, "archive": archive}


def archive_and_clear(store: Store) -> str:
    archive_dir = config.DB_PATH.parent / "archive"
    archive_dir.mkdir(parents=True, exist_ok=True)
    dest = archive_dir / f"bellhaven_sync-{datetime.now():%Y%m%d-%H%M%S}.db"
    with sqlite3.connect(str(dest)) as out:
        store.db.backup(out)
    store.db.execute("DELETE FROM proposals")
    store.db.execute("DELETE FROM runs")
    store.db.commit()
    return str(dest)
