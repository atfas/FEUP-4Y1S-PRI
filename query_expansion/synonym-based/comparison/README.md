# Comparison across topics 0002, 0004 and 0005

The three runs contain up to 50 results per topic:

- `default.trec`: fresh requests using the original queries, with request-level
  `defType=lucene` and `df=all_text` overrides matching the default system.
  The shared Solr handler remained on the advanced configuration.
- `advanced.trec`: the corresponding saved advanced baseline for each topic.
- `expanded.trec`: the saved synonym-based rewrite for each topic.

The files in `qrels/` are isolated copies of the topic-specific reviewed
judgments, with unjudged results from all three runs added. They do not update
the shared `evaluation/qrels/` or the original topic review copies. Some
unjudged placeholders predate this pool and are outside the three runs.

All results in these three runs have been judged. The common snapshot is saved
as `qrels-reviewed.trec`, with metrics in `*-metrics-reviewed.txt`. Two older
unjudged placeholders outside the runs remain excluded from the snapshot.

To regenerate the snapshot and metrics after further review, run from the
repository root:

```bash
UV_NO_SYNC=1 uv run python evaluation/scripts/qrels2trec.py \
  --qrels query_expansion/synonym-based/comparison/qrels \
  > query_expansion/synonym-based/comparison/qrels-reviewed.trec

for system in default advanced expanded; do
  evaluation/trec_eval/trec_eval -q -c -m P.10 -m ndcg_cut.10 -m map \
    query_expansion/synonym-based/comparison/qrels-reviewed.trec \
    "query_expansion/synonym-based/comparison/$system.trec" \
    > "query_expansion/synonym-based/comparison/$system-metrics-reviewed.txt"
done
```

These commands overwrite the named snapshot and metric files. The `all` row
covers only these three topics, and MAP is based on top-50 runs. No semantic
run was available locally for this pool. The expanded queries also change
query parsing or phrase boosts, so the comparison evaluates complete rewrites,
not the isolated effects of individual synonyms.
