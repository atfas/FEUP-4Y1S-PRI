# Topic 0004: historical terminology

This separate query-rewriting experiment compares the original topic 0004
query, `ability draw cards search deck`, with
`(ability OR "Poké-Power") draw cards search deck`. Poké-Power and Ability
are historically related terms, not exact equivalents. Mentioning a
Poké-Power does not necessarily mean a card draws or searches the deck.

The original Solr request is `evaluation/queries/0004.json`; the experimental
request is `0004.json`. Their result limit and other parameters match.
This experiment does not change topic 0002's queries, outputs or judgments.

Run from the repository root with the indexed `cards` core running and the
advanced configuration active. The original-query runner reads all topics;
only topic 0004 is evaluated against the single-topic qrels snapshot below.
The commands overwrite the named files in this experiment's output directory.

```bash
mkdir -p query_expansion/synonym-based/q0004/output
set -o pipefail
uv run python evaluation/scripts/query_solr.py \
  --queries evaluation/queries --uri http://localhost:8983/solr --collection cards \
  | uv run python evaluation/scripts/solr2trec.py --run-id baseline \
  > query_expansion/synonym-based/q0004/output/baseline.trec
uv run python evaluation/scripts/query_solr.py \
  --queries query_expansion/synonym-based/q0004 \
  --uri http://localhost:8983/solr --collection cards \
  | uv run python evaluation/scripts/solr2trec.py --run-id poke-power \
  > query_expansion/synonym-based/q0004/output/poke-power.trec
uv run python evaluation/scripts/qrels2trec.py --qrels evaluation/qrels \
  | awk '$1 == 4' > query_expansion/synonym-based/q0004/output/qrels.trec
evaluation/trec_eval/trec_eval -q -c -m P.10 -m ndcg_cut.10 -m map \
  query_expansion/synonym-based/q0004/output/qrels.trec \
  query_expansion/synonym-based/q0004/output/baseline.trec \
  > query_expansion/synonym-based/q0004/output/baseline-metrics-preliminary.txt
evaluation/trec_eval/trec_eval -q -c -m P.10 -m ndcg_cut.10 -m map \
  query_expansion/synonym-based/q0004/output/qrels.trec \
  query_expansion/synonym-based/q0004/output/poke-power.trec \
  > query_expansion/synonym-based/q0004/output/poke-power-metrics-preliminary.txt
```

Inspect Solr's parsed queries and score explanations: introducing a Boolean
operator and a phrase can change matching and phrase boosts in addition to
adding the alternative term. The resulting comparison evaluates the complete
rewrite, not the isolated effect of one term.

Metrics computed from existing qrels are preliminary. Before comparing results,
pool and judge unjudged cards from both runs against the original information
need, then evaluate both against the same updated qrels snapshot. The existing
`output/review-qrels/0004.txt` is an isolated review copy. Editing it does not
update the shared qrels. Card details remain in `data/_solr/databank.json`;
the evaluation export script can export cards currently marked unjudged. See
[evaluation/README.md](../../../evaluation/README.md) for the judgment workflow.
