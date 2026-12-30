"""Loaders for the session metadata (CSV) and the speaker->Wikidata matches."""
from __future__ import annotations

import csv
import json
import os
import re
import zipfile
from collections import defaultdict
from dataclasses import dataclass, field


@dataclass
class Sitting:
    legislatura_uri: str
    seduta_uri: str
    seduta_id: str          # tail of seduta_uri, e.g. "sr11515"
    date: str               # YYYYMMDD
    url: str                # source PDF url
    is_assemblea: bool
    # HTML pages the blocks were extracted from (Republic XIII-XIX only); each
    # becomes an <idno> of the component's source <bibl>.
    source_urls: list[str] = field(default_factory=list)
    # Printed sitting number, where neither the URL nor the seduta id gives it
    # (Republic XI-XII: the report URL carries an internal document id).
    number: str = ""


@dataclass
class WikidataMatch:
    camera_uri: str
    wikidata_qid: str | None
    parties: list[str] = field(default_factory=list)        # wikidata party QIDs
    party_labels: list[str] = field(default_factory=list)


def _qid_from_uri(uri: str) -> str:
    return uri.rsplit("/", 1)[-1]


def load_convocations(path: str) -> dict[str, Sitting]:
    """Index sittings by seduta_id (the tail of seduta_uri, matching JSON names)."""
    out: dict[str, Sitting] = {}
    with open(path, newline="", encoding="utf-8") as fh:
        reader = csv.DictReader(fh)
        for row in reader:
            seduta_uri = row["seduta_uri"].strip()
            if not seduta_uri:
                continue
            sid = seduta_uri.rsplit("/", 1)[-1]
            url = row["seduta_url"].strip()
            # The Camera dei Fasci documents are all filed under the one sitting
            # sr30001 (554 rows); each row's PDF is the source of a DC00 file.
            dc = re.search(r"/(DC00_sed\d+)\.pdf$", url)
            if dc:
                DC_URLS[dc.group(1)] = url
            if sid in out:
                # first row wins: for sr30001 it is the plenary itself
                # (1939-04-15, leg30/sed001.pdf), not the last DC00 document
                continue
            out[sid] = Sitting(
                legislatura_uri=row["legislatura_uri"].strip(),
                seduta_uri=seduta_uri,
                seduta_id=sid,
                date=row["seduta_date"].strip(),
                url=row["seduta_url"].strip(),
                is_assemblea=row["is_assemblea"].strip() == "1",
            )
    return out


def load_wikidata_matches(path: str) -> dict[str, WikidataMatch]:
    """Index Wikidata matches by camera persona URI.

    The matches are taken as given: this loader never drops or second-guesses
    one. Attribution errors surfaced by `convert.audit_persons` belong to the
    speaker resolution (which persona an utterance points at), not to the
    persona->QID mapping.
    """
    out: dict[str, WikidataMatch] = {}
    with open(path, encoding="utf-8") as fh:
        data = json.load(fh)
    for row in data:
        camera_uri = row.get("camera_uri")
        if not camera_uri:
            continue
        qid = row.get("wikidata_uri")
        if qid in (None, "none", ""):
            qid = None
        parties = []
        for p in row.get("political_party") or []:
            if p and p != "none":
                parties.append(_qid_from_uri(p))
        labels = [l for l in (row.get("political_party_label") or []) if l and l != "none"]
        out[camera_uri] = WikidataMatch(
            camera_uri=camera_uri, wikidata_qid=qid,
            parties=parties, party_labels=labels,
        )
    return out


FASCI_LEG = "http://dati.camera.it/ocd/legislatura.rdf/camera_fasci"
FASCI_SITTING = "http://dati.camera.it/ocd/seduta.rdf/sr30001"
DC_URLS: dict[str, str] = {}   # DC00_sedNNN -> its PDF, filled by load_convocations


