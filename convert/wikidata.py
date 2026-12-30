"""Batched Wikidata SPARQL enrichment of speakers, with an on-disk cache.

For each Wikidata QID we fetch the bits needed for ParlaMint's listPerson that we
do not already have: sex (P21), birth/death dates (P569/P570), and the structured
given-/family-name labels (P735/P734). Party affiliation is taken from
`wikidata_matches.json` directly, so it is not queried here.
"""
from __future__ import annotations

import json
import os
import re
import time

import requests

ENDPOINT = "https://query.wikidata.org/sparql"
USER_AGENT = "ParlaMint-IT-CD-converter/1.0 (research; https://github.com/umilISLab/trips)"
BATCH = 200          # QIDs per SPARQL request
SLEEP = 1.0          # seconds between requests (be polite to WDQS)

SEX_MAP = {"Q6581097": "M", "Q6581072": "F"}

QUERY_TMPL = """
SELECT ?item ?sex ?dob ?dod ?givenLabel ?familyLabel WHERE {
  VALUES ?item { %s }
  OPTIONAL { ?item wdt:P21 ?sex. }
  OPTIONAL { ?item wdt:P569 ?dob. }
  OPTIONAL { ?item wdt:P570 ?dod. }
  OPTIONAL { ?item wdt:P735 ?given. }
  OPTIONAL { ?item wdt:P734 ?family. }
  SERVICE wikibase:label {
    bd:serviceParam wikibase:language "it,en".
    ?given rdfs:label ?givenLabel.
    ?family rdfs:label ?familyLabel.
  }
}
"""


def _year(date_str: str | None) -> str | None:
    """WDQS returns ISO datetimes like 1900-01-01T00:00:00Z; keep YYYY-MM-DD or YYYY.

    Returns None for 'unknown value' blank nodes (.well-known/genid/...) and any
    other non-date value Wikidata may emit for P569/P570.
    """
    if not date_str or "genid" in date_str or date_str.startswith("http"):
        return None
    d = date_str.split("T")[0]
    # collapse the WD '00' month/day placeholders to a year
    parts = d.split("-")
    if len(parts) == 3 and (parts[1] == "00" or parts[2] == "00"):
        return parts[0]
    # keep only well-formed dates
    if re.match(r"^-?\d{3,4}(-\d{2}(-\d{2})?)?$", d):
        return d
    return None


_QID_RE = re.compile(r"^Q\d+$")


def clean_name(value: str | None) -> str | None:
    """Drop non-names that WDQS returns in the *Label variables.

    `SERVICE wikibase:label` falls back to the bare item id when a given-/
    family-name item has no it/en label ("Q21493285"), and unknown-value
    statements surface as `.well-known/genid/...` blank nodes. Either would
    otherwise be written into <surname>/<forename> verbatim.
    """
    if not value:
        return None
    v = value.strip()
    if not v or _QID_RE.match(v) or v.startswith("http"):
        return None
    return v


RETRIES = 5                       # attempts per batch before giving up
BACKOFF = [10, 30, 60, 120, 180]  # seconds to wait between attempts
DEFAULT_REC = {"sex": "U", "birth": None, "death": None,
               "forename": None, "surname": None}


def _request(qids: list[str]) -> dict[str, dict]:
    values = " ".join(f"wd:{q}" for q in qids)
    query = QUERY_TMPL % values
    resp = requests.get(
        ENDPOINT,
        params={"query": query, "format": "json"},
        headers={"User-Agent": USER_AGENT, "Accept": "application/sparql-results+json"},
        timeout=120,
    )
    resp.raise_for_status()
    rows = resp.json()["results"]["bindings"]
    out: dict[str, dict] = {}
    for r in rows:
        qid = r["item"]["value"].rsplit("/", 1)[-1]
        rec = out.setdefault(qid, {"sex": "U", "birth": None, "death": None,
                                   "forename": None, "surname": None})
        sex_q = r.get("sex", {}).get("value", "").rsplit("/", 1)[-1] if r.get("sex") else ""
        if sex_q in SEX_MAP:
            rec["sex"] = SEX_MAP[sex_q]
        if r.get("dob"):
            rec["birth"] = _year(r["dob"]["value"])
        if r.get("dod"):
            rec["death"] = _year(r["dod"]["value"])
        if r.get("givenLabel"):
            rec["forename"] = clean_name(r["givenLabel"]["value"])
        if r.get("familyLabel"):
            rec["surname"] = clean_name(r["familyLabel"]["value"])
    return out


def _run_batch(qids: list[str]) -> dict[str, dict]:
    """Query one batch, retrying transient failures with backoff.

    Raises the last exception if all attempts fail, so the caller can leave the
    batch's QIDs OUT of the cache (a later run will retry only them).
    """
    last_exc = None
    for attempt in range(RETRIES):
        try:
            return _request(qids)
        except Exception as exc:  # noqa: BLE001 - transient WDQS errors (502/503/429/timeout)
            last_exc = exc
            wait = BACKOFF[min(attempt, len(BACKOFF) - 1)]
            print(f"[wikidata]   attempt {attempt+1}/{RETRIES} failed: {exc}; "
                  f"retrying in {wait}s")
            time.sleep(wait)
    raise RuntimeError(f"all {RETRIES} attempts failed") from last_exc


def enrich(qids: set[str], cache_path: str, refresh: bool = False) -> dict[str, dict]:
    """Return {qid: {sex,birth,death,forename,surname}} using an on-disk cache.

    Only successfully-queried batches are written to the cache. QIDs in a batch
    that fails every retry are left uncached, so re-running the converter retries
    exactly those (without re-querying everything).
    """
    cache: dict[str, dict] = {}
    if os.path.exists(cache_path) and not refresh:
        with open(cache_path, encoding="utf-8") as fh:
            cache = json.load(fh)

    todo = sorted(q for q in qids if q and q not in cache)
    if not todo:
        return cache

    print(f"[wikidata] querying {len(todo)} new QIDs in batches of {BATCH}...")
    failed = 0
    for i in range(0, len(todo), BATCH):
        batch = todo[i:i + BATCH]
        try:
            res = _run_batch(batch)
        except Exception as exc:  # noqa: BLE001 - give up on this batch, do NOT cache
            failed += len(batch)
            print(f"[wikidata] batch {i//BATCH} gave up after {RETRIES} attempts "
                  f"({exc}); leaving {len(batch)} QIDs uncached for a later re-run")
            continue
        # Success: QIDs absent from the result legitimately have no data -> defaults.
        for q in batch:
            cache[q] = res.get(q, dict(DEFAULT_REC))
        with open(cache_path, "w", encoding="utf-8") as fh:
            json.dump(cache, fh, ensure_ascii=False, indent=1)
        print(f"[wikidata]  {min(i+BATCH, len(todo))}/{len(todo)}")
        time.sleep(SLEEP)

    if failed:
        print(f"[wikidata] DONE with {failed} QIDs still uncached "
              f"(transient errors). Re-run the same command to retry just those.")
    return cache
