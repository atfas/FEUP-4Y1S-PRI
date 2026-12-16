# HyDE: searching with hypothetical cards

HyDE (*Hypothetical Document Embeddings*, Gao et al., 2023) searches with a fake answer
instead of the question. A language model writes a document that would answer the query,
the document is embedded with the same model as the collection, and its vector replaces the
query vector in the nearest-neighbour search. The generated document may be wrong in its
details; what matters is that it is written like the documents in the collection.

## Why it fits this collection

Card effects follow a very fixed phrasing (*"Once during your turn, you may…"*, *"Search your
deck for …, then shuffle your deck."*), while the evaluation queries are short keyword lists
(`search deck basic bench`). A hypothetical card written in the card style should land closer to
the relevant cards in the embedding space than the keyword query does.

**Experimental question:** does embedding hypothetical cards retrieve better than embedding the
query (`semantic`) or its written information need (`QUERY_FIELD=information_need`)?

## How it works

1. **Generation (offline, once).** For each query in `evaluation/queries/`, the prompt in
   [`prompts.py`](prompts.py) asks for 5 hypothetical cards in the format embedded for the
   `gameplay` facet (`Name | kind | stage | type | Attack: effect`), with one extra sentence about
   the Pokémon or its artwork when the need is about them. The prompt only sees the query and its
   information need, never the qrels or any judged card. The output is stored in
   [`generated/`](generated/) and committed, so the evaluation is reproducible without calling a
   language model.
2. **Search.** [`evaluation/scripts/query_hyde.py`](../evaluation/scripts/query_hyde.py) encodes
   the hypothetical cards with the **document** encoder of the semantic core, builds one vector
   per query and searches the `cards_<model>` core with the same facets, strategies and fusion as
   `query_semantic.py`. Only the query vector changes, so differences come from HyDE alone.

| `HYDE_MODE` | query vector |
|---|---|
| `single` | the first hypothetical card |
| `mean` | mean of the 5 hypothetical cards |
| `mean_q` (default) | mean of the 5 cards and the encoded query, as in the paper |

The mean is renormalised, like every vector in the index (cosine similarity).

## Running it

Requires the semantic core (see [`semantic/README.md`](../semantic/README.md)):

```bash
make embed MODEL=minilm
make semantic-start MODEL=minilm REEMBED=0

make evaluate SYSTEM=hyde MODEL=minilm HYDE_MODE=mean_q   # -> evaluation/output/hyde_minilm_mean_q/
make evaluate SYSTEM=hyde MODEL=minilm HYDE_MODE=mean
make evaluate SYSTEM=hyde MODEL=minilm HYDE_MODE=single

# pool and judge the cards HyDE retrieves that were never judged
make post-eval SYSTEM=hyde MODEL=minilm HYDE_MODE=mean_q QUERY=0007
```

`STRATEGY` (`fused`, `mean`, `solr`) works as for `SYSTEM=semantic`. The three HyDE runs are also
listed in `evaluation/scripts/eval_graphs.py`.

## Regenerating the hypothetical cards

Not needed to reproduce the results. To regenerate on purpose (existing files are kept unless
`OVERWRITE=1`):

```bash
make hyde-generate PROVIDER=ollama LLM=llama3.1 OVERWRITE=1
ANTHROPIC_API_KEY=... make hyde-generate PROVIDER=anthropic LLM=claude-haiku-5-5 OVERWRITE=1
```

## The committed cards

The cards in `generated/` were written in a single pass by `claude-opus-5-5`, run in a fresh
context with no tools: it received only the prompt from `prompts.py` with each query and its
information need, and nothing about the collection or the relevance judgments. Each file records
the generator, the prompt version and the date.

## Limitations

- **Hallucination.** The cards are invented. Mechanics that do not exist in the game can pull the
  vector away from real cards.
- **Single generation.** One sample of 5 cards per query; results depend on the prompt and on
  the sample. Regenerating with another model is the natural robustness check.
- **Artwork (IN5).** A text description of a realistic illustration cannot match an image; text
  embeddings of card text are not expected to help this need.
- **Cost.** In a live system HyDE adds one language-model call per query; here it is paid once,
  offline, for the 8 evaluation queries.

## Reference

L. Gao, X. Ma, J. Lin, J. Callan. *Precise Zero-Shot Dense Retrieval without Relevance Labels.*
ACL 2023.
