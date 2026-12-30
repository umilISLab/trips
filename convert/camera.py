"""Batched dati.camera.it SPARQL enrichment: canonical person names, the
mandate register, and the government register.

The person identifiers of this corpus ARE dati.camera personas
(http://dati.camera.it/ocd/persona.rdf/pNNNN), and the portal serves the
registry's canonical `foaf:surname` / `foaf:firstName` for them. This is the
authoritative source for name parts -- Wikidata lacks a family name (P734)
for over a thousand of the historical deputies, and the OCR speaker labels
are noisy (all-caps, sometimes multi-signatory strings).

Same cache discipline as `wikidata.py`: only successfully-queried batches are
written; failed batches stay uncached so a re-run retries exactly those.
"""
from __future__ import annotations

import json
import os
import re
import time

import requests

ENDPOINT = "https://dati.camera.it/sparql"
USER_AGENT = "ParlaMint-IT-CD-converter/1.0 (research; https://github.com/umilISLab/trips)"
BATCH = 150
SLEEP = 1.0
RETRIES = 5
BACKOFF = [10, 30, 60, 120, 180]

QUERY_TMPL = """
SELECT ?p ?cognome ?nome WHERE {
  VALUES ?p { %s }
  ?p <http://xmlns.com/foaf/0.1/surname> ?cognome .
  OPTIONAL { ?p <http://xmlns.com/foaf/0.1/firstName> ?nome }
}
"""

PERSONA_NS = "http://dati.camera.it/ocd/persona.rdf/"
ROW_CAP = 10000

# Every period the registry records in which a persona could address the
# Chamber, as "YYYYMMDD-YYYYMMDD" literals: parliamentary mandates
# (rif_mandatoCamera / -Senato) *and* government office (rif_membroGoverno) --
# a minister or undersecretary speaks in the Chamber whether or not they hold a
# seat, and senators do so as members of the government. This is the
# authoritative answer to "when could this person have spoken", which the @who
# attributions are checked against (1.2 B/C/D), and, at day precision, the
# source of every <affiliation>'s @from/@to (2.2 a) -- the mandate also carries
# `ocd:rif_leg`, so one pass gives the term it belongs to as well.
# Kingdom-era mandates also hang off rif_mandatoCamera (only the mandate
# object lives in mandatoRegno.rdf); rif_mandatoRegno is not a predicate.
#
# Harvested in bulk (one predicate at a time, paged) rather than per-persona:
# constraining with VALUES makes the endpoint join persona-by-persona and costs
# ~90s per 150 URIs, while an unconstrained page of 10,000 rows returns in ~1s.
# The whole register is small enough to pull down and filter locally.
# Partitioned by persona-id prefix rather than LIMIT/OFFSET: the endpoint caps
# a result set at 10,000 rows, and paging with OFFSET needs an ORDER BY over
# the whole set, which times out (503). Prefix partitions are disjoint and
# deterministic, and any partition that hits the cap is split one digit deeper.
MANDATE_FULL_TMPL = """
SELECT ?p ?date ?leg WHERE {
  ?p <http://dati.camera.it/ocd/%s> ?m .
  ?m <http://purl.org/dc/elements/1.1/date> ?date .
  OPTIONAL { ?m <http://dati.camera.it/ocd/rif_leg> ?leg }
  FILTER(STRSTARTS(STR(?p), "%s"))
}
"""
# Government office. `incaricoGovernativo` is the role (Ministro,
# Sottosegretario, PRESIDENTE DEL CONSIGLIO, ...), `rif_governo` the cabinet,
# `rif_organoGoverno` the ministry and `rdfs:label` the registry's own written
# form of the office -- everything <affiliation> needs under guidelines 5.1.1.
# The label matters twice over: the Republic-era records (from I De Gasperi on)
# leave `incaricoGovernativo` unset, and only the label says whether the office
# was a ministry or an undersecretaryship.
# The persona-prefix filter is not just partitioning here: `rif_membroGoverno`
# is asserted by the cabinet and the ministry as well as by the person, so
# without it every office would be counted three times.
GOVERNMENT_TMPL = """
SELECT ?p ?date ?inc ?g ?og ?label WHERE {
  ?p <http://dati.camera.it/ocd/rif_membroGoverno> ?m .
  ?m <http://purl.org/dc/elements/1.1/date> ?date .
  OPTIONAL { ?m <http://dati.camera.it/ocd/incaricoGovernativo> ?inc }
  OPTIONAL { ?m <http://dati.camera.it/ocd/rif_governo> ?g }
  OPTIONAL { ?m <http://dati.camera.it/ocd/rif_organoGoverno> ?og }
  OPTIONAL { ?m <http://www.w3.org/2000/01/rdf-schema#label> ?label }
  FILTER(STRSTARTS(STR(?p), "%s"))
}
"""
# The cabinets themselves (~294 rows, no partitioning needed): 78 of them are
# Kingdom-era, `governo.rdf/grNN`, running from I Balbo (1848-03-16) to
# I De Gasperi (1945-12-10); the `gNN` series continues past the corpus.
GOVERNMENTS_TMPL = """
SELECT DISTINCT ?g ?label ?date WHERE {
  ?g a <http://dati.camera.it/ocd/governo> ;
     <http://www.w3.org/2000/01/rdf-schema#label> ?label ;
     <http://purl.org/dc/elements/1.1/date> ?date .
}
"""
# Ministry names, per cabinet (`ogr10_16` = ministry 16 of cabinet gr10).
ORGANS_TMPL = """
SELECT DISTINCT ?og ?label WHERE {
  ?og a <http://dati.camera.it/ocd/organoGoverno> ;
      <http://www.w3.org/2000/01/rdf-schema#label> ?label .
}
"""
# The official period of each legislative term -- when the Chamber was
# constituted and when it was dissolved, which is not the same as the span of
# the sittings this corpus happens to hold: a term is dissolved weeks after its
# last sitting, and deputies are elected before its first. The mandates are
# dated against the former, so the <event> must be too.
TERMS_TMPL = """
SELECT DISTINCT ?leg ?date WHERE {
  ?leg a <http://dati.camera.it/ocd/legislatura> ;
       <http://purl.org/dc/elements/1.1/date> ?date .
}
"""

