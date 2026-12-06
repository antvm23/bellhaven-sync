"""Match website locations to CRM accounts and turn findings into proposals.

Nothing here writes to the CRM. Every finding becomes a Proposal: a list of API
operations plus the evidence a reviewer needs, plus preconditions the executor
re-checks against fresh CRM data before writing.
"""
from __future__ import annotations

from dataclasses import asdict, dataclass, field
from typing import Any, Dict, List, Optional, Tuple

from . import config
from . import normalize as N
from .scraper import Location, SiteSnapshot

PRIORITY = {
    "chow": 10, "reparent": 20, "departed": 25, "duplicate": 30, "create": 40,
    "needs_review": 50, "rename": 60, "address": 65, "care_type": 70,
    "parent_address": 80, "phone": 90,
}

KIND_LABEL = {
    "chow": "CHOW (SOP)", "reparent": "Re-parent", "departed": "Left Bellhaven",
    "duplicate": "Duplicate", "create": "New account", "needs_review": "Needs review",
    "rename": "Rename", "address": "Address fix", "care_type": "Care type",
    "parent_address": "Corporate address", "phone": "Phone (optional)",
}


@dataclass
class Proposal:
    key: str
    kind: str
    title: str
    summary: str
    confidence: str
    evidence: List[Dict[str, Any]]
    ops: List[Dict[str, Any]]
    preconditions: Dict[str, Dict[str, Any]]
    account_id: Optional[str] = None
    location_slug: Optional[str] = None
    links: Dict[str, str] = field(default_factory=dict)
    alerts: List[str] = field(default_factory=list)

    @property
    def priority(self) -> int:
        return PRIORITY[self.kind]

    def to_dict(self) -> Dict[str, Any]:
        d = asdict(self)
        d["priority"] = self.priority
        d["label"] = KIND_LABEL[self.kind]
        return d


# --------------------------------------------------------------------------- helpers

def sop_requires_chow(acct: Dict[str, Any]) -> bool:
    """Billing SOP: revenue history AND outstanding AR > 0 -> preserve old account."""
    return (acct.get("lifetime_revenue") or 0) > 0 and (acct.get("outstanding_ar") or 0) > 0


def money(v) -> str:
    return f"${(v or 0):,.0f}"


def ev(label: str, website: Any = "", crm: Any = "", match: Optional[bool] = None, detail: str = "") -> Dict[str, Any]:
    return {"label": label, "website": website, "crm": crm, "match": match, "detail": detail}


def addr_str(street: str, city: str, state: str, zip_: str) -> str:
    return f"{street}, {city}, {state} {zip_}".strip(", ")


def acct_addr(a: Dict[str, Any]) -> str:
    return addr_str(a.get("billing_street", ""), a.get("billing_city", ""), a.get("billing_state", ""), a.get("billing_zip", ""))


@dataclass
class Signals:
    street_eq: bool
    num_zip_eq: bool
    city_eq: bool
    state_eq: bool
    zip_eq: bool
    name_eq: bool
    name_ratio: float
    admin_eq: bool
    phone_eq: bool

    @property
    def address_match(self) -> bool:
        return self.state_eq and ((self.street_eq and (self.city_eq or self.zip_eq)) or self.num_zip_eq)

    @property
    def name_match(self) -> bool:
        # Name-only matches need the same city/state AND a second independent signal.
        return self.state_eq and self.city_eq and self.name_ratio >= 0.92 and (self.zip_eq or self.admin_eq)

    @property
    def matched(self) -> bool:
        return self.address_match or self.name_match

    @property
    def score(self) -> float:
        return (3 * self.address_match + 2 * self.name_match + self.admin_eq + 0.5 * self.phone_eq + self.name_ratio)


