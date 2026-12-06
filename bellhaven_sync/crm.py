"""Thin client for the Meridian CRM sandbox API."""
from __future__ import annotations

import time
from typing import Any, Dict, List, Optional

import requests

from . import config


class CRMError(RuntimeError):
    pass


class CRM:
    def __init__(self, token: str = config.TOKEN, api_url: str = config.API_URL):
        if not token:
            raise CRMError("BH_TOKEN is not set (see .env.example)")
        self.api_url = api_url
        self.s = requests.Session()
        self.s.headers.update({"Authorization": f"Bearer {token}", "Content-Type": "application/json"})

    def _req(self, method: str, path: str, **kw) -> Any:
        for attempt in range(3):
            r = self.s.request(method, f"{self.api_url}{path}", timeout=30, **kw)
            if r.status_code >= 500 or r.status_code == 429:
                time.sleep(1.5 * (attempt + 1))
                continue
            if r.status_code >= 400:
                raise CRMError(f"{method} {path} -> {r.status_code}: {r.text[:300]}")
            return r.json()
        raise CRMError(f"{method} {path} failed after retries")

    def _paged(self, path: str, params: Optional[Dict[str, Any]] = None) -> List[Dict[str, Any]]:
        out: List[Dict[str, Any]] = []
        page = 1
        while True:
            q = dict(params or {}, page=page, page_size=100)
            d = self._req("GET", path, params=q)
            out.extend(d["data"])
            if len(out) >= d.get("total", 0) or not d["data"]:
                return out
            page += 1

    # Accounts
    def accounts(self, **filters) -> List[Dict[str, Any]]:
        return self._paged("/accounts", filters)

    def account(self, account_id: str) -> Dict[str, Any]:
        d = self._req("GET", f"/accounts/{account_id}")
        return d.get("data", d)

    def update_account(self, account_id: str, fields: Dict[str, Any]) -> Dict[str, Any]:
        d = self._req("PATCH", f"/accounts/{account_id}", json=fields)
        return d.get("data", d)

    def create_account(self, fields: Dict[str, Any]) -> Dict[str, Any]:
        d = self._req("POST", "/accounts", json=fields)
        return d.get("data", d)

    # Contacts
    def contacts(self, **filters) -> List[Dict[str, Any]]:
        return self._paged("/contacts", filters)
