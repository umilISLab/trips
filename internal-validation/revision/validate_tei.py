"""RelaxNG validation of a ParlaMint-IT-CD corpus folder (D9).

Validates against Schema-CCBYSA/ (convert/make-schema-ccbysa.sh: the ParlaMint
5.0 schemas with CC BY-SA 4.0 as the only accepted licence):
  root       ParlaMint-teiCorpus(.ana).rng, without resolving xi:include
  listOrg    ParlaMint-listOrg.rng
  listPerson ParlaMint-listPerson.rng, in chunks of 200 persons (libxml2's
             interleave engine mis-reports the whole file)
  taxonomies ParlaMint-taxonomy.rng
  components ParlaMint-TEI(.ana).rng, every component on its own
Usage: python validate_tei.py CORPUS_DIR [--ana] [--engine jing|xmllint]
For annotated components prefer ParlaMint's bundled Jing when Java is available.
Validate the root, registers and taxonomies with xmllint in both modes.
"""
import argparse
import copy
import glob
import os
import shutil
import subprocess
import sys
import tempfile
from concurrent.futures import ThreadPoolExecutor

from lxml import etree

ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", ".."))
SCHEMA = os.path.join(ROOT, "Schema-CCBYSA")
JING = os.path.join(ROOT, "ParlaMint-upstream", "Scripts", "bin", "jing.jar")


def xmllint(rng, files):
    if not files:
        return 0, [f"{rng}: no input files"]
    res = subprocess.run(["xmllint", "--noout", "--relaxng", os.path.join(SCHEMA, rng), *files],
                         capture_output=True, text=True)
    lines = res.stderr.splitlines()
    bad = [line for line in lines if not line.endswith(" validates") and line.strip()]
    validated = {line.removesuffix(" validates") for line in lines if line.endswith(" validates")}
    if res.returncode or validated != set(files):
        bad.append(f"{rng}: xmllint exit {res.returncode}, "
                   f"{len(validated)}/{len(files)} confirmations, first file {files[0]}")
    return len(files), bad


def jing(rng, files):
    """Jing validates each input separately and returns nonzero on any failure."""
    if not files:
        return 0, [f"{rng}: no input files"]
    cmd = ["java", "-Xmx768m", "-XX:ActiveProcessorCount=1", "-jar", JING,
           os.path.join(SCHEMA, rng), *files]
    res = subprocess.run(cmd, capture_output=True, text=True)
    bad = [line for line in (res.stdout + "\n" + res.stderr).splitlines() if line.strip()]
    if res.returncode:
        bad.append(f"{rng}: Jing exit {res.returncode}, first file {files[0]}")
    return len(files), bad


def list_person_chunks(path, tmpdir, size=200):
    root = etree.parse(path).getroot()
    heads = [e for e in root if etree.QName(e).localname == "head"]
    persons = [e for e in root if etree.QName(e).localname == "person"]
    out = []
    for i in range(0, len(persons), size):
        r = etree.Element(root.tag, attrib=dict(root.attrib), nsmap=root.nsmap)
        for e in heads + persons[i:i + size]:
            r.append(copy.deepcopy(e))
        f = os.path.join(tmpdir, f"listPerson-{i // size:03d}.xml")
        etree.ElementTree(r).write(f, encoding="UTF-8", xml_declaration=True)
        out.append(f)
    return out, len(persons)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("corpus")
    parser.add_argument("--ana", action="store_true")
    parser.add_argument("--engine", choices=("auto", "jing", "xmllint"), default="auto")
    parser.add_argument("--workers", type=int, default=4)
    args = parser.parse_args()
    corpus, ana = args.corpus, args.ana
    engine = args.engine
    if engine == "auto":
        engine = "xmllint"
        if ana and os.path.isfile(JING) and shutil.which("java"):
            if subprocess.run(["java", "-version"], capture_output=True).returncode == 0:
                engine = "jing"
    validator = jing if engine == "jing" else xmllint
    sfx = ".ana" if ana else ""
    jobs = []
    roots = glob.glob(os.path.join(corpus, f"ParlaMint-IT-CD{sfx}.xml"))
    jobs.append((f"ParlaMint-teiCorpus{sfx}.rng", roots))
    jobs.append(("ParlaMint-listOrg.rng", glob.glob(os.path.join(corpus, "*-listOrg.xml"))))
    jobs.append(("ParlaMint-taxonomy.rng", glob.glob(os.path.join(corpus, "*taxonomy*.xml"))))
    comps = sorted(glob.glob(os.path.join(corpus, "[12][0-9][0-9][0-9]", f"ParlaMint-IT-CD_*{sfx}.xml")))
    if not comps:
        sys.exit(f"{corpus}: no components")
    with tempfile.TemporaryDirectory() as tmp:
        lp = glob.glob(os.path.join(corpus, "*-listPerson.xml"))
        if len(lp) != 1:
            sys.exit(f"{corpus}: expected one person register, found {len(lp)}")
        chunks, n_persons = list_person_chunks(lp[0], tmp)
        jobs.append(("ParlaMint-listPerson.rng", chunks))
        with ThreadPoolExecutor(max_workers=args.workers) as ex:
            results = list(ex.map(xmllint, *zip(*jobs)))
            print(f"{engine}: {len(comps)} components, {args.workers} workers", flush=True)
            tasks = [ex.submit(validator, f"ParlaMint-TEI{sfx}.rng", comps[i:i + 100])
                     for i in range(0, len(comps), 100)]
            for i, task in enumerate(tasks, 1):
                result = task.result()
                results.append(result)
                if i % 10 == 0 or i == len(tasks) or result[1]:
                    print(f"{min(100*i, len(comps))}/{len(comps)} components, "
                          f"{sum(len(r[1]) for r in results)} error lines", flush=True)
    n = sum(r[0] for r in results)
    bad = [line for r in results for line in r[1]]
    print(f"{corpus}: {len(comps)} components, {len(roots)} root, {n_persons} persons; "
          f"{n} files checked; {len(bad)} error lines")
    for line in bad[:30]:
        print("  ", line[:300])
    sys.exit(1 if bad else 0)


if __name__ == "__main__":
    main()
