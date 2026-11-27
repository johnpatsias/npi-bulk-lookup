#!/usr/bin/env python3
"""npi-bulk-lookup: look up a list of practice names in the CMS NPI Registry.

Reads practice names (CSV or plain text), searches the public NPPES NPI Registry
API (v2.1) for organization NPIs (NPI-2), and writes every match to a CSV file:
NPI, legal and DBA names, status, primary taxonomy and license, practice
location, mailing address and authorized official.

Standard library only. Usage:

    python npi_lookup.py practices.csv -o results.csv
    python npi_lookup.py practices.txt --state FL --max-results 10
"""
from __future__ import annotations

import argparse
import csv
import json
import re
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from dataclasses import dataclass
from typing import Callable, Iterable

API_URL = "https://npiregistry.cms.hhs.gov/api/"
API_VERSION = "2.1"
PAGE_LIMIT = 200   # largest page the API returns
MAX_SKIP = 1000    # the API refuses skip values above this
USER_AGENT = "npi-bulk-lookup/1.0 (+https://github.com/johnpatsias/npi-bulk-lookup)"

# Words dropped from the end of a name for the "starts with" search ("Smith Family Practice, P.A." -> "SMITH FAMILY PRACTICE*").
SUFFIXES = {"INC", "LLC", "LLP", "LP", "PA", "PC", "PLLC", "PLC", "CORP", "CORPORATION", "CO", "COMPANY",
            "LTD", "MD", "DO", "DDS", "DMD", "OD", "DPM", "THE"}

OUTPUT_FIELDS = [
    "input_name", "input_state", "input_city", "match_count", "match_type", "npi", "organization_name",
    "other_names", "status", "organizational_subpart", "parent_organization", "enumeration_date",
    "last_updated", "primary_taxonomy_code", "primary_taxonomy_desc", "primary_license",
    "primary_license_state", "location_address", "location_city", "location_state", "location_zip",
    "location_phone", "mailing_address", "mailing_city", "mailing_state", "mailing_zip",
    "authorized_official", "authorized_official_title", "note",
]

Fetcher = Callable[[str], dict]


class ApiError(Exception):
    """The registry answered with an Errors list (bad query) instead of results."""


@dataclass
class Practice:
    name: str
    state: str = ""
    city: str = ""
    postal_code: str = ""


# ---------------------------------------------------------------- input -----

def read_practices(path: str) -> list[Practice]:
    """Read a CSV with a `name` column (optional state, city, postal_code), or a text file, one name per line."""
    with open(path, newline="", encoding="utf-8-sig") as f:
        text = f.read()
    lines = [ln for ln in text.splitlines() if ln.strip()]
    if not lines:
        return []
    header = [h.strip().lower() for h in next(csv.reader([lines[0]]))]
    if "name" not in header:
        return [Practice(name=ln.strip()) for ln in lines if not ln.lstrip().startswith("#")]
    practices = []
    for row in csv.DictReader(lines):
        row = {(k or "").strip().lower(): (v or "").strip() for k, v in row.items()}
        if row.get("name"):
            practices.append(Practice(row["name"], row.get("state", "").upper(), row.get("city", ""),
                                      row.get("postal_code", "")))
    return practices


# --------------------------------------------------------------- queries ----

def clean_name(name: str) -> str:
    """Upper-case, drop periods (P.A. -> PA), keep letters/digits/&/'/-, collapse spaces."""
    name = re.sub(r"[^A-Za-z0-9&'\- ]+", " ", name.upper().replace(".", ""))
    return re.sub(r"\s+", " ", name).strip()


def core_name(name: str) -> str:
    """Name without punctuation or trailing words like LLC, P.A., M.D. ("Smith & Jones, M.D., P.A." -> "SMITH & JONES")."""
    words = clean_name(name).split()
    while len(words) > 1 and words[-1] in SUFFIXES:
        words.pop()
    return " ".join(words)


def name_queries(name: str) -> list[tuple[str, str]]:
    """(match_type, search string) pairs: the name exactly as given, then everything starting with its core."""
    exact = re.sub(r"\s+", " ", name).strip()
    queries = [("exact", exact)]
    core = core_name(name)
    if len(core.replace(" ", "")) >= 2:   # the API needs two characters before a wildcard
        queries.append(("starts with", core + "*"))
    return queries


