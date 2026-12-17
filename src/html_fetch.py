"""
Download stage of the HTML pipeline for Republic legislatures XIII-XIX.

Sittings are enumerated by number on documenti.camera.it. data/convocations.csv
(built from dati.camera.it) is only used for seduta URIs and dates: it is stale
for the running legislature and lacks sittings that dati.camera.it never
recorded (e.g. s17_433, s18_736).

Two source layouts exist:
  family A (XV-XIX): one XHTML report per sitting,
      /leg{LL}/resoconti/assemblea/html/sed{NNNN}/stenografico.htm
  family B (XIII-XIV): a framed report split into section files,
      /_dati/leg{LL}/lavori/stenografici/sed{NNN}/s000.htm (index), sNNN.htm, ...

Raw bytes are cached under HTML_RAW_DIR/leg{LL}/sed{NNNN}/ together with a
_meta.json per sitting, so that the parse stage runs offline and repeatedly.
"""

import datetime as dt
import glob
import hashlib
import json
import os
import random
import re
import time

import pandas as pd
import requests

from .config import (
    HTML_DRAFT_MAX_AGE_DAYS,
    HTML_LEGACY_LEGISLATURES,
    HTML_MANIFEST_FILE,
    HTML_PROBE_STOP_AFTER_MISSING,
    HTML_RAW_DIR,
    HTML_REFETCH_RECENT_DAYS,
    HTML_REQUEST_MAX_RETRIES,
    HTML_REQUEST_MIN_DELAY_SECONDS,
    HTML_REQUEST_TIMEOUT,
    HTML_RETRY_MAX_WAIT_SECONDS,
    HTML_RETRY_WAIT_SECONDS,
    HTTP_USER_AGENT,
)
from .document_processor import DocumentProcessor

BASE_URL = "https://documenti.camera.it"
RETRYABLE_STATUS_CODES = {408, 429, 500, 502, 503, 504}
META_FILE = "_meta.json"
# Optional family-B companion files: presidency summary, group acronyms, vote summary.
LEGACY_EXTRA_FILES = ("spres.htm", "sigle.htm", "v000.htm")

ITALIAN_MONTHS = {
    m: i + 1
    for i, m in enumerate(
        "gennaio febbraio marzo aprile maggio giugno luglio agosto "
        "settembre ottobre novembre dicembre".split()
    )
}


class FetchError(Exception):
    """A request still failed after all retries (network error or HTTP 5xx)."""


# --------------------------------------------------------------------------- #
# Identifiers and URLs
# --------------------------------------------------------------------------- #


def source_family(leg: int) -> str:
    return "B" if leg in HTML_LEGACY_LEGISLATURES else "A"


def legislature_uri(leg: int) -> str:
    return f"http://dati.camera.it/ocd/legislatura.rdf/repubblica_{leg:02d}"


def sitting_dir(leg: int, num: int) -> str:
    return os.path.join(HTML_RAW_DIR, f"leg{leg}", f"sed{num:04d}")


def report_base_url(leg: int, num: int) -> str:
    if source_family(leg) == "B":
        return f"{BASE_URL}/_dati/leg{leg}/lavori/stenografici/sed{num:03d}/"
    return f"{BASE_URL}/leg{leg}/resoconti/assemblea/html/sed{num:04d}/"


def report_url(leg: int, num: int) -> str:
    """URL of the document a reader would open for the sitting."""
    name = "s000.htm" if source_family(leg) == "B" else "stenografico.htm"
    return report_base_url(leg, num) + name


def parse_italian_date(text: str) -> int | None:
    """'giovedì 9 maggio 1996' (anywhere in text) -> 19960509."""
    m = re.search(r"(\d{1,2})\s+([a-zA-Z]+)\s+(\d{4})", text or "")
    if not m or m.group(2).lower() not in ITALIAN_MONTHS:
        return None
    day, month, year = int(m.group(1)), ITALIAN_MONTHS[m.group(2).lower()], int(m.group(3))
    try:
        return int(dt.date(year, month, day).strftime("%Y%m%d"))
    except ValueError:
        return None


def valid_yyyymmdd(value) -> int | None:
    try:
        return int(dt.datetime.strptime(str(int(value)), "%Y%m%d").strftime("%Y%m%d"))
    except (TypeError, ValueError):
        return None


