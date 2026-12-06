"""Scrape every Bellhaven community from the operator website.

Discovery is deliberately broader than the directory: the home page links to a
community ("New this year") that the paginated directory does not list, and the
hero states the total count. We collect detail links from the home page and every
directory page, then check the result against the advertised count.
"""
from __future__ import annotations

import re
from dataclasses import asdict, dataclass, field
from typing import Dict, List, Optional
from urllib.parse import urljoin

import requests
from bs4 import BeautifulSoup

from . import config

DETAIL_RE = re.compile(r"^/communities/[a-z0-9-]+/?$")


@dataclass
class Location:
    slug: str
    url: str
    name: str
    street: str
    city: str
    state: str
    zip: str
    offerings: List[str]
    administrator: str = ""
    phone: str = ""
    found_on: List[str] = field(default_factory=list)

    def to_dict(self) -> Dict:
        return asdict(self)


@dataclass
class SiteSnapshot:
    locations: List[Location]
    advertised_count: Optional[int]
    corporate_address: Optional[Dict[str, str]]
    about_text: str
    warnings: List[str]


def _get(session: requests.Session, url: str) -> BeautifulSoup:
    r = session.get(url, timeout=30)
    r.raise_for_status()
    return BeautifulSoup(r.text, "html.parser")


def _detail_links(soup: BeautifulSoup) -> List[str]:
    return sorted({a["href"].rstrip("/") for a in soup.find_all("a", href=True) if DETAIL_RE.match(a["href"])})


def parse_address(lines: List[str]):
    """['210 Orchard Lane', 'Maplewood, OH 44280'] -> street, city, state, zip"""
    street = lines[0].strip() if lines else ""
    m = re.match(r"^\s*(.+?),\s*([A-Z]{2})\s+(\d{5})", lines[1] if len(lines) > 1 else "")
    if not m:
        return street, "", "", ""
    return street, m.group(1).strip(), m.group(2), m.group(3)


def parse_detail(html_soup: BeautifulSoup, slug: str, url: str) -> Location:
    name = html_soup.find("h1").get_text(strip=True)
    fields: Dict[str, object] = {}
    dl = html_soup.find("dl", class_="detail")
    if dl:
        for dt in dl.find_all("dt"):
            dd = dt.find_next_sibling("dd")
            key = dt.get_text(strip=True).lower()
            if key == "address":
                fields["address"] = [s.strip() for s in dd.stripped_strings]
            elif key == "care offerings":
                fields["offerings"] = [b.get_text(strip=True) for b in dd.find_all(class_="badge")]
            else:
                fields[key] = dd.get_text(" ", strip=True)
    street, city, state, zip_ = parse_address(fields.get("address", []))  # type: ignore[arg-type]
    return Location(
        slug=slug, url=url, name=name, street=street, city=city, state=state, zip=zip_,
        offerings=fields.get("offerings", []),  # type: ignore[arg-type]
        administrator=str(fields.get("administrator", "")),
        phone=str(fields.get("phone", "")),
    )


def scrape(base_url: str = config.BASE_URL) -> SiteSnapshot:
    s = requests.Session()
    s.headers["User-Agent"] = "bellhaven-sync/1.0"
    warnings: List[str] = []
    sources: Dict[str, List[str]] = {}

    home = _get(s, base_url + "/")
    for href in _detail_links(home):
        sources.setdefault(href, []).append("home")
    m = re.search(r"serve\s+(\d+)\s+communities", home.get_text(" "))
    advertised = int(m.group(1)) if m else None

    # Walk the paginated directory, following "Next" links. Out-of-range pages
    # return the last page again, so we also stop once a page adds nothing new.
    page = 1
    seen_in_directory: set = set()
    while page < 50:
        soup = _get(s, f"{base_url}/communities?page={page}")
        links = [h for h in _detail_links(soup) if h not in seen_in_directory]
        if not links:
            break
        for href in links:
            seen_in_directory.add(href)
            sources.setdefault(href, []).append(f"directory p{page}")
        if not soup.find("a", string=re.compile(r"Next")):
            break
        page += 1

    about = _get(s, base_url + "/about")
    about_text = " ".join(p.get_text(" ", strip=True) for p in about.select(".wrap p"))

    corporate = None
    footer = home.find("footer")
    if footer:
        fm = re.search(r"Corporate Office:\s*(.+?),\s*([^,]+),\s*([A-Z]{2})", footer.get_text(" ", strip=True))
        if fm:
            corporate = {"street": fm.group(1).strip(), "city": fm.group(2).strip(), "state": fm.group(3)}

    locations: List[Location] = []
    for href, found in sorted(sources.items()):
        url = urljoin(base_url, href)
        loc = parse_detail(_get(s, url), href.rsplit("/", 1)[-1], url)
        loc.found_on = found
        if not (loc.street and loc.city and loc.state and loc.zip):
            warnings.append(f"Incomplete address parsed for {loc.name} ({url})")
        locations.append(loc)

    not_in_directory = [l.name for l in locations if not any("directory" in f for f in l.found_on)]
    if not_in_directory:
        warnings.append("Found outside the directory (linked from home only): " + ", ".join(not_in_directory))
    if advertised is not None and advertised != len(locations):
        warnings.append(f"Site advertises {advertised} communities but {len(locations)} were found")

    return SiteSnapshot(locations, advertised, corporate, about_text, warnings)
