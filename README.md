# bellhaven-sync

Keeps the CRM's facility → parent-company links in line with what an operator publishes on its own website.
It scrapes every Bellhaven Senior Living community, matches each one to a CRM account, and turns each
finding into a **proposal with evidence**. A reviewer approves or rejects each one in a local web app.
**Nothing is written to the CRM without an explicit approval.**

```
operator website ──scrape──▶ matcher ──proposals──▶ SQLite queue ──▶ review app ──approve──▶ CRM API
 (home, directory,            (address, name,         (decisions        (evidence +           (re-validated
  detail pages, /about,        admin contact,          persist)          one-click)            before write)
  footer)                      billing SOP)
```

## Quick start

```bash
python3 -m venv .venv && .venv/bin/pip install -r requirements.txt
cp .env.example .env            # put your BH_TOKEN in .env
.venv/bin/python -m bellhaven_sync run      # daily job: scrape + match + queue (read-only on the CRM)
.venv/bin/python -m bellhaven_sync serve    # review app → http://localhost:5050
.venv/bin/pytest -q                         # offline tests for SOP, matching traps, idempotency
```

## What it handles

| Classification | How it's detected | What gets proposed |
|---|---|---|
| Confident match | Address match (normalized street + city/zip + state) | Nothing (or cosmetic fixes) |
| Wrong parent | Matched account's `parent_id` ≠ Bellhaven | **Billing SOP**: revenue > 0 **and** AR > 0 → CHOW (new account under Bellhaven, old one untouched except `chow_current_account`). Otherwise a direct re-parent |
| Outdated name / bad address / care type | Field diffs vs the site (PO Box, transposed zip, …) | One proposal per field group, with the old value kept in the note |
| Duplicates | Several live accounts on the same facility (usually legacy Harborview / Cedar Trail records) | Losers get `duplicate_of_account` = survivor and `Inactive` (`Needs Review` if they still carry AR) |
| Missing in CRM | No account by address or by name + city + a second signal | Create under Bellhaven. Look-alikes that were rejected are listed as evidence |
| Under Bellhaven but not on the site | Unmatched Bellhaven children (and Bellhaven-branded orphans) | If another operator now holds the address: SOP again (CHOW pointer to the existing successor, or retire as duplicate). Otherwise `Needs Review` (absence alone doesn't prove a sale) |
| Corporate office | Site footer | Fill the parent account's address |
| Phone (optional, low confidence) | Only for accounts already confirmed under Bellhaven | Shows an inline warning when the area code doesn't match the facility's state |

## Matching approach

* **Discovery is broader than the directory.** The home page says "35 communities" but the directory lists 34. The
  35th (Findlay) is linked only from a "New this year" notice. The scraper collects detail links from the home page
  and every directory page, and reports any mismatch with the advertised count.
* **Address is the primary key.** Streets are normalized (`Avenue→ave`, `Northwest→nw`, `Pk→pike` …). A match is the
  same normalized street + state + (city or zip), or the same house number + zip + a similar street.
* **A name alone is never enough.** A name match also needs the same city/state plus the zip or the site's
  administrator as a CRM contact. This rejects *Amberly Manor* (same name, Colorado), *Union Square Senior Living*
  (same city, different street and administrator) and *Bellhaven of New Carlisle* vs *Carlisle, PA*.
* **Phones are evidence, not a key.** On address-confirmed pairs the phone matches only ~1/3 of the time, so a
  differing phone never counts against a match.
* **Survivor choice for duplicates:** already under Bellhaven → has the site's administrator as a contact → has
  contacts → has billing history → phone match → independent (re-parenting it takes no record from another operator).
* **Acquisition context.** The `/about` page (Harborview 2025, Cedar Trail 2026) is quoted as evidence on proposals
  that touch those legacy parents.

## Safety and re-runs

* **Idempotent queue.** Each proposal has a stable key that encodes the account(s) and the *target value*
  (e.g. `rename:<id>:<new name>`). Applied or rejected keys are never re-proposed. If the site later changes the
  value, the key changes and a fresh proposal appears. Pending proposals that a later run no longer produces are
  marked `stale`.
* **Re-validation before every write.** The executor re-reads the accounts involved. If the parent, revenue/AR or
  the field being changed is different from what the reviewer saw, nothing is written (`conflict`).
* **Multi-step writes are checkpointed.** CHOW = create + patch. A retry resumes after the last completed step, and
  creates first check for an existing account at that address, so a retry never produces a second account.
* **Notes are appended, never overwritten,** and tagged `[bellhaven-sync YYYY-MM-DD]`.
* **CHOW-preserved accounts** (`chow_current_account` set) are excluded from duplicate detection on later runs, so
  the system never retires the record billing asked to keep.

## Daily schedule

* `.github/workflows/daily-sync.yml`: runs at 11:00 UTC daily (plus manual dispatch). It runs the tests and then the
  pipeline, and keeps the decision DB between runs with the Actions cache. The CRM token is a repo secret
  (`BH_TOKEN`).
* `deploy/crontab.txt`: the same job on the machine that hosts the review app (shares the SQLite file).

In production the SQLite file would be a shared Postgres that both the job and the review app use.

## Layout

```
bellhaven_sync/
  scraper.py    site discovery + parsing (home, directory, details, about, footer)
  normalize.py  address / name / phone normalization, area-code → state
  matcher.py    signals, classification, SOP, proposal builders (no writes)
  store.py      SQLite queue + decision history (idempotency)
  executor.py   re-validation, checkpointed writes, note appending
  pipeline.py   daily job
  app.py        Flask review app (templates/index.html)
tests/          offline tests (SOP, matching traps, re-run safety)
```