class KnownSittings:
    """Assembly sittings of legislatures XIII-XIX listed in convocations.csv."""

    def __init__(self, convocations_file: str, legislatures):
        df = pd.read_csv(convocations_file, sep=";", dtype=str)
        df = df[df["is_assemblea"] == "1"]
        self.by_leg: dict[int, dict[int, dict]] = {leg: {} for leg in legislatures}
        for row in df.itertuples(index=False):
            m = re.search(r"repubblica_(\d+)$", str(row.legislatura_uri))
            if not m or int(m.group(1)) not in self.by_leg:
                continue
            seduta_id = str(row.seduta_uri).rsplit("/", 1)[-1]
            num_m = re.fullmatch(r"s\d+_(\d+)", seduta_id)
            if not num_m:
                continue
            self.by_leg[int(m.group(1))][int(num_m.group(1))] = {
                "seduta_uri": row.seduta_uri,
                "seduta_id": seduta_id,
                "csv_date": valid_yyyymmdd(row.seduta_date),
                "csv_date_raw": row.seduta_date,
            }
        # dati.camera.it pads sitting numbers to 3 digits up to legislature XV
        # (s15_001) and not from XVI on (s16_1); follow the CSV.
        self._padded = {
            leg: any(re.fullmatch(r"s\d+_0\d+", v["seduta_id"]) for v in rows.values())
            for leg, rows in self.by_leg.items()
        }

    def last_number(self, leg: int) -> int:
        return max(self.by_leg.get(leg, {}) or [0])

    def get(self, leg: int, num: int) -> dict | None:
        return self.by_leg.get(leg, {}).get(num)

    def seduta_id(self, leg: int, num: int) -> str:
        row = self.get(leg, num)
        if row:
            return row["seduta_id"]
        return f"s{leg}_{num:03d}" if self._padded.get(leg) else f"s{leg}_{num}"


# --------------------------------------------------------------------------- #
# HTTP
# --------------------------------------------------------------------------- #


class PoliteSession:
    """One HTTP session with a minimum delay between requests and bounded retries."""

    def __init__(self, min_delay: float = HTML_REQUEST_MIN_DELAY_SECONDS):
        self.min_delay = min_delay
        self.http = requests.Session()
        self.http.headers.update(
            {
                "User-Agent": HTTP_USER_AGENT,
                "Accept": "text/html,application/xhtml+xml;q=0.9,*/*;q=0.8",
            }
        )
        self._last_request = 0.0
        self.n_requests = 0

    def _respect_delay(self) -> None:
        wait = self.min_delay - (time.monotonic() - self._last_request)
        if wait > 0:
            time.sleep(wait)
        self._last_request = time.monotonic()

    def get(self, url: str, headers: dict | None = None) -> requests.Response:
        """
        Returns the response for 200, 304 and 404. Retries network errors,
        408/429/5xx and gateway block pages; raises FetchError when retries run out.
        """
        wait = HTML_RETRY_WAIT_SECONDS
        for attempt in range(HTML_REQUEST_MAX_RETRIES + 1):
            self._respect_delay()
            response = None
            try:
                response = self.http.get(url, headers=headers, timeout=HTML_REQUEST_TIMEOUT)
                self.n_requests += 1
                if response.status_code == 200 and b"The requested URL was rejected" in response.content[:4000]:
                    problem = "request rejected by the gateway"
                elif response.status_code in (200, 304, 404):
                    return response
                elif response.status_code in RETRYABLE_STATUS_CODES:
                    problem = f"HTTP {response.status_code}"
                else:
                    raise FetchError(f"HTTP {response.status_code} for {url}")
            except requests.RequestException as e:
                problem = f"{type(e).__name__}: {e}"

            if attempt == HTML_REQUEST_MAX_RETRIES:
                raise FetchError(f"{problem} for {url} after {attempt + 1} attempts")
            delay = DocumentProcessor._retry_after_seconds(response, wait)
            print(f"  {problem} for {url}; retrying in {delay}s ({attempt + 1}/{HTML_REQUEST_MAX_RETRIES})")
            time.sleep(delay)
            wait = min(wait * 2, HTML_RETRY_MAX_WAIT_SECONDS)
        raise FetchError(url)  # unreachable


# --------------------------------------------------------------------------- #
# Cache helpers
# --------------------------------------------------------------------------- #


