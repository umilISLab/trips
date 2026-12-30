"""Build the three period archives per format, or verify a local candidate.

From the project root (after validating each source tree), run
    python internal-validation/revision/package_deposit.py base
    python internal-validation/revision/package_deposit.py ana
    python internal-validation/revision/package_deposit.py check

'base' prepares the JSON, TEI and three standalone files. 'ana' adds TEI.ana.
Never silently replace an existing release file. Choose a new --dest to rebuild.
The TSV is authoritative for 1948 and 1996, which each straddle a boundary.
"""
import argparse
import csv
import hashlib
import shutil
import subprocess
import tempfile
import zipfile
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from xml.etree import ElementTree as ET

ROOT = Path(__file__).resolve().parents[2]
BASE = ROOT / "ParlaMint-IT-CD.TEI"
ANA = ROOT / "ParlaMint-IT-CD.TEI.ana"
MANIFEST = BASE / "ParlaMint-IT-CD-files.tsv"
PERIODS = {
    "data-1848-1948-json.zip": ("speeches-json.zip", 11691),
    "data-1948-1996-json.zip": ("SemParlIT_leg01-12.zip", 7652),
    "data-1996-2026-json.zip": ("SemParlIT_leg13-19.zip", 5037),
}
SINGLE = [MANIFEST, ROOT / "wikidata_matches.json", ROOT / "speeches_stats.md"]
CHUNK = 1024 * 1024


def same(label, expected, actual):
    if expected != actual:
        raise ValueError(f"{label}: missing {sorted(expected - actual)[:4]}, "
                         f"extra {sorted(actual - expected)[:4]}")


def read_manifest():
    with MANIFEST.open(encoding="utf-8", newline="") as stream:
        rows = list(csv.DictReader(stream, delimiter="\t"))
    counts = Counter(r["json_archive"] for r in rows)
    if counts != {k: v[1] for k, v in PERIODS.items()}:
        raise ValueError(f"Unexpected period counts: {counts}")
    for key in ("json_file", "tei_file"):
        if len({r[key] for r in rows}) != len(rows):
            raise ValueError(f"Duplicate {key}")
        for r in rows:
            p = Path(r[key])
            if not all(r.values()) or p.is_absolute() or len(p.parts) != 2 or ".." in p.parts:
                raise ValueError(f"Invalid record for {p}")
    return rows


def xml_members(rows, folder):
    ana = folder == ANA
    suffix = ".ana.xml" if ana else ".xml"
    root = folder / ("ParlaMint-IT-CD" + suffix)
    includes = [e.attrib["href"] for e in ET.parse(root).iter("{http://www.w3.org/2001/XInclude}include")]
    if len(includes) != len(set(includes)):
        raise ValueError(f"Duplicate XInclude in {root}")
    metadata = {p.name for p in folder.glob("*.xml")}
    if len(metadata) != (9 if ana else 7):
        raise ValueError(f"Unexpected corpus-level files in {folder}: {sorted(metadata)}")
    expected = {r["tei_file"].removesuffix(".xml") + suffix for r in rows}
    same(str(root), expected | (metadata - {root.name}), set(includes))
    same(str(folder), expected, {p.relative_to(folder).as_posix() for p in folder.glob("*/*.xml")})
    for period in PERIODS:
        components = {r["tei_file"].removesuffix(".xml") + suffix
                      for r in rows if r["json_archive"] == period}
        paths = {f"{folder.name}/{name}": folder / name for name in sorted(metadata | components)}
        yield period.replace("-json.", "-tei-ana." if ana else "-tei."), paths


def sha256(path):
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        for chunk in iter(lambda: stream.read(CHUNK), b""):
            digest.update(chunk)
    return digest.hexdigest()


def verify_zip(path, members):
    """Use a second ZIP implementation and compare extracted bytes to the validated XML."""
    print(f"Testing ZIP integrity for {path.name}", flush=True)
    subprocess.run(["unzip", "-tq", str(path)], check=True, stdout=subprocess.DEVNULL)
    print(f"Checking member paths and contents for {path.name}", flush=True)
    with zipfile.ZipFile(path) as archive:
        if len(archive.namelist()) != len(set(archive.namelist())):
            raise ValueError(f"Duplicate ZIP members in {path}")
        names = {x.filename for x in archive.infolist() if not x.is_dir()}
        dirs = {x.filename for x in archive.infolist() if x.is_dir()}
        if dirs - {str(Path(n).parts[0]) + "/" for n in members}:
            raise ValueError(f"Unexpected directories in {path}: {dirs}")
        same(path.name, set(members), names)
        for name, source in members.items():
            if not archive.getinfo(name).file_size:
                raise ValueError(f"Empty {name}")
            if source is None:  # Republican JSON comes directly from the source ZIP.
                continue
            with archive.open(name) as packed, source.open("rb") as original:
                while True:
                    data = packed.read(CHUNK)
                    if data != original.read(CHUNK):
                        raise ValueError(f"{path.name}: content differs from {source}")
                    if not data:
                        break


