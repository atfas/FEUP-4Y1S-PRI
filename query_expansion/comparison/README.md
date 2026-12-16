# Query expansion comparison

This comparison addresses the three formulations in section 3.1. As chosen
for this experiment, the previously generated LLM rewrites are the expanded
queries; no separate manually expanded queries are added. It also includes
the existing synonym-based rewrites as a separate approach.

| Formulation | Saved requests | Saved run |
|---|---|---|
| Original | [`evaluation/queries/`](../../evaluation/queries/) | [`original.trec`](../LLM-rewrite/output/original.trec) |
| Synonym-based rewrite | [`synonym-based/`](../synonym-based/) | [`expanded.trec`](../synonym-based/comparison/expanded.trec) |
| Expanded (LLM rewrite) | [`LLM-rewrite/queries/`](../LLM-rewrite/queries/) | [`rewritten.trec`](../LLM-rewrite/output/rewritten.trec) |
| Full description | [`IN-expansion/queries/`](../IN-expansion/queries/) | [`full-description.trec`](../IN-expansion/output/full-description.trec) |

The runs used the advanced Solr configuration and the same index, with a
limit of 50 results and the same fields and sort order. The original runs
saved by the LLM and full-description experiments are identical. The synonym
experiment's advanced baseline also matches the original run on its available
topics, including document IDs, ranks and scores.

The synonym run covers **only IN2, IN4 and IN5**. Its formulations are
`(move OR transfer) discard energy`,
`(ability OR "Poké-Power") draw cards search deck` and
`(realistic OR semirealistic) style`, respectively. No synonym runs exist for
IN1 or IN3, so their results and a five-topic synonym mean are unavailable,
not zero. The rewrites can change Boolean parsing and phrase boosts; their
effects cannot be attributed solely to the added synonyms. In IN3 the original
`OR` alternatives are parenthesized in the LLM and full-description
formulations, which can also change query parsing.

## Common judgments and evaluation

[`qrels.trec`](qrels.trec) contains the unified graded judgments for IN1–IN5,
keyed by topic and card. It combines the existing
[`evaluation/qrels/`](../../evaluation/qrels/) judgments with the LLM rewrite,
full-description and reviewed synonym judgments. The 266 previously missing
query-expansion judgments have been added to `evaluation/qrels`; when an older
synonym judgment disagreed with an existing evaluation judgment, the
evaluation grade was retained. The builder also checks for conflicts between
the other query-expansion review sources and stops if it finds any. The
comparison snapshot is rebuilt from these sources, and every retrieved card
in the evaluated runs has a judgment. The unified qrels contain 2,918
topic-card judgments across IN1–IN5; the IN2/IN4/IN5 subset contains 1,876.
There are 502 distinct topic-card pairs in the combined five-topic runs of the
first three formulations, and 567 after including the synonym runs. Ungraded
placeholders outside the runs are excluded.

For the four-method comparison, [`qrels-synonym-topics.trec`](qrels-synonym-topics.trec)
restricts the same judgments to IN2, IN4 and IN5. All four methods are
evaluated on those topics and their means use exactly those three needs.

The judgments include previous judgments and AI-assisted assessments, with
user decisions on artwork cases. The shared grade for Seel superseded an
earlier user assessment in the LLM review copy. As requested, the existing
judgments are treated as reviewed for this comparison. The same AI assistant
generated the rewrites and many assessments, which remains a limitation of
the study. The qrels builder updates `evaluation/qrels` only when explicitly
passed `--merge-into-evaluation`; the saved retrieval runs are not modified.

To merge any missing query-expansion judgments into `evaluation/qrels` and
rebuild the common qrels snapshots from the repository root:

```bash
set -euo pipefail
uv run --no-sync python query_expansion/comparison/build_qrels.py \
  --merge-into-evaluation
uv run --no-sync python query_expansion/comparison/build_qrels.py

for variant in original expanded full-description; do
  case "$variant" in
    original) run=query_expansion/LLM-rewrite/output/original.trec ;;
    expanded) run=query_expansion/LLM-rewrite/output/rewritten.trec ;;
    full-description) run=query_expansion/IN-expansion/output/full-description.trec ;;
  esac
  awk '
    NR==FNR { judged[$1 SUBSEP $3]=1; next }
    !(($1 SUBSEP $3) in judged) {
      printf "Unjudged result: topic %s, document %s\n", $1, $3 > "/dev/stderr"
      missing=1
    }
    END { if (missing) exit 1 }
  ' query_expansion/comparison/qrels.trec "$run"
  evaluation/trec_eval/trec_eval -q -c -m P.10 -m ndcg_cut.10 -m map \
    query_expansion/comparison/qrels.trec "$run" \
    > "query_expansion/comparison/$variant-metrics.txt"
done

for variant in original synonym expanded full-description; do
  case "$variant" in
    original) run=query_expansion/LLM-rewrite/output/original.trec ;;
    synonym) run=query_expansion/synonym-based/comparison/expanded.trec ;;
    expanded) run=query_expansion/LLM-rewrite/output/rewritten.trec ;;
    full-description) run=query_expansion/IN-expansion/output/full-description.trec ;;
  esac
  awk '
    NR==FNR { judged[$1 SUBSEP $3]=1; next }
    ($1 == 2 || $1 == 4 || $1 == 5) && !(($1 SUBSEP $3) in judged) {
      printf "Unjudged result: topic %s, document %s\n", $1, $3 > "/dev/stderr"
      missing=1
    }
    END { if (missing) exit 1 }
  ' query_expansion/comparison/qrels-synonym-topics.trec "$run"
  evaluation/trec_eval/trec_eval -q -c -m P.10 -m ndcg_cut.10 -m map \
    query_expansion/comparison/qrels-synonym-topics.trec "$run" \
    > "query_expansion/comparison/$variant-three-topic-metrics.txt"
done

uv run --no-sync python query_expansion/comparison/plot_precision_recall.py
```

