"""
Builds data/republic_sittings.csv: the sitting number of every Republic Assembly
sitting in data/convocations.csv, used to name outputs `s{LL}{NNNN}`
(see src/sitting_names.py).

    python scripts/build_republic_sittings.py      # from the repository root

Where the number comes from (column `num_source`):
- `url` (legislatures I-X): the PDF link, `.../stenografici/sed0333/sed0333.pdf`.
  Per legislature these cover 1..N with no gaps.
- `date_rank` (XI-XII): the PDF links are opaque (`stenografico/32381.pdf`), so
  sittings are numbered by date, same-day sittings by id. Checked in Dec 2026
  against the transcribed "N. SEDUTA DI ..." and "SEDUTA PRECEDENTE N. ..."
  headers: 50/50 and 206/206 agree in XI, 18/18 and 234/237 in XII (the three
  misses: a reference to the previous legislature, one VLM misread, and the
  mislabeled PDF of s12_32497).
- `seduta_id` (XIII+): the id is the sitting number (`s13_001`, `s19_1`).

Sittings in UNNUMBERED get no number and keep their dati.camera.it id as name.
"""

import os
import sys

import pandas as pd

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from src.config import CONVOCATIONS_FILE, REPUBLIC_SITTINGS_FILE  # noqa: E402
from src.sitting_names import republic_file_id  # noqa: E402

# dati.camera.it links s05_12177 (1972-01-30, a Sunday) to the PDF of sitting
# 333 of 1970-10-14. Sittings 543 and 544 of legislature V fall on 1972-01-18
# and 1972-02-22, so no sitting number is left for this date.
UNNUMBERED = {"s05_12177"}


def main() -> None:
    df = pd.read_csv(CONVOCATIONS_FILE, sep=";")
    df = df[(df["is_assemblea"] == 1) & df["seduta_uri"].str.contains(r"seduta\.rdf/s\d{2}_\d+$", regex=True)].copy()
    df["seduta_id"] = df["seduta_uri"].str.rsplit("/", n=1).str[-1]
    df["leg"] = df["seduta_id"].str[1:3].astype(int)
    df["id_num"] = df["seduta_id"].str.split("_").str[1].astype(int)
    df = df.drop_duplicates("seduta_id").sort_values(["leg", "seduta_date", "id_num"])

    url_num = df["seduta_url"].str.extract(r"/sed(\d+)/sed\d+\.pdf", expand=False).astype(float)
    rank = df.groupby("leg").cumcount() + 1

    df["num"] = pd.NA
    df["num_source"] = ""
    url_legs = df["leg"] <= 10
    rank_legs = df["leg"].isin([11, 12])
    id_legs = df["leg"] >= 13
    df.loc[url_legs, "num"], df.loc[url_legs, "num_source"] = url_num[url_legs], "url"
    df.loc[rank_legs, "num"], df.loc[rank_legs, "num_source"] = rank[rank_legs], "date_rank"
    df.loc[id_legs, "num"], df.loc[id_legs, "num_source"] = df.loc[id_legs, "id_num"], "seduta_id"
    df.loc[df["seduta_id"].isin(UNNUMBERED), ["num", "num_source"]] = [pd.NA, "unnumbered"]
    df["num"] = df["num"].astype("Int64")

    missing = df[df["num"].isna() & ~df["seduta_id"].isin(UNNUMBERED)]
    if not missing.empty:
        raise SystemExit(f"No sitting number for: {', '.join(missing['seduta_id'])}")
    numbered = df.dropna(subset=["num"])
    clashes = numbered[numbered.duplicated(["leg", "num"], keep=False)]
    if not clashes.empty:
        raise SystemExit(f"Sitting numbers used twice:\n{clashes[['seduta_id', 'seduta_date', 'num']]}")
    for leg, g in numbered[numbered["leg"] <= 12].groupby("leg"):
        gaps = sorted(set(range(1, int(g["num"].max()) + 1)) - set(g["num"].astype(int)))
        if gaps:
            print(f"Legislature {leg}: no sitting with number {gaps}")

    df["file_id"] = [
        republic_file_id(leg, num) if pd.notna(num) else pd.NA for leg, num in zip(df["leg"], df["num"])
    ]
    out = df[["seduta_id", "seduta_uri", "seduta_date", "leg", "num", "num_source", "file_id"]]
    out.to_csv(REPUBLIC_SITTINGS_FILE, sep=";", index=False)
    print(f"Wrote {len(out)} sittings to {REPUBLIC_SITTINGS_FILE}: {out['num_source'].value_counts().to_dict()}")


if __name__ == "__main__":
    main()
