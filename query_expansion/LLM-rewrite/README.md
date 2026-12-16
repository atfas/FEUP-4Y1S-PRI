# LLM-generated query rewrites

This experiment compares the five original queries with one fixed rewrite per
information need. The rewrites were generated in this Copilot session from the
original queries and the information need descriptions in
[`report-35-M2.pdf`](../../docs/report-35-M2.pdf), with the goal of adding
retrieval terms while preserving each need. They are saved as Solr requests in
`queries/`; no LLM API, runtime generation, or API key is required. The exact
model version and sampling settings were not recorded, so the generation
process itself cannot be exactly reproduced; the saved requests can be.

| Need | Original query | LLM rewrite | Intent |
|---|---|---|---|
| 0001 | `discard pile` | `discard pile attach retrieve recover shuffle cards` | Specify ways to use cards from the discard pile. |
| 0002 | `move discard energy` | `energy attach move transfer discard recover ability attack` | Include Energy manipulation actions and sources. |
| 0003 | `ocean OR sea OR marine OR aquatic` | `(ocean OR sea OR marine OR aquatic) Pokémon species live habitat` | Emphasize the species' habitat while retaining the original alternatives. |
| 0004 | `ability draw cards search deck` | `ability draw cards search deck attack hand` | Include attacks and the destination of drawn cards. |
| 0005 | `realistic style` | `realistic style artwork illustration natural setting` | Describe the requested artwork and setting. |

These are LLM-produced keyword rewrites, not the full-description formulation
from the three-way information-need experiment. They do not automatically
enforce exclusions such as incidental discard-pile mentions; IN5 still needs
image-based relevance judgments. IN3's baseline already includes alternatives,
and parentheses and Boolean syntax may alter parsing. The advanced system's
minimum-match and phrase-boost rules can also change when terms are added.
Compare complete queries, not individual terms, and inspect Solr debug output
when explaining surprising results.

## Run and pool

Start and index Solr as described in [`solr/README.md`](../../solr/README.md).
The startup script recreates its core. Activate the advanced configuration
using `./solr/conf/solrSetAdvanced.sh` and do not change it between runs.
It changes the shared core's configuration; use a separate core or instance
if other users or evaluations are using it. Both runs use the same fields,
result limit, sort order and advanced handler.

From the repository root, with the advanced `cards` core on port 8983:

```bash
set -o pipefail
mkdir -p query_expansion/LLM-rewrite/output/review-qrels
cp -n query_expansion/synonym-based/comparison/qrels/*.txt \
  query_expansion/LLM-rewrite/output/review-qrels/
cp -n evaluation/qrels/*.txt query_expansion/LLM-rewrite/output/review-qrels/

for variant in original rewritten; do
  if [ "$variant" = original ]; then
    queries=evaluation/queries
  else
    queries=query_expansion/LLM-rewrite/queries
  fi
  uv run python evaluation/scripts/query_solr.py \
    --queries "$queries" --uri http://localhost:8983/solr --collection cards \
    > "query_expansion/LLM-rewrite/output/$variant.json"
  uv run python evaluation/scripts/solr2trec.py --run-id "$variant" \
    < "query_expansion/LLM-rewrite/output/$variant.json" \
    > "query_expansion/LLM-rewrite/output/$variant.trec"
done

for topic in 0001 0002 0003 0004 0005; do
  for variant in original rewritten; do
    uv run python evaluation/scripts/update_qrels.py \
      --results "query_expansion/LLM-rewrite/output/$variant.trec" \
      --query "$topic" --qrels-dir query_expansion/LLM-rewrite/output/review-qrels
  done
  uv run python evaluation/scripts/export_card.py \
    --query "$topic" --qrels-dir query_expansion/LLM-rewrite/output/review-qrels \
    --out-dir "query_expansion/LLM-rewrite/output/cards/$topic"
done
```

The first copy reuses the previously reviewed judgments for topics 0002, 0004
and 0005; the second supplies the remaining shared qrels. The commands
overwrite the named runs and exported card files. `cp -n` preserves existing
review copies on reruns; it does not synchronize newer shared grades. Before
evaluation, add missing graded shared judgments and replace conflicting
grades in the review copies with the values from `evaluation/qrels/`.
Changes to the review copies never update shared qrels.
Review the ungraded results from **both** runs against the original need and
add `0` or `1` to the corresponding lines. The export can include older
unjudged placeholders outside these runs. See the
[evaluation instructions](../../evaluation/README.md) for the judgment format.

## Compare

Once all retrieved cards in both runs are judged, use one snapshot for both:

```bash
uv run python evaluation/scripts/qrels2trec.py \
  --qrels query_expansion/LLM-rewrite/output/review-qrels \
  > query_expansion/LLM-rewrite/output/qrels-reviewed.trec

for variant in original rewritten; do
  evaluation/trec_eval/trec_eval -q -c -m P.10 -m ndcg_cut.10 -m map \
    query_expansion/LLM-rewrite/output/qrels-reviewed.trec \
    "query_expansion/LLM-rewrite/output/$variant.trec" \
    > "query_expansion/LLM-rewrite/output/$variant-metrics-reviewed.txt"
done
```

Report per-topic results and the five-topic mean, along with examples and
limitations. `trec_eval` treats unjudged retrieved cards as non-relevant, so
metrics before reviewing the pool are preliminary and may be biased. MAP is
based on top-50 runs and the known judged relevant cards, not the complete
relevant population. This is one rewrite per need, not evidence about all
LLM rewrites or about the separate full-description formulation.

