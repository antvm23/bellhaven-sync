"""Daily pipeline: scrape -> load CRM -> match -> queue proposals. Never writes to the CRM."""
from __future__ import annotations

from typing import Any, Dict

from .crm import CRM
from .matcher import Context, build_proposals
from .scraper import scrape
from .store import Store
from .reset import capture_baseline_if_missing


def run(store: Store, crm: CRM) -> Dict[str, Any]:
    capture_baseline_if_missing(crm)  # first run records the CRM as received, for the reset button
    run_id = store.start_run()
    snapshot = scrape()
    ctx = Context(snapshot, crm.accounts(), crm.contacts())
    proposals, stats = build_proposals(ctx)

    outcome = {"new": 0, "refreshed": 0, "already_decided": 0}
    for p in proposals:
        outcome[store.upsert(run_id, p.to_dict())] += 1
    outcome["stale"] = store.mark_stale(run_id)
    store.commit()

    stats.update(outcome)
    stats["advertised"] = snapshot.advertised_count
    stats["crm_accounts"] = len(ctx.accounts)
    store.finish_run(run_id, stats, snapshot.warnings)
    return {"run_id": run_id, "stats": stats, "warnings": snapshot.warnings}
