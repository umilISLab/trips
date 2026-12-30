# ParlaMint-IT-CD converter

The converter produces a [ParlaMint](https://clarin-eric.github.io/ParlaMint/)
5.0 corpus of Chamber of Deputies reports for 1848–2026. A merged run includes
24,380 sittings, with a separate linguistically annotated tree.

## Inputs

Run from the repository root. To work from the deposit, unpack
`data-1848-1948-json.zip` there and give the other two archives their working
names `SemParlIT_leg01-12.zip` and `SemParlIT_leg13-19.zip`. Leave these zipped.

- `speeches-json/*.json` contains the historical sittings, e.g. `sr01001-18480508.json`.
- `convocations_merged.csv` and `republic_sittings.csv` are copies of the tables in
  the TRIPS `data/` directory.
- `wikidata_matches.json` is the deposited camera persona to Wikidata alignment.
- `register_supplement.json` supplies open mandates and offices missing from
  the historical snapshot of the register. `speaker_uri_corrections.json`
  records historical attribution corrections.
- `ParlaMint-upstream/` is the [upstream repository](https://github.com/clarin-eric/ParlaMint)
  with the shared taxonomies and schemas. The revision used commit `d5e880fb`.

Two SPARQL endpoints are queried for person metadata, each with a resumable
on-disk cache: Wikidata (`wikidata_persons.cache.json` — sex, birth/death,
name parts) and dati.camera (`camera_persons.cache.json` — the registry's
canonical `cognome`/`nome` for the persona URIs that our person ids come
from). Skip them with `--no-wikidata` / `--no-camera`.

`person_match_overrides.json` (optional, absent by default) can list Wikidata
matches proven wrong; the converter then drops those QIDs, so the person keeps
its registry name but gains no false biography.

## Auditing @who attributions (`audit_persons.py`)
```bash
python -m convert.audit_persons                  # uses the cached scan
python -m convert.audit_persons --refresh-scan   # after regenerating the TEI
```
Checks every `@who` against dati.camera's mandate register — the periods in
which the persona held a seat or government office
(`camera_mandates.cache.json`, harvested by `camera.fetch_mandates`) — versus
the years it actually speaks (`person_spans.cache.json`, scanned from the
components). Utterances dated outside all of a persona's periods cannot be
theirs. Findings are split into `outside-career` (strong evidence of a
namesake collision) and `mandate-gap` (weak: the Kingdom-era register is
incomplete). Writes `internal-validation/person-match-audit.tsv`; the
narrative report is `person-match-audit.md` next to it.

## Output (`ParlaMint-IT-CD.TEI/`)
- `ParlaMint-IT-CD.xml` — `teiCorpus` root (corpus header + XIncludes).
- `ParlaMint-IT-CD-listPerson.xml`, `ParlaMint-IT-CD-listOrg.xml`.
- `ParlaMint-taxonomy-*.xml` — copied from upstream.
- `YYYY/ParlaMint-IT-CD_YYYY-MM-DD[-N].xml` — one component per sitting.

## Usage

Use a fresh destination for a new build. The following example assumes a
working directory without a previous conversion. The full command explicitly
selects the directory expected by the other scripts.

```bash
python -m pip install -r convert/requirements.txt
python -m convert --all --page-breaks --out ParlaMint-IT-CD.TEI
```

This writes one root, six shared XML files, component files in year folders
and `ParlaMint-IT-CD-files.tsv`. Each TSV row links the two representations
to a sitting URI, legislature, date and source URL. The TSV ships separately.
Without `--all` or `--republic`, the default is the historical series alone.
For a local test without network enrichment, use a separate output directory.

```bash
python -m convert --no-wikidata --no-camera --limit 50 --out sample.TEI
python -m convert --files sr01001-18480508 --out one.TEI
```

Wikidata results are cached in `wikidata_persons.cache.json`. To reproduce the
revision using the cached Chamber register and names, add
`--cached-camera-names` to the merged run. Live authority data change over time.

### Republic, 1948–2026 (`--republic`)
```bash
python -m convert --republic --page-breaks             # -> ParlaMint-IT-CD.TEI-rep/
python -m convert --republic --cached-camera-names ... # dati.camera SPARQL down
python -m convert --republic --files s010001-19480508 --out one.TEI
```
Reads `SemParlIT_leg01-12.zip` and `SemParlIT_leg13-19.zip` in place
(`--zips`); nothing is extracted into `speeches-json/`. The legislature comes
from the member name (`s{LL}{NNNN}-{YYYYMMDD}`), because
`convocations_merged.csv` lags behind the zips (306 XVII–XIX sittings are
missing; those are synthesized from the file name and the blocks'
`source_url`). Differences from the 1848–1948 run, all confined to Republican
sittings:
- `TEI/@ana` and `text/@ana` take the shared subcorpus category by date:
  `#reference` to 2020-01-30, `#covid` from 2020-01-31, `#covid #war` from
  2022-02-24;
- XI–XII report URLs carry an internal document id, so the sitting number is
  read from the printed "NNN." block after "RESOCONTO STENOGRAFICO";
- XIII–XIX are HTML-derived: every `source_url` becomes an extra `<idno>` of
  the source `<bibl>`, and no `<pb>` is emitted;
- `projectDesc` describes the Republican scope; the root `catRef` is the union
  of the terms' categories (`#parla.bi #parla.lower`).
The cached Chamber register kept only closed terms. The supplement covers
legislature XIX, open mandates and available records for the Meloni cabinet.
The government portfolio vocabulary in `government.py` supplies English
translations while preserving the original Italian labels. An unrecognised
office keeps its Italian label alone.

## Non-speech parentheticals (`nonspeech.py`)
Stage directions and editorial formulas printed inside speech text —
"(Applausi)", "(Ilarità — Rumori)", "(L'interrogante chiede la risposta
scritta)" — are extracted out of `<seg>`, splitting the seg at the
extraction point. Recognition is a high-precision closed-vocabulary grammar;
see `internal-validation/parentheticals-report.md` for rules and census.

```bash
python -m convert.nonspeech               # dry-run census over speeches-json/
python -m convert.nonspeech --apply       # rewrite the JSON in place: utterance
                                          #   blocks are split, extracted stage
                                          #   directions become plain
                                          #   type="note" blocks (no extra fields)
```
The vocal/kinesic/incident/note distinction is made only at TEI-conversion
time: `component.py` runs `classify_note` over every plain note block whose
content is fully parenthesized — extracted *and* pre-existing ones — and
emits `<vocal>`/`<kinesic>`/`<incident>` (with `<desc>`) without closing the
running `<u>`; unrecognized notes stay `<note>` and close the utterance as
before. The keyword→type mapping follows ParlaMint-IT (Agnoloni et al. 2022,
§4: *applausi* → kinesic/applause, *brusio* → vocal/noise, *commenti* →
vocal/speaking, *ilarità* → vocal/laughter, *proteste*/*richiami* →
vocal/shouting, physical events → incident). `component.py` also applies the
same extraction on the fly to `text` blocks, so unprocessed (future) JSON
converts cleanly too.

## Speaker reattribution (`respeaker.py`)
The speaker resolution behind `speaker_uri` matches an OCR'd surname against
the dati.camera registry approximately, and sometimes lands on a different
surname entirely (`COMPANS`→Compagna, `NITTI`→Togliatti). A block is
reattributed when the label prints a registry surname verbatim, exactly one
persona carries it and held office on the sitting date, and the assigned name
is absent from the label under any word segmentation or J/I spelling. Only the
first printed surname counts, so a multi-signatory label stays with its first
signatory. Rules and census: `internal-validation/speaker-resolution-fixes.md`.

```bash
python -m convert.respeaker                        # rebuild the changelog + report
python -m convert.respeaker --write-json           # dry-run the JSON rewrite
python -m convert.respeaker --write-json --apply   # rewrite speeches-json in place
```
`speaker_uri_corrections.json` is a **cumulative** changelog keyed by
`<label>|<assigned id>|<year>`; re-running merges into it rather than replacing
it, because once the corrections are in the JSON a fresh scan finds nothing
left to fix and an overwriting build would erase its own record.

The converter applies the same changelog (`--no-corrections` to skip), which is
a no-op on already-corrected JSON — it is there so that JSON added or
re-extracted later is corrected too. **The JSON and the TEI must always state
the same data**, the TEI merely expressing it with additional structure, so any
change of this kind is written to both.

## Mapping notes
- `text` blocks with a single resolved speaker → `<u who="#pid" ana="#chair|#regular">`,
  each block becoming a `<seg>`; consecutive same-speaker blocks merge into one `<u>`.
  Without a resolved `@who` the printed speaker label is what decides the merge, so a
  run of blocks carrying the same label stays one `<u>` while a change of label opens
  a new one.
- A `speaker` of literally `"unknown"` still makes the block an utterance, but emits no
  `<note type="speaker">` — the source document never printed the word "unknown".
- Ambiguous attribution (multiple `speaker_uri`) → `<u>` with **no** `@who`, plus a
  `<note type="speaker">` listing the candidate person refs.
- Unresolved speaker (no `speaker_uri`) → `<u>` with **no** `@who`. Per the ParlaMint
  guidelines the attribute is omitted rather than pointed at a shared `unknown`
  person, which would falsely assert that all such utterances share one speaker.
- Speakerless narrative → `<note>`; `note`/`footnote`/`table` → `<note [type=...]>`;
  `section-header` → `<head>` on a new div; `page-header` → dropped.
- Divs with at least one utterance are `type="debateSection"`; note-only divs are
  `type="commentSection"` (per the ParlaMint schema).

## Linguistic annotation (`annotate.py` → `conllu2tei.py`)
Produces the annotated corpus `ParlaMint-IT-CD.TEI.ana/`, replicating the
pipeline ParlaMint-IT declares in its own `.ana` root `<appInfo>`: **one**
Stanza pipeline over **one** tokenisation, doing tokenise, MWT, lemma,
UPOS/XPOS/FEATS, UD dependencies *and* NER together — the 2022 paper's own
lesson, since their separate ItaliaNLP NER forced an error-prone re-alignment
of two tokenisations.

```bash
pip install stanza torch
python -c "import stanza; stanza.download('it', package='isdt', processors={'ner':'fbk'})"

python -m convert.annotate --workers 6 --threads 1    # TEI -> .conllu (resumable)
python -m convert.conllu2tei                          # .conllu -> .ana.xml (3 workers)
python -m convert.conllu2tei --root                   # root .ana + taxonomies
python -m convert.audit_ana                           # ALWAYS run this
```
For the merged build, once all CoNLL-U files are present, run
`bash internal-validation/revision/build_annotated.sh`. This checks the
manifest before conversion, verifies all XIncludes and runs both Relax NG
validation and a segment and dependency audit. Set `PYTHON` to the
environment's interpreter if it differs from `python3`.

Earlier runs with long-lived workers sometimes lost XML identifiers.
The converter builds the tokens in the destination XML document and checks
their IDs before saving. It recycles worker processes after batches of
64 components per worker and records tag counts after each batch.
Retrying resumes from files with saved counts. Regenerate a changed input
explicitly with `--redo --files COMPONENT_STEM` and rebuild the root.

The original CPU run contained six multiword expansions that could not be
encoded with distinct XML identifiers. To reproduce the correction on that
specific CoNLL-U snapshot, run `python -m convert.repair_mwt --out review/`.
This stages six components after splitting the malformed token at the printed
space and rerunning the ISDT and FBK processors for that sentence. Review
each replacement before applying it. The script refuses mismatched input
and leaves the source files untouched.

`--benchmark N` times N components spread over the corpus and writes nothing;
`--package parlamint` swaps the ISDT models for those trained on the
UD_Italian-ParlaMint treebank.

The progress line is weighted by **input bytes**, not by components done:
the driver dispatches the largest components first, so a component-count ETA
extrapolates the whole corpus from the most expensive sittings in it and reads
absurdly high for the first hours. It ends the line every `LOG_EVERY` (25)
components so a multi-day `nohup` log stays readable, and prints any
component-level error the moment it happens rather than only in the closing
summary — a fault that starts on day one must not stay invisible until day
three.

**Scale it by memory, not by cores.** A single worker runs at the same rate on
2 threads, 12 threads or MPS, so throughput comes only from `--workers`; but a
worker's resident set climbs with the text it has been through — past 8 GB on
the largest sitting — until macOS starts killing and silently respawning
workers, which looks like a mysterious slowdown rather than an error. Capping
Stanza's batch sizes only slows the climb. `--recycle N` (default **2**, the
value the 1,083 tok/s figure was measured at) retires each worker after N
components, which holds it at ~1.5 GB for a 3-second model reload — about 1%
of the run. Note that Stanza's batch sizes are in **different units per
processor** — tokens for `pos`/`depparse`, words for `lemma`, sentences for
`ner` — so `--batch` takes an explicit mapping (`--batch pos=2000 ner=16`);
one number for all four is a bug, not a knob.

### Running stage 1 on a GPU box
Stage 1 is the only part worth a GPU, and it needs just three files —
`convert/{__init__,common,annotate}.py` — plus `ParlaMint-IT-CD.TEI/`. Nothing
else in the package is imported, and no caches, JSON or SPARQL access are
involved. Return the CoNLL-U files to the same year directories under
`ParlaMint-IT-CD.TEI.ana/`. Keep a separate backup for previous results.
A changed CoNLL-U file invalidates its corresponding XML. Use the following
commands after replacing a whole set of CoNLL-U files.

```bash
python -m convert.conllu2tei --workers 3 --redo
bash internal-validation/revision/build_annotated.sh
```

Only `<seg>` inside `<u>` is annotated — `<note>`, `<head>` and `<desc>` keep
their plain text, as in the ParlaMint-IT sample. Each seg is one Stanza
document, so a seg boundary is a hard sentence boundary and sentence ids
number within the seg (`<segid>.<n>`). Keep the intermediate CoNLL-U for stage 2 and for local recovery.
The period archives contain only XML.

`conllu2tei.py` **transforms the base component** rather than re-deriving it
from the JSON, so everything outside `<seg>` stays exactly what the base
corpus says; every `xml:id` gains the `.ana` infix and the title stamp becomes
`[ParlaMint.ana]`. Encoding follows the sample: `@pos` is the **XPOS** (ISDT)
tag and `@msd` is `UPosTag=<UPOS>` plus FEATS; `@join="right"` for
`SpaceAfter=No`; a multiword token is an outer `<w>` holding the surface form
with one empty inner `<w norm="…">` per syntactic word; `<name>` comes from a
two-state IOB automaton over the NER column; each `<s>` ends in a
`<linkGrp type="UD-SYN">` whose root link points at the sentence itself.
Stanza emits BIOES, which `annotate.iob2()` folds to the IOB2 the sample uses.

`audit_ana.py` checks what the RNG cannot: that re-joining a `<seg>`'s tokens
(honouring `@join`) gives back the base corpus's text character for character,
that the `<u>`/`<seg>` ids correspond, and that every `<link>` target resolves.
```bash
python -m convert.audit_ana
```

## Validation
The corpus is CC BY-SA 4.0 (the ShareAlike of dati.camera.it), while the ParlaMint 5.0
schema fixes `<licence>` to CC BY 4.0. Validate against a copy of the schema that differs
only in that value, made by `sh convert/make-schema-ccbysa.sh` (writes `Schema-CCBYSA/`).
```bash
sh convert/make-schema-ccbysa.sh
python internal-validation/revision/validate_tei.py ParlaMint-IT-CD.TEI
python internal-validation/revision/validate_tei.py ParlaMint-IT-CD.TEI.ana --ana
python -m convert.audit_ana --workers 3
python -m unittest convert.test_conversion
```

The root is validated without XInclude resolution. Each component is
validated separately. The person register is checked in groups of 200 because
of a libxml2 limitation with large registers. The validator uses xmllint and,
for annotated components, the upstream Jing JAR when Java is available.
Use `--engine xmllint` to choose xmllint for every component.