These commands append only missing judgments to the evaluation qrels and
overwrite the common snapshots, metric files and plots. `-c` includes
topics with judged qrels but no results. P@10 divides by ten even if fewer
than ten cards are returned. AP is average precision for one topic, and its
denominator is the number of known judged relevant cards for that topic.
The mean AP is MAP. Since each run retrieves at most 50 cards and the full
relevant population is unknown, these are not corpus-wide recall measurements.

## Precision-recall curves

Generate the precision-recall, overlap and P@10 plots from the common qrels
and saved top-50 runs:

```bash
uv run python query_expansion/comparison/plot_precision_recall.py
```

The script writes each plot for both cohorts: all five needs (Original, LLM
rewrite and Full description), and IN2, IN4 and IN5 (also including Synonym
rewrite).

### Macro-averaged precision-recall

![Mean interpolated precision-recall for all five needs](precision-recall-five-topic.png)

![Mean interpolated precision-recall for IN2, IN4 and IN5](precision-recall-synonym-topics.png)

### Per-need precision-recall

These small multiples show how the curves vary by information need rather
than hiding that variation in the macro-average:

![Per-need precision-recall for all five needs](precision-recall-by-need-five-topic.png)

![Per-need precision-recall for IN2, IN4 and IN5](precision-recall-by-need-synonym-topics.png)

### Relevant-result overlap

Each bar represents the number of relevant topic-card pairs retrieved by
exactly the method combination shown by the dots below it. A pair is
topic-specific, so the same card judged relevant for two needs counts twice.

![Relevant-result overlap across the five needs](relevant-overlap-five-topic.png)

![Relevant-result overlap across IN2, IN4 and IN5](relevant-overlap-synonym-topics.png)

### Precision at 10 by need

P@10 uses the same convention as the metric tables: relevant results in the
first ten divided by ten, including when a run returns fewer than ten cards.

![P@10 by need across the five needs](p10-by-need-five-topic.png)

![P@10 by need across IN2, IN4 and IN5](p10-by-need-synonym-topics.png)

All precision-recall curves sample interpolated precision at 101 evenly
spaced recall levels from zero to the highest recall reached by any run in
that cohort. The macro curves average across topics; per-need curves show one
topic each. Recall is measured against judged-relevant cards in the shared
qrels, not the complete relevant population. Runs are truncated at rank 50,
so curves show only the recall reached by those pooled runs and should not be
interpreted as corpus-wide recall. The overlap plots likewise describe only
the saved top-50 runs.

## Five-topic results

These tables compare the three methods available for all five needs using the
**same common judgments**. Synonym-based results for IN1, IN3 and the
five-topic mean are unavailable. The individual experiment READMEs use their
own snapshots, so their AP values differ and should not be mixed with this
table.

### P@10

| Need | Original | Expanded | Full description |
|---|---:|---:|---:|
| IN1 | 1.0000 | 1.0000 | 0.0000 |
| IN2 | 1.0000 | 0.9000 | 1.0000 |
| IN3 | 1.0000 | 1.0000 | 0.0000 |
| IN4 | 1.0000 | 1.0000 | 0.9000 |
| IN5 | 0.5000 | 0.0000 | 0.0000 |
| Mean | 0.9000 | 0.7800 | 0.3800 |

### nDCG@10

| Need | Original | Expanded | Full description |
|---|---:|---:|---:|
| IN1 | 1.0000 | 1.0000 | 0.0000 |
| IN2 | 1.0000 | 0.8900 | 1.0000 |
| IN3 | 1.0000 | 1.0000 | 0.0000 |
| IN4 | 1.0000 | 1.0000 | 0.9266 |
| IN5 | 0.4584 | 0.0000 | 0.0000 |
| Mean | 0.8917 | 0.7780 | 0.3853 |

### Average precision

| Need | Original | Expanded | Full description |
|---|---:|---:|---:|
| IN1 | 0.2273 | 0.1781 | 0.0000 |
| IN2 | 0.1214 | 0.0924 | 0.1046 |
| IN3 | 0.2066 | 0.1489 | 0.0000 |
| IN4 | 0.1445 | 0.1445 | 0.0897 |
| IN5 | 0.0328 | 0.0031 | 0.0000 |
| MAP | 0.1465 | 0.1134 | 0.0389 |

## Four-method results on IN2, IN4 and IN5