class Context:
    def __init__(self, snapshot: SiteSnapshot, accounts: List[Dict[str, Any]], contacts: List[Dict[str, Any]]):
        self.snapshot = snapshot
        self.accounts = accounts
        self.by_id = {a["account_id"]: a for a in accounts}
        parent_ids = {a["parent_id"] for a in accounts if a.get("parent_id")}
        self.parent_accounts = {i for i in parent_ids if i in self.by_id} | {
            a["account_id"] for a in accounts if a["name"].endswith("(Parent Account)")}
        bh = [a for a in accounts if a["name"] == config.OPERATOR_PARENT_NAME]
        if not bh:
            raise RuntimeError(f"Operator parent account '{config.OPERATOR_PARENT_NAME}' not found in CRM")
        self.bh = bh[0]
        self.bh_id = self.bh["account_id"]
        self.contacts_by_acct: Dict[str, List[Dict[str, Any]]] = {}
        for c in contacts:
            self.contacts_by_acct.setdefault(c["account_id"], []).append(c)
        self.facilities = [a for a in accounts if a["account_id"] not in self.parent_accounts and not is_void(a)]

    def admins(self, account_id: str) -> List[str]:
        return [c["name"] for c in self.contacts_by_acct.get(account_id, [])
                if c.get("is_active", True) and "administrator" in (c.get("title") or "").lower()]

    def parent_name(self, parent_id: str) -> str:
        if not parent_id:
            return "no parent (independent)"
        return self.by_id.get(parent_id, {}).get("name", parent_id)

    def links(self, *account_ids: str) -> Dict[str, str]:
        return {self.by_id.get(i, {}).get("name", i) + f" ({i})": config.crm_browser_url(i) for i in account_ids if i}


def signals(ctx: Context, loc: Location, a: Dict[str, Any]) -> Signals:
    s_web, s_crm = N.street(loc.street), N.street(a.get("billing_street", ""))
    num_web, num_crm = N.house_number(loc.street), N.house_number(a.get("billing_street", ""))
    zip_eq = N.zip5(loc.zip) == N.zip5(a.get("billing_zip", "")) and bool(loc.zip)
    num_zip_eq = bool(num_web) and num_web == num_crm and zip_eq and N.similarity(s_web, s_crm) >= 0.75
    admin_eq = bool(loc.administrator) and loc.administrator in ctx.admins(a["account_id"])
    return Signals(
        street_eq=bool(s_web) and s_web == s_crm,
        num_zip_eq=num_zip_eq,
        city_eq=N.city(loc.city) == N.city(a.get("billing_city", "")),
        state_eq=loc.state == a.get("billing_state", ""),
        zip_eq=zip_eq,
        name_eq=N.name(loc.name) == N.name(a["name"]),
        name_ratio=N.similarity(N.name(loc.name), N.name(a["name"])),
        admin_eq=admin_eq,
        phone_eq=bool(loc.phone) and N.phone(loc.phone) == N.phone(a.get("phone", "")),
    )


def is_void(a: Dict[str, Any]) -> bool:
    """Test records this tool created and later voided via reset (the API cannot delete)."""
    return bool(a.get("created_by_candidate")) and config.VOID_MARK in (a.get("note") or "")


def is_resolved(a: Dict[str, Any]) -> bool:
    """Accounts already retired as duplicates are out of play."""
    return bool(a.get("duplicate_of_account"))


def is_chow_historic(a: Dict[str, Any]) -> bool:
    """Old account preserved for billing after a change of ownership."""
    return bool(a.get("chow_current_account"))


def evidence_for(ctx: Context, loc: Location, a: Dict[str, Any], sg: Signals) -> List[Dict[str, Any]]:
    admins = ctx.admins(a["account_id"])
    return [
        ev("Name", loc.name, a["name"], True if sg.name_eq else None,
           "" if sg.name_eq else f"similarity {sg.name_ratio:.2f}"),
        ev("Address", addr_str(loc.street, loc.city, loc.state, loc.zip), acct_addr(a),
           sg.address_match, "street normalized equal" if sg.street_eq else ("same number + zip" if sg.num_zip_eq else "")),
        ev("Administrator", loc.administrator, ", ".join(admins) or "(no administrator contact)",
           True if sg.admin_eq else (False if admins else None)),
        ev("Phone", loc.phone, a.get("phone", ""), True if sg.phone_eq else None,
           "" if sg.phone_eq else "phones differ in ~2/3 of true matches; not used against a match"),
        ev("Parent in CRM", "Bellhaven (listed on operator site)", ctx.parent_name(a.get("parent_id", "")),
           a.get("parent_id") == ctx.bh_id),
        ev("Billing", "", f"lifetime revenue {money(a.get('lifetime_revenue'))} · outstanding AR {money(a.get('outstanding_ar'))}"),
    ]


