# Topic 0002: move / transfer

This experiment compares the existing advanced BM25 system with manually expanded
queries. The experimental request in `0002.json` uses the same topic ID, result
limit and request parameters as the corresponding file in `evaluation/queries/`.

| Topic | Original term | Added term | Rationale and limitations |
|---|---|---|---|
| 0002 | move | transfer | A possible near-synonym for moving Energy. In the local rules text it also appears in ability names for other effects, so it may add noise or affect ranking without finding new cards. |

This is a candidate to evaluate, not a validated improvement. Topic 0003's
existing OR alternatives are part of the baseline. Add other alternatives only
after checking their meaning and occurrence in the relevant document fields.
Keep the original topic IDs and save the exact queries used for a run.

The expanded query for 0002 uses an explicit Boolean operator, whereas the
baseline relies on eDisMax's minimum-match setting and phrase boosts. The
syntax may change ranking beyond the synonym itself; inspect the parsed queries
and score explanations with Solr `debugQuery=true` and report this limitation.
In the current run, the parsed phrase boost changed from `"move discard energy"`
to `"move transfer discard energy"`, so a ranking difference cannot be
attributed to the synonym alone.

## Run the experiment

Start Solr and index the collection as described in
[solr/README.md](../../../solr/README.md). The startup script recreates the core.
Activate the advanced configuration:

```bash
./solr/conf/solrSetAdvanced.sh
```

Run both sets of requests against the same core from the repository root:

```bash
mkdir -p query_expansion/synonym-based/q0002/output
set -o pipefail
uv run python evaluation/scripts/query_solr.py \
  --queries evaluation/queries \
  --uri http://localhost:8983/solr \
  --collection cards > query_expansion/synonym-based/q0002/output/baseline.json
uv run python evaluation/scripts/solr2trec.py --run-id baseline \
  < query_expansion/synonym-based/q0002/output/baseline.json \
  > query_expansion/synonym-based/q0002/output/baseline.trec
uv run python evaluation/scripts/query_solr.py \
  --queries query_expansion/synonym-based/q0002 \
  --uri http://localhost:8983/solr \
  --collection cards > query_expansion/synonym-based/q0002/output/synonyms.json
uv run python evaluation/scripts/solr2trec.py --run-id synonyms \
  < query_expansion/synonym-based/q0002/output/synonyms.json \
  > query_expansion/synonym-based/q0002/output/synonyms.trec
```

Do not change the `cards` core's configuration between the baseline and
experimental runs, or run another evaluation against that core concurrently.
Adjust the URI and collection for a different Solr instance.
The baseline runner reads all original topics; the experimental directory
contains only topic 0002.
These commands overwrite the named files in `output/`; save previous runs
elsewhere first if they must be retained.

## Judge and compare

Pool results from all systems being compared, then judge new cards against the
original information need. The existing `output/review-qrels/0002.txt` is an
isolated review copy; it does not modify the group's shared qrels:

```bash
uv run python evaluation/scripts/update_qrels.py \
  --results query_expansion/synonym-based/q0002/output/baseline.trec --query 0002 \
  --qrels-dir query_expansion/synonym-based/q0002/output/review-qrels
uv run python evaluation/scripts/update_qrels.py \
  --results query_expansion/synonym-based/q0002/output/synonyms.trec --query 0002 \
  --qrels-dir query_expansion/synonym-based/q0002/output/review-qrels
uv run python evaluation/scripts/export_card.py \
  --query 0002 --qrels-dir query_expansion/synonym-based/q0002/output/review-qrels \
  --out-dir query_expansion/synonym-based/q0002/output/cards
```

Add `0` or `1` judgments in the isolated review copy. The export command clears
previously exported card JSON files in its output directory. See
[evaluation/README.md](../../../evaluation/README.md) for the judgment format
and workflow.

After judging, evaluate both saved runs using the same qrels snapshot:

```bash
uv run python evaluation/scripts/qrels2trec.py \
  --qrels query_expansion/synonym-based/q0002/output/review-qrels \
  > query_expansion/synonym-based/q0002/output/0002-qrels-reviewed.trec

evaluation/trec_eval/trec_eval -q -c -m P.10 -m ndcg_cut.10 -m map \
  query_expansion/synonym-based/q0002/output/0002-qrels-reviewed.trec \
  query_expansion/synonym-based/q0002/output/baseline.trec \
  > query_expansion/synonym-based/q0002/output/0002-baseline-reviewed.txt

evaluation/trec_eval/trec_eval -q -c -m P.10 -m ndcg_cut.10 -m map \
  query_expansion/synonym-based/q0002/output/0002-qrels-reviewed.trec \
  query_expansion/synonym-based/q0002/output/synonyms.trec \
  > query_expansion/synonym-based/q0002/output/0002-synonyms-reviewed.txt
```

The `all` row here refers only to topic 0002. Both runs retrieve at most 50
documents, and incomplete judgments can bias the metrics.