def build_url(org_name: str, practice: Practice, limit: int, skip: int = 0) -> str:
    params = {"version": API_VERSION, "enumeration_type": "NPI-2", "organization_name": org_name,
              "limit": str(limit), "skip": str(skip)}
    if practice.state:
        params["state"] = practice.state
    if practice.city:
        params["city"] = practice.city
    if practice.postal_code:
        params["postal_code"] = practice.postal_code
    return API_URL + "?" + urllib.parse.urlencode(params)


# --------------------------------------------------------------- network ----

def http_fetcher(timeout: float = 30, retries: int = 3, backoff: float = 2.0,
                 sleep: Callable[[float], None] = time.sleep,
                 opener: Callable = urllib.request.urlopen) -> Fetcher:
    """Return a function that GETs a URL and returns parsed JSON, retrying on 429, 5xx and network errors."""
    def fetch(url: str) -> dict:
        for attempt in range(retries + 1):
            try:
                req = urllib.request.Request(url, headers={"User-Agent": USER_AGENT, "Accept": "application/json"})
                with opener(req, timeout=timeout) as resp:
                    return json.loads(resp.read().decode("utf-8"))
            except urllib.error.HTTPError as e:
                if e.code != 429 and e.code < 500 or attempt == retries:
                    raise
            except (urllib.error.URLError, TimeoutError):
                if attempt == retries:
                    raise
            sleep(backoff * (2 ** attempt))
        raise RuntimeError("unreachable")
    return fetch


def search(org_name: str, practice: Practice, fetch: Fetcher, max_results: int) -> list[dict]:
    """All results for one organization_name query, paging until max_results or the API's skip cap."""
    results: list[dict] = []
    skip = 0
    while len(results) < max_results and skip <= MAX_SKIP:
        limit = min(PAGE_LIMIT, max_results - len(results))
        data = fetch(build_url(org_name, practice, limit, skip))
        if "Errors" in data:
            raise ApiError("; ".join(e.get("description", "unknown error") for e in data["Errors"]))
        page = data.get("results") or []
        results.extend(page)
        if len(page) < limit:
            break
        skip += len(page)
    return results[:max_results]


def lookup(practice: Practice, fetch: Fetcher, max_results: int = 50,
           wildcard: bool = True) -> list[tuple[str, dict]]:
    """Exact-name matches first, then "starts with" matches (registry names differ in punctuation and
    suffixes), merged by NPI and capped at max_results. Returns [(match_type, record), ...]."""
    queries = name_queries(practice.name) if wildcard else [("exact", practice.name.strip())]
    found: list[tuple[str, dict]] = []
    seen: set[str] = set()
    errors = []
    for match_type, q in queries:
        if len(found) >= max_results:
            break
        try:
            results = search(q, practice, fetch, max_results)
        except ApiError as e:
            errors.append(e)
            continue
        for rec in results:
            npi = rec.get("number", "")
            if npi not in seen and len(found) < max_results:
                seen.add(npi)
                found.append((match_type, rec))
    if errors and len(errors) == len(queries):
        raise errors[-1]
    return found


# ---------------------------------------------------------------- output ----

def fmt_zip(z: str) -> str:
    z = (z or "").strip()
    return f"{z[:5]}-{z[5:]}" if len(z) == 9 and z.isdigit() else z


def _address(rec: dict, purpose: str) -> dict:
    for a in rec.get("addresses") or []:
        if a.get("address_purpose") == purpose:
            return a
    return {}


def _street(a: dict) -> str:
    return " ".join(p for p in (a.get("address_1", ""), a.get("address_2", "")) if p).strip()


def _official(basic: dict) -> str:
    parts = [basic.get("authorized_official_first_name", ""), basic.get("authorized_official_middle_name", ""),
             basic.get("authorized_official_last_name", "")]
    name = " ".join(p for p in parts if p and p != "--")
    cred = basic.get("authorized_official_credential", "")
    return f"{name}, {cred}" if name and cred and cred != "--" else name