def acquisition_context(ctx: Context, parent_id: str) -> Optional[Dict[str, Any]]:
    """Cite the /about page when it mentions the account's current parent."""
    pname = ctx.parent_name(parent_id).replace(" (Parent Account)", "")
    first_word = pname.split()[0] if pname else ""
    about = ctx.snapshot.about_text
    if first_word and first_word.lower() in about.lower():
        sentence = next((s.strip() for s in about.split(".") if first_word.lower() in s.lower()), "")
        return ev("Operator /about", sentence + ".", pname, True, "acquisition history explains the stale parent")
    return None


# --------------------------------------------------------------------------- proposal builders

def note_line(text: str) -> str:
    return f"[{config.NOTE_TAG} {{date}}] {text}"


def build_survivor_proposals(ctx: Context, loc: Location, a: Dict[str, Any], sg: Signals) -> List[Proposal]:
    out: List[Proposal] = []
    aid = a["account_id"]
    base_ev = evidence_for(ctx, loc, a, sg)
    acq = acquisition_context(ctx, a.get("parent_id", ""))
    links = ctx.links(aid)
    links["Website"] = loc.url
    conf = "high" if sg.address_match and (sg.admin_eq or sg.name_ratio > 0.6 or sg.phone_eq) else "medium"

    if a.get("parent_id") != ctx.bh_id:
        old_parent = ctx.parent_name(a.get("parent_id", ""))
        rev, ar = a.get("lifetime_revenue") or 0, a.get("outstanding_ar") or 0
        sop_ev = ev("Billing SOP", "", f"revenue {money(rev)} · AR {money(ar)}", None,
                    "revenue > 0 AND AR > 0 -> CHOW (preserve old account)" if sop_requires_chow(a)
                    else "not both > 0 -> re-parent existing account directly")
        evidence = base_ev + ([acq] if acq else []) + [sop_ev]
        pre = {aid: {"parent_id": a.get("parent_id", ""), "lifetime_revenue": rev, "outstanding_ar": ar,
                     "chow_current_account": a.get("chow_current_account", "")}}
        if sop_requires_chow(a):
            new_fields = location_fields(ctx, loc)
            new_fields["note"] = note_line(
                f"Created under Bellhaven per CHOW SOP. Billing history ({money(rev)} revenue, {money(ar)} AR) "
                f"stays on prior account {aid} under {old_parent}. Source: {loc.url}")
            out.append(Proposal(
                key=f"chow:{aid}:{ctx.bh_id}", kind="chow", account_id=aid, location_slug=loc.slug,
                title=loc.name,
                summary=f"{old_parent} -> Bellhaven. Revenue {money(rev)} and AR {money(ar)} are both > 0: "
                        f"create a new account under Bellhaven and point the old one to it. Old account otherwise untouched.",
                confidence=conf, evidence=evidence, preconditions=pre, links=links,
                ops=[
                    {"op": "create", "ref": "new", "fields": new_fields,
                     "dedupe": {"street": loc.street, "zip": loc.zip, "parent_id": ctx.bh_id}},
                    {"op": "patch", "account_id": aid, "set": {"chow_current_account": "$ref:new"}},
                ]))
            return out  # SOP: leave the old account exactly as it is (no renames/fixes)

        text = f"Re-parented from {old_parent} ({a.get('parent_id') or 'none'}) to Bellhaven Senior Living. " \
               f"Listed on operator site ({loc.url}). SOP check: revenue {money(rev)}, AR {money(ar)} -> direct re-parent."
        if rev > 0:
            text += (f" FINANCE OPPORTUNITY: the {money(rev)} lifetime_revenue was accrued under the prior parent but "
                     f"now rolls up to Bellhaven in parent-level reports. Recommend effective-dated parent history.")
        out.append(Proposal(
            key=f"reparent:{aid}:{ctx.bh_id}", kind="reparent", account_id=aid, location_slug=loc.slug,
            title=loc.name, summary=f"Move from {old_parent} to Bellhaven (AR {money(ar)}, so the SOP allows a direct re-parent).",
            confidence=conf, evidence=evidence, preconditions=pre, links=links,
            ops=[{"op": "patch", "account_id": aid, "set": {"parent_id": ctx.bh_id}, "append_note": note_line(text)}]))

    # Field corrections (independent proposals so a reviewer can accept some and not others)
    if a["name"] != loc.name:
        cosmetic = sg.name_eq
        out.append(Proposal(
            key=f"rename:{aid}:{loc.name}", kind="rename", account_id=aid, location_slug=loc.slug,
            title=loc.name,
            summary=(f"Formatting only: '{a['name']}' -> '{loc.name}'" if cosmetic
                     else f"Outdated name: '{a['name']}' -> '{loc.name}' (as listed on the operator site)"),
            confidence="high" if sg.address_match else "medium", evidence=base_ev, links=links,
            preconditions={aid: {"name": a["name"]}},
            ops=[{"op": "patch", "account_id": aid, "set": {"name": loc.name},
                  "append_note": note_line(f"Renamed from '{a['name']}' per operator site ({loc.url}).")}]))

    street_diff = N.street(a.get("billing_street", "")) != N.street(loc.street)
    other_diff = (N.city(a.get("billing_city", "")) != N.city(loc.city) or a.get("billing_state") != loc.state
                  or N.zip5(a.get("billing_zip", "")) != loc.zip)
    if street_diff or other_diff:
        reason = []
        if N.is_po_box(a.get("billing_street", "")):
            reason.append("CRM street is a PO Box, not the facility location")
        elif street_diff:
            reason.append("street differs")
        if N.zip5(a.get("billing_zip", "")) != loc.zip:
            reason.append(f"zip {a.get('billing_zip')} vs {loc.zip}")
        if N.city(a.get("billing_city", "")) != N.city(loc.city):
            reason.append("city differs")
        new = {"billing_street": loc.street, "billing_city": loc.city, "billing_state": loc.state, "billing_zip": loc.zip}
        out.append(Proposal(
            key=f"address:{aid}:{loc.street}|{loc.city}|{loc.state}|{loc.zip}", kind="address", account_id=aid,
            location_slug=loc.slug, title=loc.name,
            summary=f"Address fix ({'; '.join(reason)}): {acct_addr(a)} -> {addr_str(loc.street, loc.city, loc.state, loc.zip)}",
            confidence="high" if sg.matched else "medium", evidence=base_ev, links=links,
            preconditions={aid: {k: a.get(k, "") for k in new}},
            ops=[{"op": "patch", "account_id": aid, "set": new,
                  "append_note": note_line(f"Address corrected from '{acct_addr(a)}' per operator site ({loc.url}).")}]))

    mapped = [config.CARE_MAP.get(o.lower()) for o in loc.offerings if config.CARE_MAP.get(o.lower())]
    if mapped and a.get("care_type") not in mapped:
        out.append(Proposal(
            key=f"care_type:{aid}:{mapped[0]}", kind="care_type", account_id=aid, location_slug=loc.slug,
            title=loc.name, summary=f"Care type '{a.get('care_type') or '(empty)'}' -> '{mapped[0]}' (site: {', '.join(loc.offerings)})",
            confidence="medium", evidence=base_ev, links=links, preconditions={aid: {"care_type": a.get("care_type", "")}},
            ops=[{"op": "patch", "account_id": aid, "set": {"care_type": mapped[0]},
                  "append_note": note_line(f"Care type was '{a.get('care_type')}'; site lists {', '.join(loc.offerings)}.")}]))

    # Optional: phone, only once the account is confirmed under Bellhaven.
    if a.get("parent_id") == ctx.bh_id and loc.phone and not sg.phone_eq:
        state = loc.state
        site_st, crm_st = N.area_code_state(loc.phone), N.area_code_state(a.get("phone", ""))
        site_ac, crm_ac = N.phone(loc.phone)[:3], N.phone(a.get("phone", ""))[:3]
        alerts: List[str] = []
        if site_st and site_st != state:
            if crm_st == state:
                alerts.append(f"Area code {site_ac} on the site number is {site_st}, but the facility is in {state}. "
                              f"The current CRM number ({crm_ac}) is {crm_st}, i.e. local. Verify before overwriting.")
            else:
                alerts.append(f"Area code {site_ac} on the site number is {site_st} and the CRM's {crm_ac} is "
                              f"{crm_st or 'unknown'}, but the facility is in {state}. Neither number is clearly local.")
        # Attach the alert as a comment on the Phone evidence row itself.
        phone_ev_rows = [dict(e, alert=alerts[0]) if e["label"] == "Phone" and alerts else dict(e) for e in base_ev]
        out.append(Proposal(
            key=f"phone:{aid}:{N.phone(loc.phone)}", kind="phone", account_id=aid, location_slug=loc.slug,
            title=loc.name, summary=f"Phone {a.get('phone') or '(empty)'} -> {loc.phone} (site). Old number kept in note.",
            confidence="low", evidence=phone_ev_rows, links=links, alerts=alerts,
            preconditions={aid: {"phone": a.get("phone", "")}},
            ops=[{"op": "patch", "account_id": aid, "set": {"phone": loc.phone},
                  "append_note": note_line(f"Phone updated from {a.get('phone')} to {loc.phone} per operator site.")}]))
    return out


