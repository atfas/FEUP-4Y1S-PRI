# Full information-need descriptions

This experiment compares the original query for each of the five information
needs with the original query followed by its full information-need description.
It does not include a separate short expansion or an LLM rewrite.

The original requests are in [`evaluation/queries/`](../../evaluation/queries/);
the description requests are in [`queries/`](queries/). The descriptions use
the information needs and relevance criteria from section 6 of the
[Milestone 2 report](../../docs/report-35-M2.pdf), including its examples and
exclusions. Embedded `Query:` statements, an explanation of an earlier query
change, and IN5's discussion of report methodology are not part of the need
itself and are omitted. The original query is added separately at the start.

For IN3 the original `OR` alternatives are parenthesized before appending the
description. In the descriptions, Solr-special punctuation is escaped so it is
searched as text rather than interpreted as query syntax. Each request retains
the original fields, limit of 50 and sort order.

This is a lexical Solr query, not an instruction to an LLM. Words in exclusions
such as "not relevant" are also searched; they do not enforce the exclusion.
IN1's description includes both relevant and non-relevant example card names,
which can influence retrieval and may leak prior relevance information.
IN5 still requires judging actual images.

## Run and pool

Index and start Solr as described in [`solr/README.md`](../../solr/README.md),
then activate the advanced configuration with `./solr/conf/solrSetAdvanced.sh`.
The startup script recreates its core, and changing the handler affects other
users of that core. Use a separate core or instance when appropriate, and
keep the same configuration for both runs.

From the repository root, with the advanced `cards` core on port 8983:

```bash
set -euo pipefail
mkdir -p query_expansion/IN-expansion/output/review-qrels
cp -n query_expansion/synonym-based/comparison/qrels/*.txt \
  query_expansion/IN-expansion/output/review-qrels/
cp -n evaluation/qrels/*.txt query_expansion/IN-expansion/output/review-qrels/

for variant in original full-description; do
  if [ "$variant" = original ]; then
    queries=evaluation/queries
  else
    queries=query_expansion/IN-expansion/queries
  fi
  uv run python evaluation/scripts/query_solr.py \
    --queries "$queries" --uri http://localhost:8983/solr --collection cards \
    > "query_expansion/IN-expansion/output/$variant.json"
  uv run python evaluation/scripts/solr2trec.py --run-id "$variant" \
    < "query_expansion/IN-expansion/output/$variant.json" \
    > "query_expansion/IN-expansion/output/$variant.trec"
done

for topic in 0001 0002 0003 0004 0005; do
  for variant in original full-description; do
    run="query_expansion/IN-expansion/output/$variant.trec"
    if awk -v topic="$topic" '$1+0 == topic+0 {found=1; exit} END {exit !found}' "$run"; then
      uv run python evaluation/scripts/update_qrels.py \
        --results "$run" --query "$topic" \
        --qrels-dir query_expansion/IN-expansion/output/review-qrels
    else
      printf 'Query %s, %s: no results to pool.\n' "$topic" "$variant"
    fi
  done
  uv run python evaluation/scripts/export_card.py \
    --query "$topic" --qrels-dir query_expansion/IN-expansion/output/review-qrels \
    --out-dir "query_expansion/IN-expansion/output/cards/$topic"
done
```

The commands overwrite the named runs and exported card files. The first copy
seeds topics 0002, 0004 and 0005 with the earlier synonym experiment's reviewed
judgments; the second supplies the other shared qrels. `cp -n` preserves
existing review copies on reruns; it does not synchronize newer shared grades.
Before evaluation, add missing graded shared judgments and replace conflicting
grades in the review copies with the values from `evaluation/qrels/`. This
experiment does not copy or modify the LLM-rewrite judgments. Review newly
retrieved cards from **both** runs against the original information need and
add `0` or `1` in the isolated review copy.
The exporter can include older unjudged placeholders outside these two runs.
See the [evaluation instructions](../../evaluation/README.md).

## Compare

After judging the retrieved pool, evaluate both runs against one snapshot:

```bash
uv run python evaluation/scripts/qrels2trec.py \
  --qrels query_expansion/IN-expansion/output/review-qrels \
  > query_expansion/IN-expansion/output/qrels-reviewed.trec

for variant in original full-description; do
  evaluation/trec_eval/trec_eval -q -c -m P.10 -m ndcg_cut.10 -m map \
    query_expansion/IN-expansion/output/qrels-reviewed.trec \
    "query_expansion/IN-expansion/output/$variant.trec" \
    > "query_expansion/IN-expansion/output/$variant-metrics-reviewed.txt"
done
```

The `-c` option includes judged topics with no results in the evaluation.
Report per-topic results and the five-topic mean, with examples and
limitations. Before the pool is reviewed, `trec_eval` treats unjudged retrieved
cards as non-relevant, so metrics are preliminary and can be biased. MAP is
based on top-50 runs and known judged relevant cards, not the complete relevant
population.

## Saved preliminary run

