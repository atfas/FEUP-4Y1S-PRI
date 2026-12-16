# Topic 0005: realistic / semirealistic

This experiment compares `realistic style` with
`(realistic OR semirealistic) style` using the advanced Solr system.
Semirealistic is a narrower related term, not an exact synonym: cards must still
be judged against the original information need about realistic artwork.

The original request is `evaluation/queries/0005.json`; `0005.json`
contains the rewrite. The remaining request parameters are unchanged.

## Run and review

With the advanced configuration active on the indexed `cards` core, run the
following from the repository root. The commands overwrite the named outputs:

```bash
mkdir -p query_expansion/synonym-based/q0005/output
set -o pipefail
uv run python evaluation/scripts/query_solr.py \
  --queries evaluation/queries --uri http://localhost:8983/solr --collection cards \
  | uv run python evaluation/scripts/solr2trec.py --run-id baseline \
  | awk '$1 == 5' > query_expansion/synonym-based/q0005/output/baseline.trec
uv run python evaluation/scripts/query_solr.py \
  --queries query_expansion/synonym-based/q0005 \
  --uri http://localhost:8983/solr --collection cards \
  | uv run python evaluation/scripts/solr2trec.py --run-id semirealistic \
  > query_expansion/synonym-based/q0005/output/semirealistic.trec
```

The baseline runner reads every original query; the output retains only topic
0005. Pool both runs in `output/review-qrels/0005.txt` using
`evaluation/scripts/update_qrels.py` with `--qrels-dir` pointing to that
directory. This file is an isolated copy; it does not change shared judgments.
Judge cards against the same criteria, then compare both runs against one
qrels snapshot using the existing evaluation scripts. See
[evaluation/README.md](../../../evaluation/README.md).

The reviewed comparison is saved in `output/qrels-reviewed.trec` and
`output/*-metrics-reviewed.txt`. Both top-50 runs were fully judged for this
comparison; the isolated review copy has not been merged into shared qrels.

Solr's parsed queries show that the rewrite also changes the phrase boost.
Any ranking difference therefore evaluates the whole rewrite, not just the
near-synonym. The stored debug responses document this limitation.