def parse_stem(stem: str) -> tuple[str, str]:
    """'sr11515-18740415' -> ('18740415', 'sr11515').

    Files are named `{seduta}-{YYYYMMDD}.json` since 2026-12-18 (before:
    `{YYYYMMDD}_{seduta}_00.json`; see rename_json_files.py)."""
    seduta_id, date = stem.rsplit("-", 1)
    return date, seduta_id


def resolve_sitting(stem: str, convocations: dict[str, Sitting]) -> Sitting | None:
    """Look up a sitting by filename stem; synthesize for the DC (Camera dei Fasci)
    files that are absent from the convocations CSV. Returns None if unresolvable."""
    date, seduta_id = parse_stem(stem)
    if seduta_id in convocations:
        return convocations[seduta_id]
    if seduta_id.startswith("DC"):
        return Sitting(
            legislatura_uri=FASCI_LEG,
            seduta_uri=f"http://dati.camera.it/ocd/seduta.rdf/{seduta_id}",
            seduta_id=seduta_id, date=date, url=DC_URLS.get(seduta_id, ""),
            is_assemblea=True,
        )
    return None


# ---------------------------------------------------------------------------
# Republic (1948-2026): sittings read straight from the SemParlIT zips
# ---------------------------------------------------------------------------
# Members are named `s{LL}{NNNN}-{YYYYMMDD}.json`, legislature and four-digit
# sitting number, as in trips (src/sitting_names.py): the dati.camera.it ids of the
# Republic do not carry the sitting number (`s01_281` is sitting 1 of legislature I).
# republic_sittings.csv, a copy of trips' data/republic_sittings.csv, maps file ids to
# seduta ids; XIII+ sittings missing from it (the 306 recent ones absent from the
# dati.camera.it list) carry their number in the seduta id. A sitting the table leaves
# unnumbered keeps its seduta id as file id. They stay inside the zips on purpose
# (see the semparlit-republic-data note): a source is addressed as
# "zip:<zip path>!<member>" and read through `read_blocks`, which also accepts
# a plain file path, so the 1848-1948 conversion reads exactly what it did.

ZIP_SCHEME = "zip:"
_REP_STEM = re.compile(r"^(s\d{2}(?:\d{4}|_\d+))-(\d{8})$")
_FILE_REP = re.compile(r"^s(\d{2})(\d{4})$")
_DATI_REP = re.compile(r"^s(\d{2})_(\d+)$")
REPUBLIC_SITTINGS = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
                                 "republic_sittings.csv")
_REP_IDS: dict[str, str] = {}      # seduta id -> file id
_REP_SEDUTE: dict[str, str] = {}   # file id -> seduta id


def _load_republic_ids() -> None:
    if not _REP_IDS:
        with open(REPUBLIC_SITTINGS, encoding="utf-8") as fh:
            for r in csv.DictReader(fh, delimiter=";"):
                fid = r["file_id"] or r["seduta_id"]
                _REP_IDS[r["seduta_id"]] = fid
                _REP_SEDUTE[fid] = r["seduta_id"]


def republic_file_id(seduta_id: str) -> str:
    """'s01_282' -> 's010002', the file id of a Republic sitting."""
    _load_republic_ids()
    if seduta_id in _REP_IDS:
        return _REP_IDS[seduta_id]
    m = _DATI_REP.match(seduta_id)
    if m and int(m.group(1)) >= 13:
        return f"s{m.group(1)}{int(m.group(2)):04d}"
    raise ValueError(f"no sitting number for {seduta_id}")


def republic_seduta_id(file_id: str) -> str:
    """'s010002' -> 's01_282', the dati.camera.it seduta id of a Republic file id."""
    _load_republic_ids()
    if file_id in _REP_SEDUTE:
        return _REP_SEDUTE[file_id]
    if _DATI_REP.match(file_id):
        return file_id
    m = _FILE_REP.match(file_id)
    if m and int(m.group(1)) >= 13:
        # XIII-XV ids are zero-padded to three digits (s13_001), later ones are not (s16_1)
        num = int(m.group(2))
        return f"s{m.group(1)}_{num:03d}" if int(m.group(1)) <= 15 else f"s{m.group(1)}_{num}"
    raise ValueError(f"unknown Republic file id {file_id}")
