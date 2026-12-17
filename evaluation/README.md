# Search evaluation

This directory contains the evaluation pipeline for the Solr card search:
queries in `queries/`, relevance judgments (qrels) in `qrels/`, helper scripts in
`scripts/` and generated results in `output/`.

## Directory layout

```text
evaluation/
├── queries/            # one JSON Solr request per topic: 0001.json, 0002.json, ...
├── qrels/              # one relevance file per topic: 0001.txt, 0002.txt, ...
├── scripts/
│   ├── query.py          # unified retriever: --system + --addon -> TREC run
│   ├── query_solr.py     # individual runners (kept for direct use)
│   ├── query_semantic.py
│   ├── query_hybrid.py
│   ├── query_hyde.py
│   ├── solr2trec.py      # Solr JSON responses -> TREC run format
│   ├── qrels2trec.py     # qrels files -> TREC qrels (skips unjudged entries)
│   ├── update_qrels.py   # add retrieved-but-unjudged docs to a qrels file
│   ├── export_card.py    # print image links for every unjudged card
│   └── eval_graphs.py    # run systems and plot the metrics
├── build_trec_eval.sh  # clone and build trec_eval
└── output/
    ├── default/          # default-system results and metrics
    │   └── cards/        # default-system exported card JSON
    ├── advanced/         # advanced-system results and metrics
    ├── semantic_minilm/  # semantic results, one directory per model
    └── hybrid_minilm_rrf/  # hybrid results, one directory per model + fusion
        # addon runs append _<addon>: advanced_qe_in/, hybrid_minilm_rrf_hyde/, ...
```

## Input files

### Queries

Each query file must be named with a numeric topic ID, for example
`queries/0001.json`:

```json
{
  "query": "attacks discard pile",
  "information_need": "Cards whose attacks or abilities interact with the discard pile",
  "fields": "id,score",
  "limit": 30,
  "sort": "score desc,id asc"
}
```

The file is sent as-is to the Solr `select` endpoint, so `query`, `fields`,
`limit`, `sort` and `params` follow the normal Solr JSON request API. A new
query is added by copying an existing file and changing the `query`/`params`.

`information_need` is optional and only used by the semantic system: it is a
longer natural-language description of the topic. Embeddings usually work
better with it than with the short keyword `query`, so pass
`QUERY_FIELD=information_need` (or `--query-field information_need` to
`query_semantic.py`) to embed it instead of `query`. When the field is missing
from a query file, the script falls back to `query`.

### Qrels

Each qrels file uses the same numeric topic ID, for example `qrels/0001.txt`.
Every non-empty line is a document ID optionally followed by a grade:

```text
# comment lines are ignored
card:charizard-base-4 1      # relevant
card:charizard-151-6 0       # not relevant
card:charizard-ex-generations-11
```

- `1` marks the card as relevant, `0` as not relevant.
- A line with only a document ID (no grade) is an *unjudged placeholder*. It is
  skipped when the TREC qrels are built, so it does not affect the metrics.
- Only one grade per document is allowed; conflicting grades abort the run.
- A qrels file needs at least one graded entry (`0` or `1`). If every line is
  unjudged, that query is skipped by `qrels2trec.py`.

## Running the evaluation

Index the corpus and start Solr first:

```bash
make flatten                 # data/_collections -> data/_solr (needed by Solr)
./solr/conf/solrStart.sh     # start container, apply schema, index data
```

Then run every query and compute metrics:

```bash
make evaluate SYSTEM=default                 # BM25 default system on the cards core
make evaluate SYSTEM=advanced                # BM25 advanced system on the cards core
make evaluate SYSTEM=semantic MODEL=minilm   # semantic system on the cards_minilm core
make evaluate SYSTEM=hybrid MODEL=minilm     # BM25 advanced + dense, fused
```

This target builds `trec_eval` the first time (via `build_trec_eval.sh`) and
then runs `evaluate.sh`, which:

1. converts all `qrels/*.txt` to `output/<system>/qrels.trec` (`qrels2trec.py`);
2. runs every `queries/*.json` against Solr;
3. converts the responses to `output/<system>/results.trec`;
4. runs `trec_eval` and writes per-query metrics to `output/<system>/metrics.txt`.
   Topics with graded qrels but no retrieved results are included with zero scores.

`SYSTEM` is required and must be `default`, `advanced`, `semantic` or `hybrid`:

- `default` and `advanced` apply `solr/conf/<system>-system.json` to the `/select`
  handler of the `cards` core and verify it before writing results. The chosen
  system remains active after evaluation; do not run evaluations for different
  systems concurrently on the same core.