The saved runs were executed on 2026-12-16 with Solr 10.0.0, the advanced
handler and 13,972 indexed documents. SHA-256 hashes:

- `data/_solr/databank.json`: `43686dde5982310cc6f27115e461c655e3e2e5779efee849d1c339896fc0ab0b`
- `data/_solr/databank_schema.json`: `915c6f694a5c30193f8c0441c314a08576a30ba45a6c32683e0b1b48fc947f26`
- `solr/conf/advanced-system.json`: `9fb844f583f89a00d040ea0a5449e129d7526e85e5ae6798d72fc6cf3593640a`

| Need | Original results saved | Full-description results saved | Ungraded in combined pool |
|---|---:|---:|---:|
| 0001 | 50 | 0 | 15 |
| 0002 | 50 | 50 | 38 |
| 0003 | 50 | 1 | 5 |
| 0004 | 50 | 50 | 37 |
| 0005 | 50 | 1 | 1 |
| Total | 250 | 102 | 96 |

These are topic-card judgments; three additional ungraded placeholders are
outside the saved runs. No new cards had been judged when the snapshot and
metrics named `*-preliminary.*` were created; those files must not be reported
as reviewed.

[`output/parsed-queries.json`](output/parsed-queries.json) captures Solr's
query-debug output. Under the unchanged `mm=2<75%` advanced configuration,
the parsed full descriptions require 51, 25, 46, 25 and 30 matching clauses
respectively, which can make long queries highly restrictive. Adding the
descriptions also changes phrase boosts and, for IN3, the Boolean grouping.
The saved zero and low result counts are actual retrieval outcomes, not missing
data; avoid attributing their causes to an individual term without further
analysis.

## Assessment status

On 2026-12-16, an AI assistant assessed the 95 previously ungraded IN1–IN4
topic-card pairs using the indexed effects or linked species descriptions.
The new entries are marked in the isolated review qrels; earlier judgments were
left unchanged. These are AI assessments, **not independent human judgments**,
and should be checked by the project team. The user judged IN5's Sandile
(Dark Explorers 64) not relevant; its line is marked `user-assessed`.

All cards in both saved runs now have a judgment. One older ungraded
placeholder remains outside those runs. Shared graded judgments from
[`evaluation/qrels/`](../../evaluation/qrels/) have been added or used to
replace differing grades in the review copy. The preliminary qrels snapshot
and metrics do not include these updates and have been superseded by the
results below.

## Results with current assessments

The `*-metrics-reviewed.txt` files use the same
[`qrels-reviewed.trec`](output/qrels-reviewed.trec) snapshot for both runs.
Here, "reviewed" means the retrieved pool has labels; it does **not** mean all
labels received independent human review. AP is average precision for one
topic; the last row is the mean over the five topics.

| Need | P@10 original | P@10 description | nDCG@10 original | nDCG@10 description | AP original | AP description |
|---|---:|---:|---:|---:|---:|---:|
| 0001 | 1.0000 | 0.0000 | 1.0000 | 0.0000 | 0.2703 | 0.0000 |
| 0002 | 1.0000 | 1.0000 | 1.0000 | 1.0000 | 0.1263 | 0.1088 |
| 0003 | 1.0000 | 0.0000 | 1.0000 | 0.0000 | 0.2146 | 0.0000 |
| 0004 | 1.0000 | 0.9000 | 1.0000 | 0.9266 | 0.1515 | 0.0940 |
| 0005 | 0.5000 | 0.0000 | 0.4584 | 0.0000 | 0.0368 | 0.0000 |
| Mean | 0.9000 | 0.3800 | 0.8917 | 0.3853 | 0.1599 | 0.0406 |

- **IN1:** The original returns 50 relevant cards; the full-description query
  returns none.
- **IN2:** Both top tens are relevant. In the top 50 the original has 50
  relevant cards and the full description has 45, yielding lower AP.
- **IN3:** The full description returns one card, Rare Candy (EX Sandstorm
  88), a Trainer card rather than a card depicting a sea-dwelling Pokémon.
- **IN4:** The full description ranks Delcatty ex (EX Crystal Guardians 91)
  seventh. Its attack searches the discard pile rather than the deck and was
  judged non-relevant. The original has 50 relevant cards in its top 50,
  versus 37 for the full description.
- **IN5:** The full description returns one card, Sandile (Dark Explorers
  64), which the user judged non-relevant based on its artwork.

Under this configuration and the current assessments, the full descriptions
do not improve the mean scores. The high minimum-match counts in the saved
debug output are a plausible contributor to the low result counts, but no
parameter ablation was run to isolate the cause. The system also searches the
words in negative criteria rather than enforcing them, and IN1's named
relevance examples can influence ranking. Results are limited to five queries,
top-50 runs and incomplete population-wide judgments. The 95 new IN1–IN4
assessments were made by an AI assistant and require independent review.
The separate LLM-rewrite experiment uses a different qrels snapshot; its AP
values and means are not directly comparable without a common judgment pool.
For the three-way comparison using common judgments, see
[`comparison/`](../comparison/README.md).