def location_fields(ctx: Context, loc: Location) -> Dict[str, Any]:
    mapped = [config.CARE_MAP.get(o.lower()) for o in loc.offerings if config.CARE_MAP.get(o.lower())]
    return {
        "name": loc.name, "parent_id": ctx.bh_id, "status": "Active",
        "billing_street": loc.street, "billing_city": loc.city, "billing_state": loc.state, "billing_zip": loc.zip,
        "care_type": mapped[0] if mapped else "", "phone": loc.phone,
    }


def build_duplicate(ctx: Context, loc: Location, loser: Dict[str, Any], survivor: Dict[str, Any], reason: str) -> Proposal:
    lid, sid = loser["account_id"], survivor["account_id"]
    has_ar = (loser.get("outstanding_ar") or 0) > 0
    status = "Needs Review" if has_ar else "Inactive"
    contacts = [c["name"] for c in ctx.contacts_by_acct.get(lid, [])]
    text = (f"Duplicate of {sid} ('{survivor['name']}'): same facility at {loc.street}, {loc.city} {loc.state}, "
            f"listed on operator site. Survivor chosen because: {reason}.")
    if contacts:
        text += f" Contacts still on this record: {', '.join(contacts)}."
    if has_ar:
        text += f" Kept as Needs Review instead of Inactive: outstanding AR {money(loser.get('outstanding_ar'))}."
    sg = signals(ctx, loc, loser)
    evidence = evidence_for(ctx, loc, loser, sg) + [
        ev("Surviving account", "", f"{survivor['name']} ({sid}) under {ctx.parent_name(survivor.get('parent_id', ''))}", True, reason)]
    acq = acquisition_context(ctx, loser.get("parent_id", ""))
    if acq:
        evidence.append(acq)
    links = ctx.links(lid, sid)
    links["Website"] = loc.url
    return Proposal(
        key=f"duplicate:{lid}:{sid}", kind="duplicate", account_id=lid, location_slug=loc.slug,
        title=loc.name, summary=f"'{loser['name']}' ({ctx.parent_name(loser.get('parent_id', ''))}) is a duplicate of "
                                f"'{survivor['name']}'. Mark {status} with duplicate_of_account.",
        confidence="high" if sg.address_match else "medium", evidence=evidence, links=links,
        preconditions={lid: {"duplicate_of_account": "", "status": loser.get("status")}},
        ops=[{"op": "patch", "account_id": lid, "set": {"duplicate_of_account": sid, "status": status},
              "append_note": note_line(text)}])


