"""Local review app. Nothing reaches the CRM without an explicit Approve click."""
from __future__ import annotations

from flask import Flask, flash, redirect, render_template, request, url_for

from . import config
from .crm import CRM
from .executor import Conflict, approve, reject
from .matcher import KIND_LABEL
from .pipeline import run
from .reset import reset as reset_sandbox
from .store import Store

WARN_ICON = ('<svg class="warn-icon" viewBox="0 0 24 24" aria-hidden="true">'
             '<path d="M12 2.5 1.5 21h21L12 2.5z" fill="#F5A400" stroke="#37171A" stroke-width="1.4" stroke-linejoin="round"/>'
             '<rect x="11" y="9" width="2" height="6.5" rx="1" fill="#37171A"/><circle cx="12" cy="18" r="1.2" fill="#37171A"/></svg>')

STATUSES = ["pending", "applied", "rejected", "conflict", "failed", "stale"]


def describe_op(op, proposal) -> str:
    if op["op"] == "create":
        f = op["fields"]
        return (f"CREATE account '{f['name']}' under Bellhaven · {f['billing_street']}, {f['billing_city']}, "
                f"{f['billing_state']} {f['billing_zip']} · {f.get('care_type') or '—'} · {f.get('phone') or ''}")
    sets = ", ".join(f"{k} = {('<new account id>' if str(v).startswith('$ref:') else v)!s}"
                     for k, v in op.get("set", {}).items())
    s = f"PATCH {op['account_id']}: {sets}"
    if op.get("append_note"):
        s += " · append note"
    return s


def create_app() -> Flask:
    app = Flask(__name__)
    app.secret_key = "local-review-only"
    app.config["TEMPLATES_AUTO_RELOAD"] = True
    store = Store()
    crm = CRM()

    @app.template_filter("crm_url")
    def crm_url(aid):
        return config.crm_browser_url(aid)

    @app.get("/")
    def index():
        status = request.args.get("status", "pending")
        kind = request.args.get("kind") or None
        rows = store.list(status, kind)
        return render_template(
            "index.html", rows=rows, status=status, kind=kind, statuses=STATUSES,
            counts=store.counts(), kind_counts=store.kind_counts(status), labels=KIND_LABEL,
            last_run=store.last_run(), describe_op=describe_op, warn_icon=WARN_ICON,
            bh_url=_bh_url(store))

    @app.post("/run")
    def run_now():
        out = run(store, crm)
        s = out["stats"]
        flash(f"Run #{out['run_id']}: {s['new']} new, {s['refreshed']} refreshed, "
              f"{s['already_decided']} already decided (skipped), {s['stale']} stale.", "ok")
        return redirect(url_for("index"))

    @app.post("/reset")
    def do_reset():
        out = reset_sandbox(store, crm)
        msg = (f"Sandbox reset: {len(out['restored'])} account(s) restored to baseline, "
               f"{len(out['voided'])} created account(s) voided (API has no delete), local history archived.")
        if out["errors"]:
            flash(msg + " Errors: " + "; ".join(out["errors"]), "err")
        else:
            flash(msg, "ok")
        if request.form.get("rerun"):
            r = run(store, crm)
            flash(f"Fresh run #{r['run_id']}: {r['stats']['new']} proposals queued.", "ok")
        return redirect(url_for("index"))

    @app.post("/proposals/<int:pid>/approve")
    def do_approve(pid):
        back = request.form.get("back") or url_for("index")
        try:
            result = approve(store, crm, pid)
            flash(f"Applied: {'; '.join(result['log'])}", "ok")
        except Conflict as c:
            flash(f"Not applied, CRM changed since this was proposed: {c}. Re-run the pipeline to refresh.", "err")
        except Exception as e:  # noqa: BLE001
            flash(f"Failed (safe to retry): {e}", "err")
        return redirect(back)

    @app.post("/proposals/<int:pid>/reject")
    def do_reject(pid):
        reject(store, pid, request.form.get("reason", ""))
        flash("Rejected. It will not be proposed again.", "ok")
        return redirect(request.form.get("back") or url_for("index"))

    return app


def _bh_url(store: Store):
    last = store.last_run()
    bh = last and last["stats"].get("operator_parent_id")
    return config.crm_browser_url(bh) if bh else None