def _write_atomic(path: str, data: bytes) -> None:
    tmp = path + ".part"
    with open(tmp, "wb") as f:
        f.write(data)
    os.replace(tmp, path)


def load_meta(leg: int, num: int) -> dict | None:
    path = os.path.join(sitting_dir(leg, num), META_FILE)
    if not os.path.isfile(path):
        return None
    with open(path, "r", encoding="utf-8") as f:
        return json.load(f)


def save_meta(meta: dict) -> None:
    folder = sitting_dir(meta["leg"], meta["num"])
    os.makedirs(folder, exist_ok=True)
    data = json.dumps(meta, ensure_ascii=False, indent=2).encode("utf-8")
    _write_atomic(os.path.join(folder, META_FILE), data)


def read_raw(leg: int, num: int, name: str) -> bytes:
    with open(os.path.join(sitting_dir(leg, num), name), "rb") as f:
        return f.read()


def _file_record(url: str, response: requests.Response, body: bytes | None) -> dict:
    record = {"url": url, "status": response.status_code}
    if body is not None:
        record.update(
            {
                "bytes": len(body),
                "sha256": hashlib.sha256(body).hexdigest(),
                "etag": response.headers.get("ETag"),
                "last_modified": response.headers.get("Last-Modified"),
            }
        )
    return record


def _conditional_headers(record: dict | None) -> dict:
    headers = {}
    if record and record.get("etag"):
        headers["If-None-Match"] = record["etag"]
    if record and record.get("last_modified"):
        headers["If-Modified-Since"] = record["last_modified"]
    return headers