def survivor_rank(ctx: Context, loc: Location, a: Dict[str, Any]) -> Tuple:
    sg = signals(ctx, loc, a)
    return (
        a.get("parent_id") == ctx.bh_id,                     # already under the operator
        sg.admin_eq,                                          # carries the site's administrator
        bool(ctx.contacts_by_acct.get(a["account_id"])),      # has any contacts
        (a.get("lifetime_revenue") or 0) > 0,                 # billing history
        sg.phone_eq,
        sg.street_eq,
        not a.get("parent_id"),                               # independent: re-parenting takes nothing from another operator
        a["account_id"],                                      # deterministic tie-break
    )


def survivor_reason(ctx: Context, loc: Location, s: Dict[str, Any]) -> str:
    sg = signals(ctx, loc, s)
    parts = []
    if s.get("parent_id") == ctx.bh_id:
        parts.append("already under Bellhaven")
    if sg.admin_eq:
        parts.append(f"has the site's administrator ({loc.administrator}) as a contact")
    elif ctx.contacts_by_acct.get(s["account_id"]):
        parts.append("has contacts")
    if (s.get("lifetime_revenue") or 0) > 0:
        parts.append("has billing history")
    if sg.phone_eq:
        parts.append("phone matches site")
    if not parts:
        parts.append("all candidates tie on evidence; chose the independent account so no other operator's record is taken")
    return ", ".join(parts)


