# Reproducing the corpus checks

Run the commands below from the TRIPS root. The [converter notes](../../convert/README.md)
describe the source files, corpus directories and caches. For an analysis of the deposited
XML, extract the three archives of each version to the same parent directory.
Each set has one root and shared metadata. Copy the standalone
`ParlaMint-IT-CD-files.tsv` to `ParlaMint-IT-CD.TEI/` for the local scripts.
Keep the deposited JSON working names described in the converter notes.

The revision used a separate Python 3.11 environment for conversion and validation.
The Python packages in `requirements.txt` here are the versions used for the revision.
The original TRIPS transcription environment has its own dependency file at the
repository root. The XML checks also need `xmllint` and the ParlaMint 5.0 schemas.

```sh
python -m pip install -r internal-validation/revision/requirements.txt
cp data/convocations_merged.csv data/republic_sittings.csv .
python -m unittest convert.test_conversion
sh convert/make-schema-ccbysa.sh
python internal-validation/revision/validate_tei.py ParlaMint-IT-CD.TEI
python internal-validation/revision/validate_tei.py ParlaMint-IT-CD.TEI.ana --ana
python -m convert.audit_ana --workers 3
```

The schema copy changes the permitted licence value to CC BY-SA 4.0.
The separate text audit checks turn order and speaker references, segment IDs,
token reconstruction after whitespace normalisation, and local dependency targets.

## Data descriptor

These scripts read the JSON, XML, indices and authority records. They write
summary tables to this directory. The article labels the output of `table2.py`
as Table 3. The distinct speakers and party percentages in the final three
rows come from `legislature_profile_totals.json` because speakers recur across terms.

```sh
python speeches_stats.py
python internal-validation/revision/coverage_check.py
python internal-validation/revision/person_coverage.py
python internal-validation/revision/ambiguity_correlations.py
python internal-validation/revision/language_blocks.py
python internal-validation/revision/legislature_profile.py
python internal-validation/revision/table2.py
```

- The coverage denominator uses the portal snapshot in `convocations_merged.csv`
  and the reviewed unmatched records in `internal-validation/unprocessed_sittings.csv`.
  Preserve repeated URIs, including the 554 records indexed as `sr30001`.
- Ambiguity correlations are computed on the 32 legislatures of 1848–1948 from
  exact speech block counts. A second calculation using rounded table
  percentages is printed for comparison.
- The legislature profile needs the Chamber register in
  `camera_register.cache.json` and its supplement. A new endpoint query can
  return later records and revisions. Use the same snapshot for comparisons.

## Transcription and attribution

The [IPSA benchmark](https://github.com/dhfbk/ipsa) at commit `7b509505`
supplies the reference text, Tesseract output, XML and scans. Set `IPSA_DATA`
to its `evaluation/data` directory. The evaluation uses the pages from Chamber
sittings and reconstructs text in a three-page window.

```sh
python internal-validation/revision/benchmark_corpus_eval.py "$IPSA_DATA"
python internal-validation/revision/fig_examples.py "$IPSA_DATA" fig1_examples.pdf
```

To repeat the page comparison, first supply the original dots.ocr text files
in `ocr/` and `ocr-r30/` as described in `ocr_divergence.py`. They are pipeline
intermediates outside the deposit. The second command selects pages with at
least 50 OCR words and reports the share diverging by more than 25% in
either direction.

```sh
python internal-validation/revision/ocr_divergence.py
python internal-validation/revision/ocr_divergence_summary.py
```