- `semantic` does not touch the `/select` handler. It queries `cards_<model>` with
  `semantic/query_embedding.py`-style facet KNN (`query_semantic.py`), searching
  all three facet vectors (gameplay, species, artist) for every query and fusing
  them, and writes to `output/semantic_<model>/`. `MODEL` selects the core and
  must match an index built with `make semantic-start MODEL=...` (`minilm`,
  `gemma1` or `gemma2`). `STRATEGY` selects how the vectors are combined:
  `fused` (default, one KNN per facet then fusion), `mean` (one KNN on
  `vec_mean`, the mean of the facet vectors) or `solr` (the three KNN clauses
  OR-ed in a single request).
- `hybrid` applies the advanced system to `cards` and runs the BM25 branch there,
  plus the dense branch on `cards_<model>`, then fuses the two lists
  (`query_hybrid.py`) into `output/hybrid_<model>_<fusion>/`. `HYBRID_FUSION`
  selects `rrf` (default), `weighted` (`HYBRID_ALPHA`, BM25 weight, default 0.5)
  or `combmnz`; `HYBRID_RRF_K` (60) and `HYBRID_CANDIDATES` (100) tune depth and
  the RRF constant, and `FACET_FUSION` (default `max`) controls the dense facet
  fusion inside the dense branch.

All systems share the same `qrels/*.txt`; each output directory gets its own
`qrels.trec` snapshot and its own `results.trec`, so default, advanced, semantic
and hybrid coexist under `output/`. Re-running a system overwrites that
system's generated files, but leaves the others untouched.

### Addons

`ADDON` applies a query transformation on top of the running system. It is
allowed for `advanced` and `hybrid`, and `hyde` also for `semantic` (the others
exit with an error):

| `ADDON` | effect |
|---|---|
| `none` (default) | the original `query` |
| `info_need` | use the `information_need` description instead |
| `qe_in` | the full-description expanded query (`query_expansion/IN-expansion`) |
| `qe_syn` | the synonym-expanded query (`query_expansion/synonym-based`) |
| `qe_llm` | the LLM-rewritten query (`query_expansion/LLM-rewrite`) |
| `hyde` | HyDE: hypothetical-document vectors replace the query vector on the dense side (`HYDE_MODE=single|mean|mean_q`). `HYDE_BM25=append` also appends the generated text to the BM25 query: default on `advanced` (it has no dense side), off on `semantic` and `hybrid` (output `hybrid_minilm_rrf_hyde_append/` when on) |

Addon runs get their own output directory (`advanced_qe_in/`,
`hybrid_minilm_rrf_hyde/`, ...):

```bash
make evaluate SYSTEM=advanced ADDON=qe_in
make evaluate SYSTEM=hybrid ADDON=hyde HYDE_MODE=mean_q    # HyDE on the dense side only
make evaluate SYSTEM=hybrid ADDON=hyde HYDE_BM25=append     # also append the text to BM25
make evaluate SYSTEM=semantic ADDON=hyde
make evaluate SYSTEM=advanced ADDON=hyde MM=2          # relax minimum-should-match
make post-eval SYSTEM=hybrid ADDON=info_need QUERY="0001 0002"
```

`MM` overrides the BM25 minimum-should-match for that run (`2`, `2<50%`, ...). This matters for addons that make the query longer: with the advanced default `mm=2<75%`, expanded queries often match almost nothing, so a relaxed `MM` separates the addon's effect from that parameter clash.

Every combination goes through one entry point, `evaluation/scripts/query.py`
(`--system` + `--addon`), which dispatches to the same dense, BM25 and fusion
helpers used by the individual scripts.

Use another Solr port or core when needed:

```bash
SOLR_PORT=8984 SOLR_CORE=cards make evaluate SYSTEM=default
SOLR_CORE=cards_test make evaluate SYSTEM=semantic MODEL=minilm
make evaluate SYSTEM=semantic MODEL=minilm STRATEGY=mean   # mean vector
make evaluate SYSTEM=semantic MODEL=minilm STRATEGY=solr   # Solr-side OR
```

## Interactive query (`make query`)

Runs one query through any system and prints the top results with the first print image link of
each card:

```bash
make query Q="discard pile" SYSTEM=advanced
make query Q="ocean" SYSTEM=semantic MODEL=minilm
make query Q="draw cards" SYSTEM=hybrid MODEL=minilm ADDON=hyde
make query Q="energy" SYSTEM=hybrid HYBRID_FUSION=weighted HYBRID_ALPHA=0.3 TOP_K=20
```

The options mirror the evaluation: `SYSTEM`, `MODEL`, `ADDON`, `STRATEGY`, `FACET_FUSION`,
`HYBRID_FUSION`, `HYBRID_ALPHA`, `HYBRID_RRF_K`, `HYBRID_CANDIDATES`, `QUERY_FIELD`,
`HYDE_MODE`, `TOP_K` and `INFORMATION_NEED`. For `default`, `advanced` and `hybrid` it applies the
matching `/select` configuration first (as `evaluate.sh` does); `NO_CONFIG=1` skips that.

## Judging results (`make post-eval`)