# --------------------------------------------------------------------------- main entry

def build_proposals(ctx: Context) -> Tuple[List[Proposal], Dict[str, Any]]:
    proposals: List[Proposal] = []
    stats: Dict[str, Any] = {"locations": len(ctx.snapshot.locations), "matched": 0, "missing": 0,
                             "classification": {}, "operator_parent_id": ctx.bh_id}

    # 1) candidate pairs
    pairs: Dict[str, Tuple[float, str]] = {}  # account_id -> (score, slug)  (an account belongs to one location)
    sig_cache: Dict[Tuple[str, str], Signals] = {}
    for loc in ctx.snapshot.locations:
        for a in ctx.facilities:
            sg = signals(ctx, loc, a)
            sig_cache[(loc.slug, a["account_id"])] = sg
            if sg.matched and (a["account_id"] not in pairs or sg.score > pairs[a["account_id"]][0]):
                pairs[a["account_id"]] = (sg.score, loc.slug)

    clusters: Dict[str, List[Dict[str, Any]]] = {loc.slug: [] for loc in ctx.snapshot.locations}
    for aid, (_, slug) in pairs.items():
        clusters[slug].append(ctx.by_id[aid])

    assigned = set(pairs)

    for loc in ctx.snapshot.locations:
        members = clusters[loc.slug]
        live = [a for a in members if not is_resolved(a) and not is_chow_historic(a)]
        if not live:
            # A CHOW-preserved account without its successor would also land here; treat as missing.
            stats["missing"] += 1
            stats["classification"][loc.name] = "missing"
            proposals.append(build_create(ctx, loc, sig_cache))
            continue
        stats["matched"] += 1
        live.sort(key=lambda a: survivor_rank(ctx, loc, a), reverse=True)
        survivor, losers = live[0], live[1:]
        sp = build_survivor_proposals(ctx, loc, survivor, sig_cache[(loc.slug, survivor["account_id"])])
        kinds = {p.kind for p in sp}
        stats["classification"][loc.name] = (
            "chow" if "chow" in kinds else "reparent" if "reparent" in kinds
            else "fix" if kinds - {"phone"} else "confident")
        proposals.extend(sp)
        if "chow" in kinds:
            continue  # duplicates get re-evaluated against the new account on the next run
        reason = survivor_reason(ctx, loc, survivor)
        for loser in losers:
            proposals.append(build_duplicate(ctx, loc, loser, survivor, reason))
        if losers:
            stats["classification"][loc.name] += f" + {len(losers)} duplicate(s)"

    # 2) accounts under Bellhaven (or Bellhaven-branded orphans) that no longer appear on the site
    for a in ctx.facilities:
        if a["account_id"] in assigned or is_resolved(a) or is_chow_historic(a):
            continue
        under_bh = a.get("parent_id") == ctx.bh_id
        bh_orphan = not a.get("parent_id") and "bellhaven" in a["name"].lower()
        if not (under_bh or bh_orphan):
            continue
        proposals.append(build_departed(ctx, a))

    # 3) corporate address on the parent account
    corp = ctx.snapshot.corporate_address
    if corp and not ctx.bh.get("billing_street"):
        proposals.append(Proposal(
            key=f"parent_address:{ctx.bh_id}:{corp['street']}", kind="parent_address", account_id=ctx.bh_id,
            title=ctx.bh["name"], summary=f"Fill corporate office address from site footer: {corp['street']}, {corp['city']}, {corp['state']} (zip not published, left blank).",
            confidence="high", links=ctx.links(ctx.bh_id),
            evidence=[ev("Site footer", f"Corporate Office: {corp['street']}, {corp['city']}, {corp['state']}", "(empty)", None,
                         "Sales routes corporate-owned deals through the corporate office")],
            preconditions={ctx.bh_id: {"billing_street": ""}},
            ops=[{"op": "patch", "account_id": ctx.bh_id,
                  "set": {"billing_street": corp["street"], "billing_city": corp["city"], "billing_state": corp["state"]},
                  "append_note": note_line("Corporate office address from operator site footer.")}]))

    stats["proposals"] = len(proposals)
    return proposals, stats