def write_member(archive, member, file):
    """Keep local and central extraction versions consistent at large offsets.

    zipfile upgrades the central directory record when an entry's offset
    crosses its ZIP64 limit. Set the same version on the local header too,
    since some Info-ZIP releases warn if the two versions differ.
    """
    info = zipfile.ZipInfo.from_file(file, member)
    info.compress_type = zipfile.ZIP_DEFLATED
    if archive.fp.tell() > zipfile.ZIP64_LIMIT:
        info.extract_version = zipfile.ZIP64_VERSION
    with file.open("rb") as src, archive.open(info, "w") as dst:
        shutil.copyfileobj(src, dst, length=CHUNK)


def prepare(dest, name, create, source=None, members=None):
    target = dest / name
    print(f"Checking {name}", flush=True)
    with tempfile.TemporaryDirectory(dir=dest) as scratch:
        path = target
        if not target.exists() and create:
            path = Path(scratch) / name
            if source is not None:
                shutil.copyfile(source, path)
            else:
                with zipfile.ZipFile(path, "x", compression=zipfile.ZIP_DEFLATED,
                                     compresslevel=6, allowZip64=True) as archive:
                    for i, (member, file) in enumerate(members.items(), 1):
                        write_member(archive, member, file)
                        if i % 1000 == 0:
                            print(f"{name} {i}/{len(members)}", flush=True)
        if members is not None:
            verify_zip(path, members)
        digest = sha256(path)
        if source is not None and digest != sha256(source):
            raise ValueError(f"{name} differs from {source}")
        if path != target:
            # Atomically publish the checked local file without overwriting anything.
            target.hardlink_to(path)
        print(f"{name}\t{target.stat().st_size}\t{digest}", flush=True)
        return digest


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("stage", choices=("base", "ana", "check"))
    parser.add_argument("--dest", type=Path, default=ROOT / "release-candidate")
    parser.add_argument("--workers", type=int, default=1, choices=range(1, 4),
                        help="number of XML archives to compress or check in parallel")
    args = parser.parse_args()
    dest = args.dest.resolve()
    create = args.stage != "check"
    if create:
        dest.mkdir(exist_ok=True, parents=True)
    rows = read_manifest()
    hashes = {}
    if args.stage in ("base", "check"):
        for name, (local, _) in PERIODS.items():
            members = {r["json_file"]: (ROOT / r["json_file"] if local == "speeches-json.zip" else None)
                       for r in rows if r["json_archive"] == name}
            hashes[name] = prepare(dest, name, create, ROOT / local, members)
        for p in SINGLE:
            hashes[p.name] = prepare(dest, p.name, create, p)
    folders = {"base": (BASE,), "ana": (ANA,), "check": (BASE, ANA)}[args.stage]
    with ThreadPoolExecutor(max_workers=args.workers) as pool:
        jobs = {name: pool.submit(prepare, dest, name, create, members=members)
                for folder in folders for name, members in xml_members(rows, folder)}
        for name, job in jobs.items():
            hashes[name] = job.result()
    if not create:
        same(str(dest), set(hashes), {p.name for p in dest.iterdir() if p.name != ".DS_Store"})
        # Keep the checksum file separate from the 12 files intended for Dataverse.
        summary = dest.with_name(dest.name + ".sha256")
        body = "".join(f"{digest}  {name}\n" for name, digest in sorted(hashes.items()))
        if summary.exists() and summary.read_text(encoding="ascii") != body:
            raise ValueError(f"Checksum mismatch with {summary}")
        if not summary.exists():
            with summary.open("x", encoding="ascii") as f:
                f.write(body)
        print(f"Verified {len(hashes)} files for {len(rows)} sittings. Checksums in {summary}")


if __name__ == "__main__":
    main()