def _now() -> str:
    return dt.datetime.now(dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _age_days(date: int | None) -> int | None:
    date = valid_yyyymmdd(date)
    if date is None:
        return None
    return (dt.date.today() - dt.datetime.strptime(str(date), "%Y%m%d").date()).days


def report_status(bozza: str | None, date: int | None) -> str:
    """'draft' for a recent report flagged bozza="true", else 'final'."""
    age = _age_days(date)
    if (bozza or "").strip().lower() == "true" and (age is None or age <= HTML_DRAFT_MAX_AGE_DAYS):
        return "draft"
    return "final"


def _html_meta(text: str, name: str) -> str | None:
    m = re.search(rf'<meta\s+name="{name}"\s+content="([^"]*)"', text, flags=re.I)
    return m.group(1) if m else None


def _looks_like_html(body: bytes) -> bool:
    head = body[:3000].lower()
    return b"<html" in head or b"<!doctype" in head or b"<head" in head


# --------------------------------------------------------------------------- #
# Fetching one sitting
# --------------------------------------------------------------------------- #


def _base_meta(leg: int, num: int, known: KnownSittings) -> dict:
    row = known.get(leg, num)
    return {
        "leg": leg,
        "num": num,
        "family": source_family(leg),
        "seduta_id": known.seduta_id(leg, num),
        "seduta_uri": row["seduta_uri"] if row else f"http://dati.camera.it/ocd/seduta.rdf/{known.seduta_id(leg, num)}",
        "legislatura_uri": legislature_uri(leg),
        "in_convocations_csv": row is not None,
        "csv_date": row["csv_date"] if row else None,
        "url": report_url(leg, num),
    }


def _fetch_family_a(session: PoliteSession, meta: dict, previous: dict | None) -> dict:
    name = "stenografico.htm"
    url = report_base_url(meta["leg"], meta["num"]) + name
    prev_record = (previous or {}).get("files", {}).get(name)
    cached = prev_record and os.path.isfile(os.path.join(sitting_dir(meta["leg"], meta["num"]), name))
    response = session.get(url, headers=_conditional_headers(prev_record) if cached else None)

    if response.status_code == 404:
        return {**meta, "status": "missing", "files": {name: _file_record(url, response, None)}}
    if response.status_code == 304:
        unchanged = {**previous, **meta, "checked_at": _now()}
        unchanged["status"] = report_status(unchanged.get("bozza"), unchanged.get("date"))
        return unchanged

    body = response.content
    if not _looks_like_html(body):
        raise FetchError(f"{url} did not return HTML")
    folder = sitting_dir(meta["leg"], meta["num"])
    os.makedirs(folder, exist_ok=True)
    _write_atomic(os.path.join(folder, name), body)

    text = body.decode("utf-8-sig", errors="replace")
    bozza = (_html_meta(text, "bozza") or "").strip().lower()
    html_date = valid_yyyymmdd(_html_meta(text, "date"))
    title = re.search(r"<title>(.*?)</title>", text, flags=re.S | re.I)
    return {
        **meta,
        "status": report_status(bozza, html_date or meta["csv_date"]),
        "bozza": bozza,
        "date": html_date or meta["csv_date"],
        "date_source": "html" if html_date else "csv",
        "title": re.sub(r"\s+", " ", title.group(1)).strip() if title else None,
        "files": {name: _file_record(url, response, body)},
        "complete": True,
        "fetched_at": _now(),
        "checked_at": _now(),
    }


def legacy_section_files(index_html: str) -> list[str]:
    """Section files of a family-B sitting, in index order (s010.htm, s020.htm, ...)."""
    names = re.findall(r'HREF\s*=\s*"(s\d+[a-z]?\.htm)', index_html, flags=re.I)
    seen, ordered = set(), []
    for name in names:
        name = name.lower()
        if name != "s000.htm" and name not in seen:
            seen.add(name)
            ordered.append(name)
    return ordered


def _fetch_family_b(session: PoliteSession, meta: dict) -> dict:
    base = report_base_url(meta["leg"], meta["num"])
    folder = sitting_dir(meta["leg"], meta["num"])
    response = session.get(base + "s000.htm")
    if response.status_code == 404:
        return {**meta, "status": "missing", "files": {"s000.htm": _file_record(base + "s000.htm", response, None)}}
    index_body = response.content
    if not _looks_like_html(index_body):
        raise FetchError(f"{base}s000.htm did not return HTML")
    os.makedirs(folder, exist_ok=True)
    _write_atomic(os.path.join(folder, "s000.htm"), index_body)
    files = {"s000.htm": _file_record(base + "s000.htm", response, index_body)}

    index_html = index_body.decode("cp1252", errors="replace")
    sections = legacy_section_files(index_html)
    complete = bool(sections)
    for name in list(LEGACY_EXTRA_FILES) + sections:
        url = base + name
        r = session.get(url)
        body = r.content if r.status_code == 200 else None
        if body is not None:
            _write_atomic(os.path.join(folder, name), body)
        elif name in sections:
            complete = False
        files[name] = _file_record(url, r, body)

    title = re.search(r"<TITLE>(.*?)</TITLE>", index_html, flags=re.S | re.I)
    title_text = re.sub(r"\s+", " ", title.group(1)).strip() if title else ""
    title_date = parse_italian_date(title_text)
    return {
        **meta,
        "status": "final" if complete else "partial",
        "date": meta["csv_date"] or title_date,
        "date_source": "csv" if meta["csv_date"] else ("title" if title_date else None),
        "title": title_text,
        "title_date": title_date,
        "sections": sections,
        "files": files,
        "complete": complete,
        "fetched_at": _now(),
        "checked_at": _now(),
    }


def _needs_fetch(previous: dict | None, refetch_days: int, today: dt.date) -> bool:
    if previous is None:
        return True
    if previous.get("status") in ("missing", "draft", "partial", "error"):
        return True
    if previous.get("family") == "B":
        return False  # closed legislatures: once complete, never changes
    age = _age_days(previous.get("date"))
    return age is None or age <= refetch_days


def fetch_sitting(
    session: PoliteSession,
    leg: int,
    num: int,
    known: KnownSittings,
    refetch_days: int = HTML_REFETCH_RECENT_DAYS,
    force: bool = False,
) -> tuple[dict, bool]:
    """Fetches (or re-validates) one sitting. Returns (meta, touched_network)."""
    previous = load_meta(leg, num)
    if not force and not _needs_fetch(previous, refetch_days, dt.date.today()):
        return previous, False

    meta = _base_meta(leg, num, known)
    try:
        if meta["family"] == "A":
            meta = _fetch_family_a(session, meta, None if force else previous)
        else:
            meta = _fetch_family_b(session, meta)
    except Exception as e:  # FetchError, or anything unexpected: record it and move on
        print(f"  ERROR {meta['seduta_id']}: {type(e).__name__}: {e}")
        meta = {**meta, "status": "error", "error": str(e), "checked_at": _now()}
        if previous and previous.get("status") in ("final", "draft"):
            # Keep serving the last good copy; the error is retried next run.
            meta = {**previous, "last_error": str(e), "checked_at": _now()}
    meta.setdefault("checked_at", _now())
    save_meta(meta)
    return meta, True


# --------------------------------------------------------------------------- #
# Enumeration
# --------------------------------------------------------------------------- #


def candidate_numbers(leg: int, known: KnownSittings) -> list[int]:
    """
    Sitting numbers 1..last known sitting (from the CSV or from cached reports);
    fetch_legislature then probes past the last one.
    """
    present = [m["num"] for m in iter_metas([leg]) if m.get("status") != "missing"]
    last = max([known.last_number(leg)] + present)
    return list(range(1, last + 1))


def fetch_legislature(
    session: PoliteSession,
    leg: int,
    known: KnownSittings,
    numbers: list[int] | None = None,
    probe: bool = True,
    refetch_days: int = HTML_REFETCH_RECENT_DAYS,
    force: bool = False,
) -> dict:
    """
    Fetches the given sitting numbers (default: all known), then, if `probe`,
    keeps trying higher numbers until HTML_PROBE_STOP_AFTER_MISSING consecutive
    404s. Returns counters by status.
    """
    numbers = numbers if numbers is not None else candidate_numbers(leg, known)
    stats: dict[str, int] = {}
    misses = 0
    last_present = 0

    def handle(num: int) -> None:
        nonlocal misses, last_present
        meta, touched = fetch_sitting(session, leg, num, known, refetch_days, force)
        status = meta.get("status", "error")
        stats[status] = stats.get(status, 0) + 1
        if touched:
            stats["requested"] = stats.get("requested", 0) + 1
            print(f"  leg {leg} sed {num:4d} {meta['seduta_id']:>10}: {status}"
                  f"{'' if status == 'missing' else ' ' + str(meta.get('date'))}")
        if status == "missing":
            misses += 1
        else:
            misses = 0
            last_present = max(last_present, num)

    for num in numbers:
        handle(num)
    if probe:
        num = max(numbers or [0])
        misses = misses if numbers else 0
        while misses < HTML_PROBE_STOP_AFTER_MISSING:
            num += 1
            handle(num)
    stats["last_present"] = last_present
    return stats


def sample_numbers(leg: int, known: KnownSittings, n: int, seed: int) -> list[int]:
    pool = sorted(known.by_leg.get(leg, {})) or candidate_numbers(leg, known)
    rng = random.Random(f"{seed}-{leg}")
    return sorted(rng.sample(pool, min(n, len(pool))))


# --------------------------------------------------------------------------- #
# Manifest
# --------------------------------------------------------------------------- #


def iter_metas(legislatures) -> list[dict]:
    metas = []
    for leg in legislatures:
        for path in sorted(glob.glob(os.path.join(HTML_RAW_DIR, f"leg{leg}", "sed*", META_FILE))):
            with open(path, "r", encoding="utf-8") as f:
                metas.append(json.load(f))
    return metas


def write_manifest(legislatures, path: str = HTML_MANIFEST_FILE) -> pd.DataFrame:
    rows = []
    for m in iter_metas(legislatures):
        files = m.get("files", {})
        rows.append(
            {
                "legislatura_uri": m.get("legislatura_uri"),
                "leg": m["leg"],
                "num": m["num"],
                "seduta_id": m.get("seduta_id"),
                "seduta_uri": m.get("seduta_uri"),
                "seduta_date": m.get("date"),
                "date_source": m.get("date_source"),
                "csv_date": m.get("csv_date"),
                "family": m.get("family"),
                "status": m.get("status"),
                "in_convocations_csv": int(bool(m.get("in_convocations_csv"))),
                "html_url": m.get("url"),
                "n_files": sum(1 for f in files.values() if f.get("status") == 200),
                "bytes": sum(f.get("bytes", 0) for f in files.values()),
                "fetched_at": m.get("fetched_at"),
            }
        )
    df = pd.DataFrame(rows)
    if not df.empty:
        df = df.sort_values(["leg", "num"])
    os.makedirs(os.path.dirname(path) or ".", exist_ok=True)
    df.to_csv(path + ".part", sep=";", index=False)
    os.replace(path + ".part", path)
    return df
