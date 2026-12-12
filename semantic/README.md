# Semantic Search

Semantic search retrieves documents by meaning rather than exact term matches. Each document is
represented by a **dense vector**: a short list of floats (384 or 768 values here) that encodes its
content, in contrast with the sparse, vocabulary-sized vectors behind a traditional inverted index.

At query time the query is embedded by the same model and Solr returns the nearest document vectors
with the `{!knn}` query parser. Because both sides live in the same embedding space, a query can
match a card that never uses its words.

This directory adapts the classic `sentence-transformers` + Solr tutorial to this corpus. The
tutorial's shape is preserved — read JSON from stdin, add vectors, write JSON to stdout; embed the
query; POST a KNN query — but the implementation is facet-aware and model-aware.

## Corpus and facets

The source is the flattened collection produced by `make flatten`
(`data/_solr/databank.json`, 13,972 cards). A full card is long: the median card has ~1,100 words
once every print, price and Pokédex entry is concatenated, which is far beyond MiniLM's 256-token
limit and mixes unrelated topics into one vector.

Each card is therefore embedded as up to **three independent views**:

| facet | fields, in order | why |
|---|---|---|
| `gameplay` | `title`, `name`, `kind`, `subtype`, `stage`, `type`, `rules_text`, `trivia`, `tags` | mechanics: what the card does |
| `species` | `pokemon__name`, `pokemon__biology`, `pokemon__pokedex_text` | the linked Pokémon's lore |
| `artist` | `prints__artist__name`, `prints__artist__description`, `prints__artist__artwork` | the illustrator's style and history |

`rules_text` already carries one `Name: effect` pair per line, so attacks and abilities stay paired
instead of being flattened into separate parallel lists. Identical lines (the same attack reprinted
across expansions) are deduplicated.

Empty facets are skipped: the 1,430 Trainer and Energy cards have no `species` vector, so
`vec_species` simply does not exist on those documents.

Word caps per facet are defined in [`models.py`](models.py) and keep each text inside the model's
context window. Gameplay always gets the largest budget.

## Models

One Solr core per model, because the embedding dimensions differ and vector spaces must never be
mixed.

| key | Hugging Face id | dim | max tokens | prompts | notes |
|---|---|---|---|---|---|
| `minilm` | `sentence-transformers/all-MiniLM-L6-v2` | 384 | 256 | none | small, fast baseline |
| `gemma1` | `google/embeddinggemma-300m` | 768 | 2048 | `query` / `document` | gated: accept the licence and run `hf auth login` |
| `gemma2` | `google/embeddinggemma-2` | 768 | 8192 | `query` / `document` | Apache 2.0, easiest Gemma to run |

Documents are encoded with the `document` prompt and queries with the `query` prompt when the model
defines them. MiniLM defines none, so both sides are encoded as-is. The registry also detects a
missing prompt and falls back with a warning instead of failing.

## Pipeline

```bash
make flatten                       # data/_solr/databank.json + databank_schema.json
make embed MODEL=minilm            # data/_solr/databank_semantic_minilm.json + semantic_schema_minilm.json
make semantic-start MODEL=minilm   # creates/recreates the cards_minilm core and indexes it
make semantic-query MODEL=minilm Q="discard pile"
```

`make start` brings up the base Solr core and then runs `semantic-start` for every model in
`MODELS` (default `minilm gemma1 gemma2`); each model needs its `make embed` output first, and
models that fail are reported at the end without stopping the others:

```bash
make start                       # base core + minilm + gemma1 + gemma2
make start MODELS="minilm gemma2" # only some models
make semantic-start MODEL=minilm REEMBED=0  # index existing vectors without re-embedding
```

`semantic-start` (and therefore `make start`) rebuilds the embeddings first by default; pass
`REEMBED=0` to reuse `databank_semantic_<model>.json` as-is.

`make embed` reads the flattened collection on stdin and writes it back with four new fields per
document:

```json
{
  "id": "card:abra-151-63",
  "title": "Abra (151 63)",
  "vec_gameplay": [0.0123, -0.0456, ...],
  "vec_species": [...],
  "vec_artist": [...],
  "vec_mean": [...]
}
```

`vec_mean` is the renormalised mean of the facet vectors that exist for the document. All original
fields are preserved, so the semantic core is a complete replacement for the BM25 core rather than
an auxiliary index. Vectors are unit-normalised and rounded to six decimals.

`make semantic-start` recreates the core, applies the base schema, applies the generated
`DenseVectorField` schema, and posts the JSON. The generated schema adds one field type per
dimension and four fields:

```json
{
  "add-field-type": [{
    "name": "cardVector384Cosine",
    "class": "solr.DenseVectorField",
    "vectorDimension": 384,
    "similarityFunction": "cosine",
    "knnAlgorithm": "hnsw"
  }],
  "add-field": [
    {"name": "vec_gameplay", "type": "cardVector384Cosine", "indexed": true, "stored": true},
    {"name": "vec_species",  "type": "cardVector384Cosine", "indexed": true, "stored": true},
    {"name": "vec_artist",   "type": "cardVector384Cosine", "indexed": true, "stored": true},
    {"name": "vec_mean",     "type": "cardVector384Cosine", "indexed": true, "stored": true}
  ]
}
```

Use `--no-store` when generating the schema to skip storing vectors, which saves ~64 MB per core
for MiniLM and ~129 MB for the 768-dim models at the cost of not being able to inspect them in the
dashboard.

## Querying

```bash
# all three facet views are always searched and fused
uv run python -m semantic.query_embedding --model minilm --core cards_minilm \
    --query "discard pile"

# machine-readable, rank-based fusion
uv run python -m semantic.query_embedding --model minilm --core cards_minilm \
    --query "Pokémon that live in the ocean" --fusion rrf --json
```

The script encodes the query once and then picks one of three strategies:

| `--strategy` | Solr requests | what is searched |
|---|---|---|
| `fused` (default) | one per facet | `vec_gameplay`, `vec_species`, `vec_artist`, then the lists are fused |
| `mean` | one | `vec_mean`, the mean of the facet vectors, so every card is one point |
| `solr` | one | the three KNN clauses OR-ed, letting Solr add the clause scores |

With `fused`, a query never has to declare which view of a card it is about: a Trainer card simply
has no `vec_species`, so that facet contributes nothing for it while the other two still do.
`mean` and `solr` need the index built with the current schema (`vec_mean` is new), so re-run
`make embed MODEL=... && make semantic-start MODEL=...` once after pulling these changes.

| `--fusion` | score | use |
|---|---|---|
| `max` (default) | best facet score per card | "does this card match in any view?" |
| `rrf` | `Σ 1/(60 + rank)` over facets | robust to score scales |
| `weighted` | `Σ weight × facet score` | gameplay-first ranking (`0.6 / 0.2 / 0.2` by default) |

`--fusion` only changes how the per-facet lists are combined; with `mean`/`solr` there is a single
list, so it keeps that list's order. `--weights` overrides the weighted defaults, `--candidates`
controls how many neighbours are fetched per facet before fusion, and `--json` prints
`{id, title, score, facets}` objects that can be converted to TREC for the evaluation harness.

Example queries for the report's information needs:

```bash
make semantic-query Q="discard pile"
make semantic-query Q="move discard recover energy ability"
make semantic-query Q="Pokémon that live in the ocean"
make semantic-query Q="ability draw cards search deck"
make semantic-query Q="realistic illustration style"
```

## Evaluation

Semantic systems plug into the existing harness and keep their own output
directory, so BM25 and every model can coexist:

```bash
make evaluate SYSTEM=semantic MODEL=minilm   # -> evaluation/output/semantic_minilm/
make evaluate SYSTEM=semantic MODEL=gemma2   # -> evaluation/output/semantic_gemma2/
```

The semantic branch skips the `/select` system configuration used by
`default`/`advanced`, queries the `cards_<model>` core through
`evaluation/scripts/query_semantic.py`, and writes TREC runs in the same format
as `solr2trec.py`, so `trec_eval` is unchanged.

All systems share `evaluation/qrels/`. `make post-eval` pools a run's unjudged
results into the qrels of the topic being reviewed by default, so every strategy
test contributes its own candidates to the same judgments. Disable it with
`SYNC_QRELS=0` if you only want to inspect results:

```bash
make post-eval SYSTEM=semantic MODEL=minilm QUERY=0003 STRATEGY=mean
make post-eval SYSTEM=semantic MODEL=minilm QUERY=0003 SYNC_QRELS=0
```

## Files

| file | role |
|---|---|
| `models.py` | model registry, prompts, caps, batch encoding, schema payload |
| `text.py` | builds the three facet texts from a flattened document |
| `get_embeddings.py` | offline preprocessing: stdin → JSON with vectors |
| `query_embedding.py` | query encoding, KNN requests, facet fusion |

Inspect a card's facet texts before encoding:

```bash
uv run python -m semantic.text --id "card:charizard-base-set-4"
```

## Notes

- **Environment**: Python 3.14 with `torch 2.15.0+cu132` and `sentence-transformers 6.3.0`.
- **Model cache**: set `HF_HOME=.cache/huggingface` to keep downloads in the repository; `.cache/`
  is gitignored.
- **Separate cores** keep the BM25 baseline (`cards`) intact. Hybrid retrieval can later query both
  cores and fuse, or push vectors into `cards` with atomic updates.
- **Evaluation**: dense retrieval returns many unjudged cards, so compare systems with
  `make post-eval` to pool new judgments before trusting nDCG differences.
- **Smoke test**: pass `--limit 200` to `get_embeddings` and index into a throwaway core before a
  full run; schema and facet bugs surface in about a minute instead of after a full encode.