These means cover **three topics only** and must not be compared directly
with the five-topic means above. Per-topic judgments are the same in both
tables. The complete metric outputs are saved alongside this report.

### P@10

| Need | Original | Synonym | LLM-expanded | Full description |
|---|---:|---:|---:|---:|
| IN2 | 1.0000 | 0.8000 | 0.9000 | 1.0000 |
| IN4 | 1.0000 | 1.0000 | 1.0000 | 0.9000 |
| IN5 | 0.5000 | 0.9000 | 0.0000 | 0.0000 |
| Three-topic mean | 0.8333 | 0.9000 | 0.6333 | 0.6333 |

### nDCG@10

| Need | Original | Synonym | LLM-expanded | Full description |
|---|---:|---:|---:|---:|
| IN2 | 1.0000 | 0.7760 | 0.8900 | 1.0000 |
| IN4 | 1.0000 | 1.0000 | 1.0000 | 0.9266 |
| IN5 | 0.4584 | 0.9216 | 0.0000 | 0.0000 |
| Three-topic mean | 0.8195 | 0.8992 | 0.6300 | 0.6422 |

### Average precision

| Need | Original | Synonym | LLM-expanded | Full description |
|---|---:|---:|---:|---:|
| IN2 | 0.1214 | 0.1009 | 0.0924 | 0.1046 |
| IN4 | 0.1445 | 0.1445 | 0.1445 | 0.0897 |
| IN5 | 0.0328 | 0.1231 | 0.0031 | 0.0000 |
| Three-topic MAP | 0.0995 | 0.1229 | 0.0800 | 0.0648 |

For IN2, the synonym rewrite reduces P@10 from 1.0 to 0.8 and retrieves
47 relevant cards in its top 50, versus 50 for the original. For IN4, both
retrieve 50 relevant cards and have identical metrics, despite different
rankings; 36 relevant synonym results are absent from the other three saved
top-50 runs. For IN5, synonym P@10 improves from 0.5 to 0.9 and its top 50
contains 31 relevant cards, versus 16 for the original; 19 of those 31 do not
appear in the other three saved top-50 runs. These uniqueness counts apply
only to the saved rankings, not the whole collection.

## Five-topic analysis (excluding synonyms)

- **IN1 — discard pile:** Original and expanded queries both have ten relevant
  results at the top. In their top 50, they retrieve 50 and 41 relevant cards
  respectively; the full-description query returns no results. The expanded
  run nevertheless finds 33 relevant cards absent from the other two saved
  top-50 runs, including Aipom (Neo Genesis 26), which can shuffle a card from
  the discard pile into the deck.
- **IN2 — Energy manipulation:** Original and full-description top tens are
  entirely relevant, while the expansion ranks Yamask (Plasma Freeze 54)
  third; its effect moves damage counters, not Energy. Their top-50 relevant
  counts are 50, 43 and 45 respectively.
- **IN3 — sea habitat:** Original and expansion both have ten relevant
  results at the top. The full description returns one card, Rare Candy
  (EX Sandstorm 88), which is a Trainer rather than a sea-dwelling Pokémon.
- **IN4 — draw and search:** Original and expansion each retrieve 50 relevant
  cards in the top 50. The full description retrieves 37; its seventh result,
  Delcatty ex (EX Crystal Guardians 91), searches the discard pile rather than
  the deck.
- **IN5 — realistic artwork:** Original and expansion retrieve 16 and 5
  relevant cards respectively in their top 50. The full description returns
  one card, Sandile (Dark Explorers 64), judged non-relevant. P@10 is zero for
  both modified formulations.

Across the five needs, the expansion finds 88 relevant topic-card pairs in its
top-50 runs that appear in neither of the other two formulations' top-50 runs.
These are unique within the saved rankings, not necessarily unique in the
whole collection.

## Conclusions and limitations

For these five information needs, the tested LLM expansions did **not** improve
mean P@10, nDCG@10 or MAP over the originals. They did surface some different
relevant cards, so the results do not establish that vocabulary mismatch was
never reduced. This is one fixed rewrite per need, not a general evaluation of
LLM rewriting; the exact generation settings were not recorded.

On the three topics with synonym runs, the synonym rewrite has the highest
mean P@10, nDCG@10 and MAP of the four methods. This improvement is driven by
IN5: the synonym rewrite performs worse than the original on IN2 and ties it
on the reported IN4 metrics. The three-topic outcome does not establish a
five-topic improvement or isolate the effects of individual synonyms.

Adding the full descriptions also did **not** improve the mean metrics. The
saved [Solr debug output](../IN-expansion/output/parsed-queries.json) shows
that the unchanged `mm=2<75%` configuration requires 51, 25, 46, 25 and 30
matching clauses for IN1–IN5. This is a plausible contributor to the low
result counts, but no parameter ablation was run to isolate the cause.
Negative instructions are searched as words, not enforced as exclusions, and
IN1's description includes named examples that can influence retrieval.

The comparisons use five topics, or three where synonyms are included, binary
labels and top-50 runs. Pooled judgments are incomplete outside the retrieved
results; no statistical significance claim or general conclusion about other
queries, models or retrieval configurations follows from these results.