def build_create(ctx: Context, loc: Location, sig_cache) -> Proposal:
    near = []
    for a in ctx.facilities:
        sg = sig_cache[(loc.slug, a["account_id"])]
        shared = N.name_tokens(loc.name) & N.name_tokens(a["name"])
        if sg.name_ratio >= 0.85 or (shared and sg.city_eq and sg.state_eq):
            why = []
            if not sg.state_eq:
                why.append(f"different state ({a.get('billing_state')})")
            elif not sg.city_eq:
                why.append(f"different city ({a.get('billing_city')})")
            if not sg.address_match:
                why.append(f"different address ({acct_addr(a)})")
            admins = ctx.admins(a["account_id"])
            if admins and not sg.admin_eq:
                why.append(f"different administrator ({', '.join(admins)} vs {loc.administrator})")
            near.append(ev("Rejected look-alike", loc.name, f"{a['name']} ({a['account_id']}) · {ctx.parent_name(a.get('parent_id', ''))}",
                           False, "; ".join(why)))
    fields = location_fields(ctx, loc)
    extra = f" Site also lists: {', '.join(loc.offerings[1:])}." if len(loc.offerings) > 1 else ""
    fields["note"] = note_line(f"Created from operator site ({loc.url}); no CRM account at this address.{extra}")
    evidence = [
        ev("Website", f"{loc.name} · {addr_str(loc.street, loc.city, loc.state, loc.zip)}", "no account at this address or name+city", False),
        ev("Care offerings", ", ".join(loc.offerings), fields["care_type"]),
        ev("Administrator", loc.administrator, ""),
    ] + near
    return Proposal(
        key=f"create:{loc.slug}", kind="create", location_slug=loc.slug, title=loc.name,
        summary=f"No CRM account for this community. Create it under Bellhaven." + (
            f" {len(near)} look-alike account(s) checked and rejected." if near else ""),
        confidence="high" if not near else "medium", evidence=evidence, preconditions={},
        links={"Website": loc.url},
        ops=[{"op": "create", "ref": "new", "fields": fields,
              "dedupe": {"street": loc.street, "zip": loc.zip, "parent_id": ctx.bh_id}}])


