#!/bin/bash
# From a merged set of per-sitting CoNLL-U files, build and check the TEI.ana corpus.
# Run with the project's Python environment active or set PYTHON to its interpreter.
set -eu
cd "$(dirname "$0")/../.."
python_bin="${PYTHON:-python3}"
base=ParlaMint-IT-CD.TEI
ana=ParlaMint-IT-CD.TEI.ana
export PYTHONDONTWRITEBYTECODE=1

stage() {
    printf '\n%s  %s\n' "$(date '+%Y-%m-%d %H:%M:%S %Z')" "$1"
}

check_files() {
    "$python_bin" - "$base" "$ana" "$1" <<'PY'
from pathlib import Path
import csv
import json
import sys
from xml.etree import ElementTree as ET

base, ana = map(Path, sys.argv[1:3])
phase = sys.argv[3]
with (base / 'ParlaMint-IT-CD-files.tsv').open(encoding='utf-8', newline='') as f:
    rows = [r['tei_file'] for r in csv.DictReader(f, delimiter='\t')]
names = {s[:-4] for s in rows if s.endswith('.xml')}
if not names or len(names) != len(rows):
    sys.exit('Empty manifest, invalid file name or duplicate sitting')

def match(what, expected, actual):
    missing, extra = expected - actual, actual - expected
    if missing or extra:
        sys.exit(f'{what}: {len(missing)} missing {sorted(missing)[:4]}, '
                 f'{len(extra)} extra {sorted(extra)[:4]}')

def files(folder, suffix):
    expected = {name + suffix for name in names}
    found = {str(f.relative_to(folder)) for f in folder.glob('*/*' + suffix)
             if f.is_file() and f.stat().st_size}
    match(suffix, expected, found)

if phase == 'input':
    files(base, '.xml')
    files(ana, '.conllu')
elif phase == 'components':
    files(ana, '.ana.xml')
    tag_counts = json.loads((ana / 'tagcounts.ana.json').read_text())
    match('tag count records', {Path(n).name + '.ana.xml' for n in names}, set(tag_counts))
elif phase == 'root':
    tree = ET.parse(ana / 'ParlaMint-IT-CD.ana.xml')
    links = [el.attrib['href'] for el in tree.iter('{http://www.w3.org/2001/XInclude}include')]
    if len(links) != len(set(links)):
        sys.exit('Duplicate XInclude in annotated root')
    match('root sittings', {n + '.ana.xml' for n in names}, {s for s in links if '/' in s})
    for href in links:
        if not (ana / href).is_file():
            sys.exit(f'Missing XInclude target {href}')
        if '/' not in href and (base / href).exists() and (base / href).read_bytes() != (ana / href).read_bytes():
            sys.exit(f'Outdated shared metadata {href}')
print(f'{phase} checked against {len(names):,} sittings')
PY
}

trap 'result=$?; stage "Exit code $result"' EXIT
stage 'Checking input files'
check_files input
stage 'Building annotated components'
"$python_bin" -u -m convert.conllu2tei --tei-dir "$base" --ana-dir "$ana" --workers 3
check_files components
stage 'Building annotated corpus root'
"$python_bin" -u -m convert.conllu2tei --tei-dir "$base" --ana-dir "$ana" --root
check_files root
stage 'Validating annotated TEI against Relax NG'
"$python_bin" -u internal-validation/revision/validate_tei.py "$ana" --ana
stage 'Checking segment texts, IDs and dependency links'
"$python_bin" -u -m convert.audit_ana --tei-dir "$base" --ana-dir "$ana" --workers 3
stage 'Annotated corpus checks passed'
