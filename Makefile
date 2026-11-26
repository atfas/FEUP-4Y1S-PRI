.PHONY: all pipeline eda exploratory flatten evaluate report clean embed semantic-start semantic-query
export SYSTEM

# Semantic search model (see semantic/models.py): minilm | gemma1 | gemma2
MODEL ?= minilm
SEMANTIC_DATA = data/_solr/databank_semantic_$(MODEL).json
SEMANTIC_SCHEMA = data/_solr/semantic_schema_$(MODEL).json
SEMANTIC_CORE = cards_$(MODEL)

all: pipeline eda

# Fetch Bulbapedia + TCGCSV, extract, link and merge prices -> data/_collections/*.json
pipeline:
	uv run python -m pipeline.main

# Statistics and figures used in the report -> data/_reports/eda/stats.json, report/figures/*.pdf
eda:
	uv run python -m pipeline.src.analysis.characterize

# Exploratory text report -> data/_reports/eda/exploratory/
exploratory:
	uv run python -m pipeline.src.analysis.exploratory_analysis

# Flatten the merged corpus for Solr -> data/_solr/
schema-flatten:
	uv run python -m solr.src.flatten data/_collections/databank.json --out-dir data/_solr --sep __ --schema

evaluate:
	@if [ ! -x evaluation/trec_eval/trec_eval ]; then \
		./evaluation/build_trec_eval.sh; \
	fi

	@if [ ! -x evaluation/trec_eval/trec_eval ]; then \
		echo "Failed to build evaluation/trec_eval/trec_eval" >&2; \
		exit 1; \
	fi

	./evaluation/evaluate.sh

post-eval: evaluate
	@if [ -z "$(QUERY)" ]; then \
		echo "Error: QUERY argument is missing. Usage: make post-eval SYSTEM=default QUERY=0001" >&2; \
		exit 1; \
	fi
	python3 evaluation/scripts/update_qrels.py --results "evaluation/output/$$SYSTEM/results.trec" --query "$(QUERY)"
	python3 evaluation/scripts/export_card.py --query "$(QUERY)" --out-dir "evaluation/output/$$SYSTEM/cards"

# Flatten Schemaless
flatten:
	uv run python -m solr.src.flatten data/_collections/databank.json --out-dir data/_solr --sep __

# Embed the flattened corpus per facet -> data/_solr/databank_semantic_$(MODEL).json
# Also writes the DenseVectorField schema -> data/_solr/semantic_schema_$(MODEL).json
embed:
	@test -f data/_solr/databank.json || (echo 'Run "make flatten" first.' >&2; exit 1)
	uv run python -m semantic.get_embeddings --model $(MODEL) \
		--schema $(SEMANTIC_SCHEMA) \
		< data/_solr/databank.json > $(SEMANTIC_DATA)

# Index the semantic collection into its own core: cards_$(MODEL)
semantic-start:
	@test -f $(SEMANTIC_DATA) || (echo 'Run "make embed MODEL=$(MODEL)" first.' >&2; exit 1)
	SOLR_CORE=$(SEMANTIC_CORE) \
	DATA_FILE=$(CURDIR)/$(SEMANTIC_DATA) \
	EXTRA_SCHEMA_FILE=$(CURDIR)/$(SEMANTIC_SCHEMA) \
	./solr/conf/solrStart.sh

# Query a semantic core: make semantic-query MODEL=minilm Q="discard pile"
# Optional: FACETS=gameplay,species FUSION=max|rrf|weighted TOP_K=10
semantic-query:
	@test -n "$(Q)" || (echo 'Usage: make semantic-query MODEL=$(MODEL) Q="..."' >&2; exit 1)
	uv run python -m semantic.query_embedding --model $(MODEL) --core $(SEMANTIC_CORE) \
		--query "$(Q)" --top-k $(or $(TOP_K),10) \
		$(if $(FACETS),--facets $(FACETS),) \
		$(if $(FUSION),--fusion $(FUSION),)

# Needs a LaTeX installation with the acmart class (or upload report/ to Overleaf)
report:
	cd report && latexmk -pdf main.tex

clean:
	cd report && latexmk -C main.tex