# Words that stay lowercase inside an Italian surname? None: Italian usage
# capitalizes particles in surnames ("De Courten", "Di Rudinì", "D'Ondes").
_ALPHA_RUN = re.compile(r"[^\W\d_]+", re.UNICODE)


def title_name(s: str | None) -> str | None:
    """ALL-CAPS registry form -> display form: DE COURTEN -> De Courten,
    D'ONDES REGGIO -> D'Ondes Reggio, ROMANIN-JACUR -> Romanin-Jacur."""
    if not s:
        return None
    s = " ".join(s.split()).lower()
    return _ALPHA_RUN.sub(lambda m: m.group(0)[0].upper() + m.group(0)[1:], s)


def _post(query: str, retries: int = RETRIES):
    """POST a query: a batch of URIs in a GET query string exceeds the
    server's URL length limit (HTTP 414).

    Retries 5xx/429 -- the endpoint returns 503 when queries arrive too fast
    or a scan runs long -- and gives up on other 4xx, which are permanent.
    """
    last = None
    for attempt in range(retries):
        try:
            resp = requests.post(
                ENDPOINT,
                data={"query": query, "format": "application/sparql-results+json"},
                headers={"User-Agent": USER_AGENT,
                         "Accept": "application/sparql-results+json"},
                timeout=300,
            )
            if resp.status_code >= 500 or resp.status_code == 429:
                raise requests.HTTPError(f"{resp.status_code}", response=resp)
            resp.raise_for_status()
            return resp.json()["results"]["bindings"]
        except requests.HTTPError as exc:
            status = exc.response.status_code if exc.response is not None else 0
            if 400 <= status < 500 and status != 429:
                raise
            last = exc
        except Exception as exc:  # noqa: BLE001 - transient network errors
            last = exc
        wait = BACKOFF[min(attempt, len(BACKOFF) - 1)]
        print(f"[camera]   retry {attempt+1}/{retries} after {last}; waiting {wait}s")
        time.sleep(wait)
    raise RuntimeError(f"all {retries} attempts failed") from last


def _request(uris: list[str]) -> dict[str, dict]:
    values = " ".join(f"<{u}>" for u in uris)
    out: dict[str, dict] = {}
    for r in _post(QUERY_TMPL % values):
        uri = r["p"]["value"]
        rec = out.setdefault(uri, {"cognome": None, "nome": None})
        if r.get("cognome"):
            rec["cognome"] = " ".join(r["cognome"]["value"].split()) or None
        if r.get("nome"):
            rec["nome"] = " ".join(r["nome"]["value"].split()) or None
    return out


