"""Reproduce the coverage figures using the sitting index and the reviewed exclusions."""
import csv
from collections import Counter
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
INDEX = ROOT / "ParlaMint-IT-CD.TEI/ParlaMint-IT-CD-files.tsv"
EXCLUSIONS = ROOT / "internal-validation/unprocessed_sittings.csv"

# Two Republican records link to other sittings' reports (Technical Validation).
WRONG_REPORT = {("s05_12177", "19720130"), ("s12_32497", "19941205")}
ARTEFACTS = {"duplicate_of_processed", "combined_record",
             "legX_misattributed_duplicate", "legX_misattributed_unresolved_date"}
ABSENT = {"genuinely_missing", "recoverable"}


def records(path, delimiter=","):
    with path.open(encoding="utf-8", newline="") as f:
        yield from csv.DictReader(f, delimiter=delimiter)


def key(row):
    return row["seduta_uri"].rsplit("/", 1)[-1], row["seduta_date"]


def main():
    portal = [r for r in records(ROOT / "convocations_merged.csv") if r["is_assemblea"] == "1"]
    corpus = list(records(INDEX, "\t"))
    if len({r["tei_file"] for r in corpus}) != len(corpus):
        raise ValueError("Duplicate files in the corpus index")
    # sr30001 covers 554 different files. Keep multiplicity on both sides.
    listed = Counter(r["seduta_uri"] for r in portal)
    included = Counter(r["sitting_uri"] for r in corpus)
    matched = sum((listed & included).values())
    remaining = Counter(key(r) for r in portal if r["seduta_uri"] not in included)
    extra = [r for r in corpus if r["sitting_uri"] not in listed]
    if matched + sum(remaining.values()) != len(portal) or matched + len(extra) != len(corpus):
        raise ValueError("Partial match for a repeated URI requires review")
    reviewed = list(records(EXCLUSIONS))
    reviewed_keys = Counter(key(r) for r in reviewed) + Counter(WRONG_REPORT)
    if remaining != reviewed_keys:
        raise ValueError(f"Unreviewed records {remaining-reviewed_keys}, stale exclusions {reviewed_keys-remaining}")
    categories = Counter(r["category"] for r in reviewed)
    unknown = categories.keys() - ARTEFACTS - ABSENT
    if unknown:
        raise ValueError(f"Unknown exclusion categories {unknown}")
    artefacts = sum(categories[k] for k in ARTEFACTS)
    missing = sorted(WRONG_REPORT | {key(r) for r in reviewed if r["category"] in ABSENT},
                     key=lambda item: item[1])
    total = len(portal) - artefacts
    if total != matched + len(missing):
        raise ValueError("Missing sitting totals do not reconcile")
    last = max(r["seduta_date"] for r in portal)
    after = sum(r["date"].replace("-", "") > last for r in extra)
    print(f"Portal {min(r['seduta_date'] for r in portal)}–{last}: {len(portal):,} records")
    print(f"Matched {matched:,} ({matched/len(portal):.1%}), unmatched {len(portal)-matched:,}")
    print(f"Artefacts {artefacts:,}, absent {len(missing)}: {missing}")
    print(f"Coverage {matched:,}/{total:,} = {matched/total:.2%}")
    print(f"Additional sittings {len(extra):,}, after {last}: {after:,}")
    print(dict(sorted(Counter(r['legislature'] for r in extra).items())))


if __name__ == "__main__":
    main()
