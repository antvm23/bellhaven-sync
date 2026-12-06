"""Offline tests for the rules that matter most: SOP, matching traps, idempotency."""
from __future__ import annotations

from bellhaven_sync import normalize as N
from bellhaven_sync.matcher import Context, build_proposals, sop_requires_chow
from bellhaven_sync.scraper import Location, SiteSnapshot
from bellhaven_sync.store import Store

BH, CEDAR, HARBOR, MILL = "P_BH", "P_CEDAR", "P_HARBOR", "P_MILL"


def acct(aid, name, parent, street, city, state, zip_, rev=0, ar=0, **kw):
    d = dict(account_id=aid, name=name, parent_id=parent, billing_street=street, billing_city=city,
             billing_state=state, billing_zip=zip_, care_type=kw.pop("care_type", "Skilled Nursing"),
             status=kw.pop("status", "Active"), phone=kw.pop("phone", ""), lifetime_revenue=rev,
             outstanding_ar=ar, chow_current_account="", duplicate_of_account="", note="")
    d.update(kw)
    return d


def loc(slug, name, street, city, state, zip_, admin="", offerings=("Short-Term Rehabilitation & Nursing",)):
    return Location(slug=slug, url=f"https://site/communities/{slug}", name=name, street=street, city=city,
                    state=state, zip=zip_, offerings=list(offerings), administrator=admin, phone="")


PARENTS = [
    acct(BH, "Bellhaven Senior Living (Parent Account)", "", "", "", "", ""),
    acct(CEDAR, "Cedar Trail Communities (Parent Account)", "", "", "", "", ""),
    acct(HARBOR, "Harborview Care Group (Parent Account)", "", "", "", "", ""),
    acct(MILL, "Millstone Health Partners (Parent Account)", "", "", "", "", ""),
]
ABOUT = "In 2025 we welcomed the Harborview Care Group family of communities, and in 2026 we expanded with Cedar Trail."


def run(locations, accounts, contacts=()):
    ctx = Context(SiteSnapshot(locations, len(locations), None, ABOUT, []), PARENTS + accounts, list(contacts))
    props, _ = build_proposals(ctx)
    return {p.kind: [q for q in props if q.kind == p.kind] for p in props}, props


# ----------------------------------------------------------------- normalization

def test_street_abbreviations_normalize():
    assert N.street("4850 Northwest Sylvania Avenue") == N.street("4850 NW Sylvania Ave")
    assert N.street("3313 Wilmington Pk") == N.street("3313 Wilmington Pike")
    assert N.street("199 Barks Road West") == N.street("199 Barks Rd W")


def test_name_normalization_handles_cosmetic_variants():
    assert N.name("Bellhaven Rehab and Nursing of Grove City") == N.name("Bellhaven Rehabilitation & Nursing of Grove City")
    assert N.name("Bellhaven Health Care Center of Ashland") == N.name("Bellhaven Healthcare Centre of Ashland")


def test_area_code_state():
    assert N.area_code_state("(330) 314-3109") == "OH"
    assert N.area_code_state("(517) 847-7948") == "MI"


# ----------------------------------------------------------------- SOP

def test_sop_requires_both_revenue_and_ar():
    assert sop_requires_chow({"lifetime_revenue": 84000, "outstanding_ar": 12400})
    assert not sop_requires_chow({"lifetime_revenue": 47000, "outstanding_ar": 0})   # Lima
    assert not sop_requires_chow({"lifetime_revenue": 0, "outstanding_ar": 0})
    assert not sop_requires_chow({"lifetime_revenue": 0, "outstanding_ar": 500})


def test_chow_creates_new_account_and_leaves_old_untouched():
    by_kind, _ = run([loc("tiffin", "Bellhaven of Tiffin", "45 St Lawrence Dr", "Tiffin", "OH", "44883")],
                     [acct("T", "Bellhaven of Tiffin", CEDAR, "45 St Lawrence Dr", "Tiffin", "OH", "44883", 84000, 12400)])
    assert "reparent" not in by_kind
    (p,) = by_kind["chow"]
    create, patch = p.ops
    assert create["op"] == "create" and create["fields"]["parent_id"] == BH
    assert patch == {"op": "patch", "account_id": "T", "set": {"chow_current_account": "$ref:new"}}  # nothing else
    assert p.preconditions["T"]["outstanding_ar"] == 12400


def test_revenue_without_ar_is_direct_reparent_with_finance_note():
    by_kind, _ = run([loc("lima", "Bellhaven Crossings of Lima", "3115 N Cole St", "Lima", "OH", "45801")],
                     [acct("L", "Bellhaven Crossings of Lima", HARBOR, "3115 N Cole St", "Lima", "OH", "45801", 47000, 0)])
    assert "chow" not in by_kind
    (p,) = by_kind["reparent"]
    assert p.ops[0]["set"] == {"parent_id": BH}
    assert "FINANCE OPPORTUNITY" in p.ops[0]["append_note"]