def _run_batch(uris: list[str], fn=None) -> dict:
    fn = fn or _request
    last_exc = None
    for attempt in range(RETRIES):
        try:
            return fn(uris)
        except requests.HTTPError as exc:
            # 4xx (except 429) is permanent -- retrying can't help
            status = exc.response.status_code if exc.response is not None else 0
            if 400 <= status < 500 and status != 429:
                raise
            last_exc = exc
        except Exception as exc:  # noqa: BLE001 - transient endpoint errors
            last_exc = exc
            wait = BACKOFF[min(attempt, len(BACKOFF) - 1)]
            print(f"[camera]   attempt {attempt+1}/{RETRIES} failed: {exc}; "
                  f"retrying in {wait}s")
            time.sleep(wait)
    raise RuntimeError(f"all {RETRIES} attempts failed") from last_exc


def _harvest(uris, cache_path, fn, empty, label, refresh=False):
    """Batched, cached harvest. Only successfully-queried batches are written,
    so a failed batch is retried (and only it) on the next run."""
    cache: dict = {}
    if os.path.exists(cache_path) and not refresh:
        with open(cache_path, encoding="utf-8") as fh:
            cache = json.load(fh)

    todo = sorted(u for u in uris if u and u not in cache)
    if not todo:
        return cache

    print(f"[camera] querying {label} for {len(todo)} URIs in batches of {BATCH}...")
    failed = 0
    for i in range(0, len(todo), BATCH):
        batch = todo[i:i + BATCH]
        try:
            res = _run_batch(batch, fn)
        except Exception as exc:  # noqa: BLE001 - give up, do NOT cache
            failed += len(batch)
            print(f"[camera] batch {i//BATCH} gave up ({exc}); "
                  f"leaving {len(batch)} URIs uncached for a later re-run")
            continue
        for u in batch:
            # absence is an answer worth caching: the registry is stable
            cache[u] = res.get(u, empty() if callable(empty) else empty)
        with open(cache_path, "w", encoding="utf-8") as fh:
            json.dump(cache, fh, ensure_ascii=False, indent=1)
        print(f"[camera]  {min(i+BATCH, len(todo))}/{len(todo)}")
        time.sleep(SLEEP)

    if failed:
        print(f"[camera] DONE with {failed} URIs still uncached (transient "
              f"errors). Re-run the same command to retry just those.")
    return cache


def fetch_names(uris: set[str], cache_path: str, refresh: bool = False) -> dict[str, dict]:
    """{camera_uri: {"cognome": str|None, "nome": str|None}}, cached."""
    return _harvest(uris, cache_path, _request,
                    lambda: {"cognome": None, "nome": None}, "names", refresh)


# Persona ids are p<digits> or pr<digits>, so "r" belongs in the split
# alphabet: splitting ".../p" into p0..p9 alone would drop every pr*.
_SPLIT_ALPHABET = "0123456789r"
_FULL_PERIOD_RE = re.compile(r"^(\d{8})-(\d{8})$")


def _paged(tmpl_args, sink, prefix=PERSONA_NS + "p", depth=0) -> int:
    """Run a persona-prefixed query, splitting the prefix whenever the server
    truncates the result set at ROW_CAP, and feed every row to `sink`.

    `tmpl_args` is a callable prefix -> query string, so the same recursion
    serves templates with and without a predicate slot.
    """
    time.sleep(SLEEP)
    rows = _post(tmpl_args(prefix))
    if len(rows) >= ROW_CAP and depth < 5:
        return sum(_paged(tmpl_args, sink, prefix + c, depth + 1)
                   for c in _SPLIT_ALPHABET)
    for r in rows:
        sink(r)
    return len(rows)


def _period(row) -> tuple[str, str] | None:
    """dc:date "18500327-18531120" -> ("18500327", "18531120")."""
    m = _FULL_PERIOD_RE.match(row["date"]["value"].strip())
    return (m.group(1), m.group(2)) if m else None


def _val(row, key):
    return row[key]["value"] if key in row else None