`make post-eval` is the interactive loop used to turn retrieved documents into
judgments. It runs `make evaluate` first (so Solr must be running), then:

1. `export_card.py` reads the qrels file, loads the matching documents from
   `data/_solr/databank.json`, saves each one to `output/<system>/cards/<document_id>.json`,
   and prints the document ID followed by its card image link(s). Each run
   clears the card JSON files exported by previous runs for that system first, so its `cards/`
   directory only contains the batch currently under review.
2. `update_qrels.py` reads `output/<system>/results.trec` and appends every
   document retrieved for the topic but missing from `qrels/<topic>.txt` as an
   unjudged placeholder (document ID only). This runs by default so every
   strategy test adds its own results to the qrels you are judging; set
   `SYNC_QRELS=0` to skip it.

```bash
make post-eval SYSTEM=default QUERY=0001               # evaluate + sync + export cards
make post-eval SYSTEM=default QUERY=0001 SYNC_QRELS=0  # evaluate + export cards only
make post-eval SYSTEM=semantic MODEL=minilm QUERY=0003 STRATEGY=mean
```

The source qrels in `qrels/` are shared across systems, allowing every system to use the same
judgments. Each system's `qrels.trec` is a snapshot from its own most recent evaluation.

```bash
make post-eval SYSTEM=default QUERY=0001
```

For every link printed, open the image and decide whether the card is relevant
to the query, then edit `qrels/<topic>.txt` and add the grade after the ID:

```text
card:some-card-1-1 1    # relevant
card:some-card-2-2 0    # not relevant
```

After judging a batch, rerun `make evaluate SYSTEM=default` (or
`make post-eval SYSTEM=default QUERY=...` again) to refresh the metrics and pull the next batch
of unjudged results. Use `SYSTEM=advanced` when evaluating the advanced system.
Cards saved to `output/<system>/cards/<document_id>.json` can be inspected without querying
Solr again, which is handy for images in Japanese or other languages where the
card text needs a closer look.

> `QUERY` accepts one topic or a list: `QUERY=0006`, `QUERY="0006 0007 0008"` or
> `QUERY=0006,0007,0008`. Each topic is synced and exported into its own qrels
> file. `QUERY=1` and `QUERY=0001` are equivalent, and any numeric topic ID is
> valid (there is no fixed upper bound).

> Qrels are pooled automatically when testing a query. If you disable it with
> `SYNC_QRELS=0`, semantic metrics are computed against BM25-pooled judgments
> only and will understate dense retrieval, because most of its top results have
> never been judged.

## Graphs (`make graphs`)

`evaluation/scripts/eval_graphs.py` runs `make evaluate` once per registered
system, parses each `metrics.txt`, snapshots it to
`evaluation/output/graphs/metrics/<label>.json`, and renders every registered
graph to `evaluation/output/graphs/*.png`. The `precision_recall` graph also
records the curve data in `evaluation/output/graphs/precision_recall.csv`
(system, recall level, interpolated precision), taken from trec_eval's
`iprec_at_recall_*` for the all-query aggregate.

```bash
make graphs                                              # evaluate all systems + plot
make graphs ARGS="--no-run"                             # reuse snapshots
make graphs ARGS="--systems default semantic_minilm_mean --queries 0003 0004"
uv run python evaluation/scripts/eval_graphs.py --list-graphs
```

Systems are registered in `SYSTEMS` and graphs in `GRAPHS` inside the script.
Adding a graph is one decorated function; it receives
`{system: {metric: {query_id: value}}}` (the aggregate is under query id `all`)
and the output directory:

```python
@graph("recall_by_query", "Recall@10 for each query.")
def recall_by_query(metrics, out_dir):
    plot_metric_by_query(metrics, out_dir / "recall_by_query.png",
                         "Recall@10 by query", "recall_10")
```

## Adding a new query

1. Add `queries/NNNN.json` with the same structure as the existing files and the
   Solr parameters to test, using the next free numeric ID.
2. Add `qrels/NNNN.txt` containing at least one **graded** placeholder, either
   relevant or not relevant, for example:

   ```text
   card:charizard-base-4 1
   ```

   Do not leave it empty or with only ungraded IDs: unjudged entries are
   skipped, and the query needs at least one judgment to be evaluated.
3. Make sure Solr is running, then bootstrap the topic:

   ```bash
   make post-eval SYSTEM=default QUERY=NNNN
   ```

   This retrieves the results, appends them to `qrels/NNNN.txt` as unjudged
   placeholders, and prints the image links to review. Grade the cards as
   described above and rerun `make evaluate SYSTEM=default` when done.

System-wide search parameters are configured in `solr/conf/`; query-specific text and filters can
be edited in `queries/NNNN.json`. Rerun `make post-eval SYSTEM=default QUERY=NNNN` (or use
`SYSTEM=advanced`); the shared qrels file is reused, so already judged cards keep their grades.