_PRINTED_NO = re.compile(r"^\s*(\d{1,4})\.\s*$")
_ZIPS: dict = {}


def read_blocks(src: str) -> list:
    """JSON blocks of one sitting, from a file path or a 'zip:<zip>!<member>'."""
    if src.startswith(ZIP_SCHEME):
        zpath, member = src[len(ZIP_SCHEME):].split("!", 1)
        zf = _ZIPS.get(zpath)
        if zf is None:
            zf = _ZIPS[zpath] = zipfile.ZipFile(zpath)
        with zf.open(member) as fh:
            return json.load(fh)
    with open(src, encoding="utf-8") as fh:
        return json.load(fh)


def zip_sources(zpaths) -> list[str]:
    """Every per-sitting JSON member of the given zips, as 'zip:' sources."""
    out = []
    for zp in zpaths:
        with zipfile.ZipFile(zp) as zf:
            out += [f"{ZIP_SCHEME}{zp}!{n}" for n in zf.namelist()
                    if n.endswith(".json") and not n.startswith("__MACOSX")]
    return out


def source_stem(src: str) -> str:
    """Basename without .json, for a file path or a zip member."""
    name = src.rsplit("!", 1)[-1] if src.startswith(ZIP_SCHEME) else src
    return name.rsplit("/", 1)[-1][:-5]


def resolve_republic(stem: str, convocations: dict[str, Sitting],
                     blocks: list | None = None) -> Sitting | None:
    """Sitting for a SemParlIT member stem ('s130101-19961125').

    The legislature always comes from the file name: `convocations_merged.csv`
    lags behind the zips (306 recent XVII-XIX sittings are absent from it), so
    for those the sitting is synthesized -- its URI follows the registry's own
    `sNN_NNN` pattern and its source is the stenographic report URL the
    HTML-derived blocks carry (`source_url`)."""
    m = _REP_STEM.match(stem)
    if not m:
        return None
    file_id, date = m.groups()
    seduta_id = republic_seduta_id(file_id)
    leg = seduta_id[1:3]
    legislatura_uri = f"http://dati.camera.it/ocd/legislatura.rdf/repubblica_{leg}"
    number = ""
    for b in (blocks or ())[:15]:
        # XI-XII reports print the sitting number as a lone "138." block
        # right after "RESOCONTO STENOGRAFICO".
        nm = _PRINTED_NO.match(b.get("content") or "")
        if nm:
            number = str(int(nm.group(1)))
            break
    urls = []
    for b in blocks or ():
        u = b.get("source_url")
        if u and u not in urls:
            urls.append(u)
    known = convocations.get(seduta_id)
    if known is not None:
        # The CSV keeps several alternatives joined by '|'; the first is the
        # stenographic report itself.
        url = known.url.split("|")[0].strip()
        return Sitting(legislatura_uri=legislatura_uri, seduta_uri=known.seduta_uri,
                       seduta_id=seduta_id, date=date, url=url,
                       is_assemblea=True, source_urls=urls,
                       number=number if "/stenografico/" in url else "")
    return Sitting(legislatura_uri=legislatura_uri,
                   seduta_uri=f"http://dati.camera.it/ocd/seduta.rdf/{seduta_id}",
                   seduta_id=seduta_id, date=date, url=urls[0] if urls else "",
                   is_assemblea=True, source_urls=urls)


def term_date_bounds(convocations: dict[str, Sitting]) -> dict[str, tuple[str, str]]:
    """Min/max YYYYMMDD date per legislatura_uri."""
    acc: dict[str, list[str]] = defaultdict(list)
    for s in convocations.values():
        if s.date:
            acc[s.legislatura_uri].append(s.date)
    return {leg: (min(ds), max(ds)) for leg, ds in acc.items() if ds}
