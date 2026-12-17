.PHONY: all pipeline eda exploratory flatten evaluate post-eval query report clean embed start semantic-start semantic-query graphs hyde-generate

# Semantic search model (see semantic/models.py): minilm | gemma1 | gemma2
MODEL ?= minilm
# Models brought up by `make start`
MODELS ?= minilm gemma2
# Query strategy: fused (3 KNN + fusion) | mean (vec_mean) | solr (3 KNN OR-ed)
STRATEGY ?= fused
# JSON field embedded as the query text: query | information_need | ...
QUERY_FIELD ?= query
# Pool retrieved-but-unjudged docs into the qrels of the query being tested.
SYNC_QRELS ?= 1
# Addon applied on top of advanced/hybrid: none | info_need | qe_in | qe_syn | qe_llm | hyde
ADDON ?= none
ADDON_SUFFIX = $(if $(filter-out none,$(ADDON)),_$(ADDON),)
# Optional BM25 minimum-should-match override, e.g. MM=2 or MM='2<50%'
MM ?=
# Hybrid (BM25 + dense) fusion: rrf | weighted | combmnz
HYBRID_FUSION ?= rrf
HYBRID_ALPHA ?= 0.5
HYBRID_RRF_K ?= 60
HYBRID_CANDIDATES ?= 100
FACET_FUSION ?= max
# HyDE query vector: single | mean | mean_q (see evaluation/scripts/query_hyde.py)
HYDE_MODE ?= mean_q

export SYSTEM
export MODEL
export STRATEGY
export QUERY_FIELD
export ADDON
export MM
export HYBRID_FUSION
export HYBRID_ALPHA
export HYBRID_RRF_K
export HYBRID_CANDIDATES
export FACET_FUSION
export HYDE_MODE
export HYDE_BM25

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

# Where evaluate.sh writes results for the selected system.
ifeq ($(SYSTEM),semantic)
EVAL_OUTPUT = evaluation/output/semantic_$(MODEL)$(ADDON_SUFFIX)
else ifeq ($(SYSTEM),hybrid)
EVAL_OUTPUT = evaluation/output/hybrid_$(MODEL)_$(HYBRID_FUSION)$(ADDON_SUFFIX)
else
EVAL_OUTPUT = evaluation/output/$(SYSTEM)$(ADDON_SUFFIX)
endif

post-eval:
	@if [ -z "$(SYSTEM)" ]; then \
		echo "Error: SYSTEM is required. Usage: make post-eval SYSTEM=default QUERY=0001" >&2; \
		exit 1; \
	fi
	@$(MAKE) evaluate
	@if [ -z "$(QUERY)" ]; then \
		echo "Error: QUERY argument is missing. Usage: make post-eval SYSTEM=default QUERY=\"0001 0002\"" >&2; \
		exit 1; \
	fi
	@if [ "$(SYNC_QRELS)" = "1" ]; then \
		python3 evaluation/scripts/update_qrels.py \
			--results "$(EVAL_OUTPUT)/results.trec" --query $(QUERY); \
	else \
		echo "Skipping qrels sync (SYNC_QRELS=0)."; \
	fi
	python3 evaluation/scripts/export_card.py --query $(QUERY) --out-dir "$(EVAL_OUTPUT)/cards"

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

# Start the base Solr core, then index every semantic model core.
# MODELS overrides the list, e.g. make start MODELS="minilm gemma2".
start:
	./solr/conf/solrStart.sh
	@failed=""; for model in $(MODELS); do \
		echo "==> semantic-start MODEL=$$model"; \
		$(MAKE) semantic-start MODEL=$$model || failed="$$failed $$model"; \
	done; \
	if [ -n "$$failed" ]; then \
		echo "Failed to start:$$failed" >&2; \
		exit 1; \
	fi

# Rebuild the embeddings before indexing. Set REEMBED=0 to reuse the current file.
REEMBED ?= 1