def fetch_register(cache_path: str, refresh: bool = False) -> dict:
    """The whole dati.camera office register, day-precision, in one cache.

        {"mandates":    {persona_uri: [{body, from, to, leg}]},
         "government":  {persona_uri: [{from, to, role, gov, organ, label}]},
         "governments": {governo_uri: {label, from, to}},
         "organs":      {organoGoverno_uri: label},
         "terms":       {legislatura_uri: {from, to}}}

    Harvested exhaustively rather than per-persona: constraining with VALUES
    makes the endpoint join persona-by-persona (~90s per 150 URIs), while an
    unconstrained prefix page returns in ~1s. A persona absent from the result
    simply holds no office the registry knows of -- so this is all-or-nothing
    and `"complete"` marks a finished harvest, rather than the per-URI presence
    test the batched caches use.
    """
    if os.path.exists(cache_path) and not refresh:
        with open(cache_path, encoding="utf-8") as fh:
            cached = json.load(fh)
        if cached.get("complete"):
            return cached

    mandates: dict[str, list] = {}
    government: dict[str, list] = {}

    def mandate_sink(body):
        def sink(r):
            p = _period(r)
            if p:
                mandates.setdefault(r["p"]["value"], []).append(
                    {"body": body, "from": p[0], "to": p[1], "leg": _val(r, "leg")})
        return sink

    def gov_sink(r):
        p = _period(r)
        if p:
            government.setdefault(r["p"]["value"], []).append(
                {"from": p[0], "to": p[1], "role": _val(r, "inc"),
                 "gov": _val(r, "g"), "organ": _val(r, "og"),
                 "label": _val(r, "label")})

    for pred, body in (("rif_mandatoCamera", "camera"),
                       ("rif_mandatoSenato", "senato")):
        n = _paged(lambda pfx, _p=pred: MANDATE_FULL_TMPL % (_p, pfx),
                   mandate_sink(body))
        print(f"[camera] {pred}: {n} rows")

    n = _paged(lambda pfx: GOVERNMENT_TMPL % pfx, gov_sink)
    print(f"[camera] rif_membroGoverno: {n} rows")

    governments = {}
    for r in _post(GOVERNMENTS_TMPL):
        p = _period(r)
        if p:
            governments[r["g"]["value"]] = {"label": r["label"]["value"].strip(),
                                            "from": p[0], "to": p[1]}
    print(f"[camera] governments: {len(governments)}")

    organs = {r["og"]["value"]: r["label"]["value"].strip()
              for r in _post(ORGANS_TMPL)}
    print(f"[camera] government organs: {len(organs)}")

    terms = {}
    for r in _post(TERMS_TMPL):
        p = _period(r)
        if p:
            terms[r["leg"]["value"]] = {"from": p[0], "to": p[1]}
    print(f"[camera] legislative terms: {len(terms)}")

    out = {"complete": True,
           "terms": terms,
           "mandates": {u: sorted(v, key=lambda d: (d["from"], d["to"]))
                        for u, v in sorted(mandates.items())},
           "government": {u: sorted(v, key=lambda d: (d["from"], d["to"]))
                          for u, v in sorted(government.items())},
           "governments": governments,
           "organs": organs}
    with open(cache_path, "w", encoding="utf-8") as fh:
        json.dump(out, fh, ensure_ascii=False, indent=1)
    return out


def fetch_mandates(uris: set[str], cache_path: str,
                   refresh: bool = False) -> dict[str, list]:
    """{camera_uri: [[start_year, end_year], ...]} of every period in which the
    persona held a parliamentary mandate or government office.

    An empty list means the registry records neither for that persona (royal
    appointees, officials, ...), not that the lookup failed. This is the
    years-only projection of `fetch_register` that the @who audit (1.2 B/C/D)
    consumes; the day-precision records live in the register cache.
    """
    if os.path.exists(cache_path) and not refresh:
        with open(cache_path, encoding="utf-8") as fh:
            cached = json.load(fh)
        if not set(uris) - set(cached):
            return cached

    reg = fetch_register(register_path(cache_path), refresh=refresh)
    periods: dict[str, set] = {}
    for source in ("mandates", "government"):
        for uri, recs in reg[source].items():
            for rec in recs:
                periods.setdefault(uri, set()).add(
                    (int(rec["from"][:4]), int(rec["to"][:4])))

    out = {u: sorted(periods.get(u, ())) for u in uris}
    with open(cache_path, "w", encoding="utf-8") as fh:
        json.dump(out, fh, ensure_ascii=False, indent=1)
    return out


def register_path(mandates_cache_path: str) -> str:
    """camera_mandates.cache.json -> camera_register.cache.json (same dir)."""
    return os.path.join(os.path.dirname(mandates_cache_path),
                        "camera_register.cache.json")