## Saved preliminary run

The saved runs were executed on 2026-12-16 using Solr 10.0.0, the advanced
handler and 13,972 indexed documents. The local input hashes were:

- `data/_solr/databank.json`: `43686dde5982310cc6f27115e461c655e3e2e5779efee849d1c339896fc0ab0b`
- `data/_solr/databank_schema.json`: `915c6f694a5c30193f8c0441c314a08576a30ba45a6c32683e0b1b48fc947f26`
- `solr/conf/advanced-system.json`: `9fb844f583f89a00d040ea0a5449e129d7526e85e5ae6798d72fc6cf3593640a`

Each run returned 50 results per topic. The preliminary qrels snapshot and
metrics in `output/*-preliminary.*` were calculated before the subsequent
AI-assisted assessments. At the time of that snapshot, the combined top-50
pool still needed the following judgments:

| Need | Ungraded in either run's top 50 | Ungraded in rewritten top 10 |
|---|---:|---:|
| 0001 | 45 | 6 |
| 0002 | 11 | 0 |
| 0003 | 14 | 0 |
| 0004 | 9 | 0 |
| 0005 | 41 | 9 |
| Total | 120 | 15 |

These are topic-document judgments; the same card may need separate judgments
for different needs. Three additional ungraded placeholders are outside the
two runs. The preliminary IN1 and IN5 top-10 scores were particularly affected
by unjudged results and have been superseded by the assessed results below.

## Assessment status

On 2026-12-16, an AI assistant assessed the 79 previously ungraded IN1–IN4
topic-card pairs using the indexed card effects or species descriptions.
It also assessed 37 of the 41 ungraded IN5 cards by inspecting artwork. The
new entries are marked by comments in the isolated review qrels; earlier
judgments were left unchanged. These are AI assessments, **not independent
human judgments**. They should be checked by the project team, particularly
the subjective artwork judgments. Using an LLM to both rewrite queries and
assess relevance may introduce bias.

The user initially assessed the four remaining borderline IN5 cards: Seel
(EX Dragon Frontiers 62) as relevant; Durant ex (Surging Sparks 4), Whiscash
(EX Holon Phantoms 55), and Kabuto (EX Holon Phantoms 67) as not relevant.
During reconciliation, the shared [`evaluation/qrels/`](../../evaluation/qrels/)
grade for Seel, not relevant, superseded the initial assessment. The other
three retain their `user-assessed` labels.

All cards in both saved top-50 runs now have a judgment. One older ungraded
placeholder remains outside those runs. Shared graded judgments have been
added or used to replace differing grades in the review copy. The earlier
preliminary metrics do not include these updates and must not be presented
as current results.

## Results with current assessments

The `*-metrics-reviewed.txt` files use the same
[`qrels-reviewed.trec`](output/qrels-reviewed.trec) snapshot for both runs.
Here, "reviewed" means the retrieved pool has labels; it does **not** mean all
labels received independent human review. AP is average precision for one
topic; the last row is the mean over the five topics.

| Need | P@10 original | P@10 rewrite | nDCG@10 original | nDCG@10 rewrite | AP original | AP rewrite |
|---|---:|---:|---:|---:|---:|---:|
| 0001 | 1.0000 | 1.0000 | 1.0000 | 1.0000 | 0.2439 | 0.1911 |
| 0002 | 1.0000 | 0.9000 | 1.0000 | 0.8900 | 0.1337 | 0.1018 |
| 0003 | 1.0000 | 1.0000 | 1.0000 | 1.0000 | 0.2146 | 0.1546 |
| 0004 | 1.0000 | 1.0000 | 1.0000 | 1.0000 | 0.1582 | 0.1582 |
| 0005 | 0.5000 | 0.0000 | 0.4584 | 0.0000 | 0.0364 | 0.0034 |
| Mean | 0.9000 | 0.7800 | 0.8917 | 0.7780 | 0.1574 | 0.1218 |

- **IN1:** Both top tens are relevant, but the original has 50 relevant
  cards in its top 50 versus 41 for the rewrite. The rewrite finds relevant
  examples such as Hisuian Basculegion (Lost Origin 45), whose attack shuffles
  Energy from the discard pile into the deck.
- **IN2:** The rewrite ranks Yamask (Plasma Freeze 54) third; it moves damage
  counters rather than Energy and was judged non-relevant. The original has
  50 relevant cards in its top 50; the rewrite has 43.
- **IN3:** Both top tens are relevant, but the original has 50 relevant cards
  in its top 50 versus 41 for the rewrite.
- **IN4:** All 50 cards in each run are relevant under the current judgments,
  so their AP values are equal despite different rankings.
- **IN5:** The original has 16 relevant cards in its top 50, while the
  rewrite has 5; none of the rewrite's top 10 were judged relevant. Artwork
  relevance is subjective and these labels need independent review.

For these five queries and current assessments, the rewrites do not improve
the mean scores. This is not a general conclusion about LLM rewriting: there
is one saved rewrite per need, the generation settings were not recorded, and
the same AI assistant generated the rewrites and many of the assessments.
The short top-50 runs and incomplete population-wide judgments also limit AP.
Solr's matching and phrase boosts can change when a query changes, so effects
cannot be attributed to individual added terms without further experiments.
The separate IN-expansion experiment uses a different qrels snapshot; its AP
values and means are not directly comparable without a common judgment pool.
For the three-way comparison using common judgments, see
[`comparison/`](../comparison/README.md).