def build_departed(ctx: Context, a: Dict[str, Any]) -> Proposal:
    aid = a["account_id"]
    rev, ar = a.get("lifetime_revenue") or 0, a.get("outstanding_ar") or 0
    # Is the same building now held by another operator?
    successor = None
    for b in ctx.facilities:
        if b["account_id"] == aid or is_resolved(b) or b.get("parent_id") in ("", ctx.bh_id):
            continue
        same = (N.street(b.get("billing_street", "")) == N.street(a.get("billing_street", ""))
                and N.zip5(b.get("billing_zip", "")) == N.zip5(a.get("billing_zip", "")))
        if same:
            successor = b
            break
    base = [
        ev("Operator site", "not listed (home, directory pages and detail pages checked)", a["name"], False),
        ev("CRM", "", f"{acct_addr(a)} · parent {ctx.parent_name(a.get('parent_id', ''))}"),
        ev("Billing", "", f"revenue {money(rev)} · AR {money(ar)}"),
    ]
    links = ctx.links(aid)
    if successor:
        sid = successor["account_id"]
        new_parent = ctx.parent_name(successor.get("parent_id", ""))
        links.update(ctx.links(sid))
        base.append(ev("Same address, other operator", "", f"{successor['name']} ({sid}) under {new_parent}", True))
        if sop_requires_chow(a):
            base.append(ev("Billing SOP", "", f"revenue {money(rev)} · AR {money(ar)}", None,
                           "both > 0 -> do NOT re-parent; point chow_current_account to the successor account"))
            return Proposal(
                key=f"departed:{aid}:{sid}", kind="departed", account_id=aid, title=a["name"],
                summary=f"No longer Bellhaven: the building is now {successor['name']} under {new_parent}. "
                        f"Revenue and AR are both > 0, so per SOP the old account is left untouched and its "
                        f"chow_current_account points to the existing successor account (no new account needed).",
                confidence="high", evidence=base, links=links,
                preconditions={aid: {"parent_id": a.get("parent_id"), "chow_current_account": "",
                                     "lifetime_revenue": rev, "outstanding_ar": ar}},
                ops=[{"op": "patch", "account_id": aid, "set": {"chow_current_account": sid}}])
        return Proposal(
            key=f"departed:{aid}:{sid}", kind="departed", account_id=aid, title=a["name"],
            summary=f"No longer Bellhaven: the building is now {successor['name']} under {new_parent}. "
                    f"No outstanding AR, so this older record is retired as a duplicate of the successor.",
            confidence="high", evidence=base, links=links,
            preconditions={aid: {"parent_id": a.get("parent_id"), "duplicate_of_account": ""}},
            ops=[{"op": "patch", "account_id": aid, "set": {"duplicate_of_account": sid, "status": "Inactive"},
                  "append_note": note_line(f"Facility now operated by {new_parent} (account {sid}); not on Bellhaven site.")}])

    is_orphan = not a.get("parent_id")
    return Proposal(
        key=f"needs_review:{aid}:not-on-site", kind="needs_review", account_id=aid, title=a["name"],
        summary=("Bellhaven-branded account with no parent and not on the operator site." if is_orphan else
                 "Under Bellhaven in CRM but not on the operator site, and no other operator holds the address. "
                 "Absence alone does not prove a sale or closure, so flag for review instead of inactivating."),
        confidence="medium", evidence=base, links=links,
        preconditions={aid: {"status": a.get("status")}},
        ops=[{"op": "patch", "account_id": aid, "set": {"status": "Needs Review"},
              "append_note": note_line("Not listed on bellhaven site (home + full directory checked); "
                                       "possible sale/closure. Verify ownership before changing parent.")}])
