"""Runtime configuration, read from environment (.env supported)."""
from __future__ import annotations

import os
from pathlib import Path

from dotenv import load_dotenv

ROOT = Path(__file__).resolve().parent.parent
load_dotenv(ROOT / ".env")

BASE_URL = os.environ.get("BH_BASE_URL", "https://analyst-assessment-production.up.railway.app").rstrip("/")
API_URL = f"{BASE_URL}/api/v1"
TOKEN = os.environ.get("BH_TOKEN", "")
DB_PATH = Path(os.environ.get("BH_DB_PATH", ROOT / "data" / "bellhaven_sync.db"))

# The operator we are syncing. Resolved to an account id at runtime by name.
OPERATOR_PARENT_NAME = "Bellhaven Senior Living (Parent Account)"

# Website care offering -> CRM care_type
CARE_MAP = {
    "assisted living": "Assisted Living",
    "memory support": "Memory Care",
    "memory care": "Memory Care",
    "short-term rehabilitation & nursing": "Skilled Nursing",
    "skilled nursing": "Skilled Nursing",
    "independent living": "Independent Living",
}

NOTE_TAG = "bellhaven-sync"

# The API has no delete. Accounts this tool created are neutralized on reset with this marker,
# ignored by the matcher, and revived (instead of re-created) if the same facility is approved again.
VOID_MARK = "[bellhaven-sync VOID]"
BASELINE_PATH = DB_PATH.parent / "baseline_accounts.json"
MUTABLE_FIELDS = ["name", "parent_id", "status", "note", "care_type", "phone", "billing_street", "billing_city",
                  "billing_state", "billing_zip", "chow_current_account", "duplicate_of_account"]


def crm_browser_url(account_id: str) -> str:
    return f"{BASE_URL}/crm/{TOKEN}/accounts/{account_id}"