def test_already_under_bellhaven_with_ar_is_left_alone():
    _, props = run([loc("akron", "Bellhaven Terrace of Akron", "55 Ridgewood Avenue", "Akron", "OH", "44313")],
                   [acct("A", "Bellhaven Terrace of Akron", BH, "55 Ridgewood Ave", "Akron", "OH", "44313", 101000, 9000)])
    assert props == []


def test_chow_preserved_account_is_not_flagged_as_duplicate_on_rerun():
    old = acct("T", "Bellhaven of Tiffin", CEDAR, "45 St Lawrence Dr", "Tiffin", "OH", "44883", 84000, 12400,
               chow_current_account="NEW")
    new = acct("NEW", "Bellhaven of Tiffin", BH, "45 St Lawrence Dr", "Tiffin", "OH", "44883")
    _, props = run([loc("tiffin", "Bellhaven of Tiffin", "45 St Lawrence Dr", "Tiffin", "OH", "44883")], [old, new])
    assert props == []


def test_departed_account_with_ar_points_chow_to_existing_successor():
    by_kind, _ = run([], [
        acct("S", "Bellhaven of Sandusky", BH, "2715 Columbus Ave", "Sandusky", "OH", "44870", 130000, 5200),
        acct("M", "Millstone Care of Sandusky", MILL, "2715 Columbus Ave", "Sandusky", "OH", "44870")])
    (p,) = by_kind["departed"]
    assert p.ops == [{"op": "patch", "account_id": "S", "set": {"chow_current_account": "M"}}]


# ----------------------------------------------------------------- matching traps

def test_same_name_other_state_is_not_a_match():
    by_kind, _ = run([loc("amberly-manor", "Amberly Manor", "4390 Darrow Rd", "Hudson", "OH", "44236")],
                     [acct("CO", "Amberly Manor", "P_OTHER", "918 S Nevada Ave", "Colorado Springs", "CO", "80903")])
    (p,) = by_kind["create"]
    assert any(e["label"] == "Rejected look-alike" for e in p.evidence)


def test_similar_name_same_city_different_address_and_admin_is_not_a_match():
    by_kind, _ = run(
        [loc("union", "Bellhaven at Union Square", "118 Union Square Dr", "New Albany", "OH", "43054", admin="Phil Holloway")],
        [acct("U", "Union Square Senior Living", "P_OTHER", "240 Market St", "New Albany", "OH", "43054")],
        [{"account_id": "U", "name": "Dale Croft", "title": "Administrator", "is_active": True}])
    assert "create" in by_kind and "rename" not in by_kind


def test_po_box_account_matches_by_name_and_gets_address_fix():
    by_kind, _ = run([loc("ash", "Bellhaven of Ashtabula", "3156 W Prospect Rd", "Ashtabula", "OH", "44004")],
                     [acct("A", "Bellhaven of Ashtabula", BH, "PO Box 517", "Ashtabula", "OH", "44004")])
    (p,) = by_kind["address"]
    assert "PO Box" in p.summary


def test_duplicates_keep_the_bellhaven_account():
    by_kind, _ = run([loc("monroe", "Bellhaven Gardens of Monroe", "750 Stewart Rd", "Monroe", "MI", "48162")], [
        acct("B", "Bellhaven Gardens of Monroe", BH, "750 Stewart Rd", "Monroe", "MI", "48162"),
        acct("C", "Cedar Trail of Monroe", CEDAR, "750 Stewart Road", "Monroe", "MI", "48162"),
        acct("H", "Monroe Gardens Care Center", HARBOR, "750 Stewart Rd", "Monroe", "MI", "48162")])
    losers = {p.account_id: p.ops[0]["set"] for p in by_kind["duplicate"]}
    assert losers == {"C": {"duplicate_of_account": "B", "status": "Inactive"},
                      "H": {"duplicate_of_account": "B", "status": "Inactive"}}


# ----------------------------------------------------------------- idempotency

def test_decided_proposals_are_not_reproposed(tmp_path):
    store = Store(tmp_path / "s.db")
    p = {"key": "rename:X:New", "kind": "rename", "priority": 60, "title": "t"}
    r1 = store.start_run()
    assert store.upsert(r1, p) == "new"
    store.commit()
    pid = store.list("pending")[0]["id"]
    store.set_status(pid, "rejected")
    r2 = store.start_run()
    assert store.upsert(r2, p) == "already_decided"
    assert store.list("pending") == []


def test_voided_test_records_are_ignored_by_the_matcher():
    from bellhaven_sync import config
    void = acct("V", "[VOID] Bellhaven of Tiffin", "", "45 St Lawrence Dr", "Tiffin", "OH", "44883",
                created_by_candidate=True, note=f"{config.VOID_MARK} test", status="Inactive")
    by_kind, _ = run([loc("tiffin", "Bellhaven of Tiffin", "45 St Lawrence Dr", "Tiffin", "OH", "44883")], [void])
    assert list(by_kind) == ["create"]   # treated as if the record did not exist
