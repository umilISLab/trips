"""
File names for sittings.

Kingdom-era dati.camera.it ids already encode legislature and sitting number
(`sr01001` = legislature 1, sitting 1), so their outputs are named after the id.
Republic ids do not: legislatures I-XII use opaque ids (`s01_282` is sitting 2),
XIII-XVIII use `s13_001` and XIX `s19_1`. Republic outputs are therefore named
`s{LL}{NNNN}` (legislature, zero-padded sitting number), e.g.
`s010002_00-19480508.json`; four digits because legislature I reaches sitting 1114.

The sitting numbers of the PDF pipeline come from data/republic_sittings.csv,
built by scripts/build_republic_sittings.py. The HTML pipeline knows them directly.
"""

import os
import re

import pandas as pd

from .config import REPUBLIC_SITTINGS_FILE

_DATI_ID = re.compile(r"s(\d{2})_(\d+)")
_FILE_ID = re.compile(r"s(\d{2})(\d{4})")


def republic_file_id(leg: int, num: int) -> str:
    return f"s{int(leg):02d}{int(num):04d}"


def parse_republic_file_id(file_id: str) -> tuple[int, int] | None:
    """`s010002` -> (1, 2); None for anything else."""
    m = _FILE_ID.fullmatch(file_id)
    return (int(m.group(1)), int(m.group(2))) if m else None


def file_id_from_dati_id(seduta_id: str) -> str:
    """`s19_140` -> `s190140`, for legislatures XIII+ whose ids carry the sitting number."""
    m = _DATI_ID.fullmatch(seduta_id)
    if not m or int(m.group(1)) < 13:
        raise ValueError(f"{seduta_id!r} does not carry a sitting number")
    return republic_file_id(int(m.group(1)), int(m.group(2)))


def load_republic_sittings(path: str = REPUBLIC_SITTINGS_FILE) -> pd.DataFrame:
    if not os.path.isfile(path):
        return pd.DataFrame(columns=["seduta_id", "seduta_uri", "leg", "num", "num_source", "file_id"])
    return pd.read_csv(path, sep=";", dtype={"num": "Int64", "file_id": "string"})


class SittingNamer:
    """Maps dati.camera.it seduta ids to output file ids (identity outside the Republic table)."""

    def __init__(self, path: str = REPUBLIC_SITTINGS_FILE):
        df = load_republic_sittings(path).dropna(subset=["file_id"])
        self.file_ids = dict(zip(df["seduta_id"], df["file_id"]))
        self.seduta_uris = dict(zip(df["file_id"], df["seduta_uri"]))

    def file_id(self, seduta_id: str) -> str:
        return self.file_ids.get(seduta_id, seduta_id)

    def seduta_uri(self, file_id: str) -> str:
        return self.seduta_uris.get(file_id, f"http://dati.camera.it/ocd/seduta.rdf/{file_id}")