def flatten(rec: dict) -> dict:
    """One registry record -> one flat output row (without the input_* columns)."""
    basic = rec.get("basic") or {}
    taxes = rec.get("taxonomies") or []
    primary = next((t for t in taxes if t.get("primary")), taxes[0] if taxes else {})
    loc, mail = _address(rec, "LOCATION"), _address(rec, "MAILING")
    others = [o.get("organization_name", "") for o in rec.get("other_names") or [] if o.get("organization_name")]
    return {
        "npi": rec.get("number", ""),
        "organization_name": basic.get("organization_name", ""),
        "other_names": "; ".join(others),
        "status": {"A": "Active", "D": "Deactivated"}.get(basic.get("status", ""), basic.get("status", "")),
        "organizational_subpart": basic.get("organizational_subpart", ""),
        "parent_organization": basic.get("parent_organization_legal_business_name", ""),
        "enumeration_date": basic.get("enumeration_date", ""),
        "last_updated": basic.get("last_updated", ""),
        "primary_taxonomy_code": primary.get("code", ""),
        "primary_taxonomy_desc": primary.get("desc", ""),
        "primary_license": primary.get("license", "") or "",
        "primary_license_state": primary.get("state", "") or "",
        "location_address": _street(loc), "location_city": loc.get("city", ""),
        "location_state": loc.get("state", ""), "location_zip": fmt_zip(loc.get("postal_code", "")),
        "location_phone": loc.get("telephone_number", ""),
        "mailing_address": _street(mail), "mailing_city": mail.get("city", ""),
        "mailing_state": mail.get("state", ""), "mailing_zip": fmt_zip(mail.get("postal_code", "")),
        "authorized_official": _official(basic),
        "authorized_official_title": basic.get("authorized_official_title_or_position", ""),
    }


def rows_for(practice: Practice, fetch: Fetcher, max_results: int, wildcard: bool) -> list[dict]:
    base = {"input_name": practice.name, "input_state": practice.state, "input_city": practice.city}
    try:
        found = lookup(practice, fetch, max_results, wildcard)
    except (ApiError, urllib.error.URLError, TimeoutError, ValueError) as e:
        return [{**base, "match_count": 0, "note": f"error: {e}"}]
    if not found:
        return [{**base, "match_count": 0, "note": "no match"}]
    note = f"showing first {max_results}" if len(found) >= max_results else ""
    return [{**base, "match_count": len(found), "match_type": mt, **flatten(r), "note": note} for mt, r in found]


def run(practices: Iterable[Practice], out, fetch: Fetcher, max_results: int = 50, wildcard: bool = True,
        delay: float = 0.3, sleep: Callable[[float], None] = time.sleep, log=sys.stderr) -> dict:
    """Look up every practice and write the CSV. Returns counts for the summary line."""
    writer = csv.DictWriter(out, fieldnames=OUTPUT_FIELDS, extrasaction="ignore")
    writer.writeheader()
    stats = {"practices": 0, "matched": 0, "rows": 0}
    for i, p in enumerate(practices):
        if i and delay:
            sleep(delay)
        rows = rows_for(p, fetch, max_results, wildcard)
        writer.writerows(rows)
        stats["practices"] += 1
        stats["rows"] += len(rows)
        if rows[0].get("match_count"):
            stats["matched"] += 1
        if log:
            print(f"{p.name}: {rows[0].get('match_count', 0)} match(es) {rows[0].get('note', '')}".rstrip(), file=log)
    return stats


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="Look up practice names in the CMS NPI Registry (organization NPIs).")
    ap.add_argument("input", help="CSV with a 'name' column (optional state, city, postal_code) or a text file")
    ap.add_argument("-o", "--output", default="-", help="output CSV path (default: print to screen)")
    ap.add_argument("--state", default="", help="two-letter state applied to names that have none")
    ap.add_argument("--max-results", type=int, default=50, help="most matches kept per name (default 50)")
    ap.add_argument("--exact", action="store_true", help="exact name only; skip the \"starts with\" search")
    ap.add_argument("--delay", type=float, default=0.3, help="seconds between names (default 0.3)")
    args = ap.parse_args(argv)
    if args.max_results < 1:
        ap.error("--max-results must be at least 1")

    practices = read_practices(args.input)
    for p in practices:
        p.state = p.state or args.state.upper()
    if not practices:
        print("No practice names found in the input.", file=sys.stderr)
        return 1

    out = sys.stdout if args.output == "-" else open(args.output, "w", newline="", encoding="utf-8")
    try:
        stats = run(practices, out, http_fetcher(), args.max_results, not args.exact, args.delay)
    finally:
        if out is not sys.stdout:
            out.close()
    print(f"Done: {stats['matched']} of {stats['practices']} names matched, {stats['rows']} rows written.",
          file=sys.stderr)
    return 0


if __name__ == "__main__":
    sys.exit(main())
