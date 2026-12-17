.PHONY: all pipeline eda exploratory flatten evaluate post-eval report clean embed semantic-start semantic-query clip-download clip-embed clip-preview-crops clip-start clip-query
export SYSTEM
export MODEL
export FUSION
export IMAGE_WEIGHT
export PRINT_AGG

# Semantic search model (see semantic/models.py): minilm | gemma1 | gemma2
MODEL ?= minilm
SEMANTIC_DATA = data/_solr/databank_semantic_$(MODEL).json
SEMANTIC_SCHEMA = data/_solr/semantic_schema_$(MODEL).json
SEMANTIC_CORE = cards_$(MODEL)

# CLIP image retrieval (see image_retrieval/README.md)
CLIP_DATA = data/_solr/databank_clip.json
CLIP_SCHEMA = data/_solr/clip_schema.json
CLIP_CORE = cards_clip
PRINTS ?= first
PRINT_MODE ?= avg
PRINT_AGG ?= max
PREPROCESS ?= full
DELAY ?= 1.0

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
EVAL_OUTPUT = evaluation/output/semantic_$(MODEL)
else ifeq ($(SYSTEM),multimodal)
EVAL_OUTPUT = evaluation/output/multimodal_$(MODEL)
else
EVAL_OUTPUT = evaluation/output/$(SYSTEM)
endif

post-eval:
	@if [ -z "$(SYSTEM)" ]; then \
		echo "Error: SYSTEM is required. Usage: make post-eval SYSTEM=default QUERY=0001" >&2; \
		exit 1; \
	fi
	@$(MAKE) evaluate
	@if [ -z "$(QUERY)" ]; then \
		echo "Error: QUERY argument is missing. Usage: make post-eval SYSTEM=default QUERY=0001" >&2; \
		exit 1; \
	fi
	@if [ "$(SYNC_QRELS)" = "1" ]; then \
		python3 evaluation/scripts/update_qrels.py \
			--results "$(EVAL_OUTPUT)/results.trec" --query "$(QUERY)"; \
	else \
		echo "Skipping qrels sync (set SYNC_QRELS=1 to pool unjudged results into evaluation/qrels/)."; \
	fi
	python3 evaluation/scripts/export_card.py --query "$(QUERY)" --out-dir "$(EVAL_OUTPUT)/cards"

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
	SOLR_CORE="$(SEMANTIC_CORE)" \
	DATA_FILE="$(CURDIR)/$(SEMANTIC_DATA)" \
	EXTRA_SCHEMA_FILE="$(CURDIR)/$(SEMANTIC_SCHEMA)" \
	./solr/conf/solrStart.sh

# Query a semantic core: make semantic-query MODEL=minilm Q="discard pile"
# Optional: FACETS=gameplay,species FUSION=max|rrf|weighted TOP_K=10
semantic-query:
	@test -n "$(Q)" || (echo 'Usage: make semantic-query MODEL=$(MODEL) Q="..."' >&2; exit 1)
	uv run python -m semantic.query_embedding --model $(MODEL) --core $(SEMANTIC_CORE) \
		--query "$(Q)" --top-k $(or $(TOP_K),10) \
		$(if $(FACETS),--facets $(FACETS),) \
		$(if $(FUSION),--fusion $(FUSION),)

# Download card images into data/_images/ (resumable).
# Optional: QRELS_ONLY=1 LIMIT=100 PRINTS=first|all
clip-download:
	@test -f data/_solr/databank.json || (echo 'Run "make flatten" first.' >&2; exit 1)
	uv run python -m image_retrieval.download_images \
		--prints $(PRINTS) \
		--delay $(DELAY) \
		$(if $(QRELS_ONLY),--qrels-only,) \
		$(if $(LIMIT),--limit $(LIMIT),)

# Embed cached card images with CLIP -> data/_solr/databank_clip.json + clip_schema.json
# Optional: QRELS_ONLY=1 LIMIT=100 PRINTS=first|all PRINT_MODE=avg|per_print PREPROCESS=full|pad|art_crop_v1|art_crop SAVE_CROPS=data/_crops
clip-embed:
	@test -f data/_solr/databank.json || (echo 'Run "make flatten" first.' >&2; exit 1)
	uv run python -m image_retrieval.embed_images \
		--prints $(PRINTS) \
		--print-mode $(PRINT_MODE) \
		--preprocess $(PREPROCESS) \
		--schema $(CLIP_SCHEMA) \
		--output $(CLIP_DATA) \
		$(if $(QRELS_ONLY),--qrels-only,) \
		$(if $(LIMIT),--limit $(LIMIT),) \
		$(if $(SAVE_CROPS),--save-crops $(SAVE_CROPS),)

# Fast visual sanity check of art_crop (saves cropped/fullart/landscape samples without loading CLIP)
clip-preview-crops:
	@test -f data/_solr/databank.json || (echo 'Run "make flatten" first.' >&2; exit 1)
	uv run python -m image_retrieval.embed_images \
		--prints $(PRINTS) \
		--preprocess art_crop \
		--save-crops data/_crops_preview \
		--save-crops-limit $(or $(LIMIT),30) \
		--preview-only \
		$(if $(QRELS_ONLY),--qrels-only,)

# Index the CLIP image collection into its own core: cards_clip
clip-start:
	@test -f $(CLIP_DATA) || (echo 'Run "make clip-embed" first.' >&2; exit 1)
	SOLR_CORE="$(CLIP_CORE)" \
	DATA_FILE="$(CURDIR)/$(CLIP_DATA)" \
	EXTRA_SCHEMA_FILE="$(CURDIR)/$(CLIP_SCHEMA)" \
	./solr/conf/solrStart.sh

# Query CLIP (pure image or multimodal with TEXT_MODEL=minilm|gemma1|gemma2)
# Example: make clip-query Q="realistic style" EXPLAIN=1
# Example: make clip-query Q="realistic style" TEXT_MODEL=minilm FUSION=rrf IMAGE_WEIGHT=0.5 EXPLAIN=1
clip-query:
	@test -n "$(Q)$(IMG)" || (echo 'Usage: make clip-query Q="..." (or IMG=path/to/img.jpg)' >&2; exit 1)
	uv run python -m image_retrieval.query_clip \
		--clip-core $(CLIP_CORE) \
		--print-agg $(PRINT_AGG) \
		--top-k $(or $(TOP_K),10) \
		$(if $(Q),--query "$(Q)",) \
		$(if $(IMG),--image "$(IMG)",) \
		$(if $(TEXT_MODEL),--text-model $(TEXT_MODEL),) \
		$(if $(FUSION),--fusion $(FUSION),) \
		$(if $(IMAGE_WEIGHT),--image-weight $(IMAGE_WEIGHT),) \
		$(if $(EXPLAIN),--explain,)

# Needs a LaTeX installation with the acmart class (or upload report/ to Overleaf)
report:
	cd report && latexmk -pdf main.tex

clean:
	cd report && latexmk -C main.tex