# Index the semantic collection into its own core: cards_$(MODEL)
semantic-start:
	@if [ "$(REEMBED)" = "1" ]; then \
		$(MAKE) embed; \
	fi
	@test -f $(SEMANTIC_DATA) || (echo 'Run "make embed MODEL=$(MODEL)" first (or drop REEMBED=0).' >&2; exit 1)
	SOLR_CORE=$(SEMANTIC_CORE) \
	DATA_FILE=$(CURDIR)/$(SEMANTIC_DATA) \
	EXTRA_SCHEMA_FILE=$(CURDIR)/$(SEMANTIC_SCHEMA) \
	./solr/conf/solrStart.sh

# Query a semantic core: make semantic-query MODEL=minilm Q="discard pile"
# Every query searches all three facet vectors (gameplay, species, artist).
# Optional: STRATEGY=fused|mean|solr FUSION=max|rrf|weighted TOP_K=10
semantic-query:
	@test -n "$(Q)" || (echo 'Usage: make semantic-query MODEL=$(MODEL) Q="..."' >&2; exit 1)
	uv run python -m semantic.query_embedding --model $(MODEL) --core $(SEMANTIC_CORE) \
		--query "$(Q)" --top-k $(or $(TOP_K),10) \
		--strategy $(STRATEGY) \
		$(if $(FUSION),--fusion $(FUSION),)

# Demo one query and print the top results with image links:
# make query Q="discard pile" [SYSTEM=advanced MODEL=minilm ADDON=none STRATEGY=fused
#   FACET_FUSION=max HYBRID_FUSION=rrf HYBRID_ALPHA=0.5 HYBRID_RRF_K=60
#   HYBRID_CANDIDATES=100 QUERY_FIELD=query HYDE_MODE=mean_q TOP_K=10
#   INFORMATION_NEED="..." NO_CONFIG=1 DEVICE=cpu]
query:
	@test -n "$(Q)" || (echo 'Usage: make query Q="..." [SYSTEM=advanced|semantic|hybrid]' >&2; exit 1)
	@uv run python evaluation/scripts/demo_query.py \
		--query "$(Q)" \
		--system $(or $(SYSTEM),advanced) \
		--model $(MODEL) \
		--addon $(ADDON) \
		--strategy $(STRATEGY) \
		--fusion $(FACET_FUSION) \
		--hybrid-fusion $(HYBRID_FUSION) \
		--alpha $(HYBRID_ALPHA) \
		--rrf-k $(HYBRID_RRF_K) \
		--candidates $(HYBRID_CANDIDATES) \
		--query-field $(QUERY_FIELD) \
		--hyde-mode $(HYDE_MODE) \
		--top-k $(or $(TOP_K),10) \
		$(if $(INFORMATION_NEED),--information-need "$(INFORMATION_NEED)",) \
		$(if $(DEVICE),--device $(DEVICE),) \
		$(if $(NO_CONFIG),--no-apply-config,)

# Run every system and render the metric graphs -> evaluation/output/graphs/
# Optional: ARGS="--no-run" or ARGS="--systems default semantic_minilm_mean"
graphs:
	uv run python evaluation/scripts/eval_graphs.py $(ARGS)

# Needs a LaTeX installation with the acmart class (or upload report/ to Overleaf)
report:
	cd report && latexmk -pdf main.tex

clean:
	cd report && latexmk -C main.tex

# Regenerate the HyDE hypothetical cards -> hyde/generated/<id>.json (committed).
# Usage: make hyde-generate PROVIDER=ollama LLM=llama3.1 [OVERWRITE=1]
hyde-generate:
	@test -n "$(PROVIDER)" -a -n "$(LLM)" || (echo 'Usage: make hyde-generate PROVIDER=anthropic|ollama LLM=<model> [OVERWRITE=1]' >&2; exit 1)
	uv run python -m hyde.generate --provider $(PROVIDER) --model $(LLM) \
		$(if $(filter 1,$(OVERWRITE)),--overwrite,)
