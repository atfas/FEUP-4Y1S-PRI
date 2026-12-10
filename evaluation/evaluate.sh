#!/usr/bin/env bash

set -Eeuo pipefail

PROJECT_ROOT="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")/.." && pwd)"
EVALUATION_DIR="${PROJECT_ROOT}/evaluation"
QUERIES_DIR="${EVALUATION_DIR}/queries"
QRELS_DIR="${EVALUATION_DIR}/qrels"
TREC_EVAL_BIN="${TREC_EVAL_BIN:-${EVALUATION_DIR}/trec_eval/trec_eval}"
SOLR_PORT="${SOLR_PORT:-8983}"
SOLR_URI="${SOLR_URI:-http://localhost:${SOLR_PORT}/solr}"
SYSTEM="${SYSTEM:-}"
MODEL="${MODEL:-minilm}"
CLIP_CORE="${CLIP_CORE:-cards_clip}"
FUSION="${FUSION:-rrf}"
IMAGE_WEIGHT="${IMAGE_WEIGHT:-0.5}"
PRINT_AGG="${PRINT_AGG:-max}"

case "${SYSTEM}" in
    default|advanced)
        SOLR_CORE="${SOLR_CORE:-cards}"
        OUTPUT_DIR="${EVALUATION_DIR}/output/${SYSTEM}"
        SYSTEM_CONFIG="${PROJECT_ROOT}/solr/conf/${SYSTEM}-system.json"
        ;;
    semantic)
        SOLR_CORE="${SOLR_CORE:-cards_${MODEL}}"
        OUTPUT_DIR="${EVALUATION_DIR}/output/semantic_${MODEL}"
        SYSTEM_CONFIG=""
        ;;
    clip)
        SOLR_CORE="${CLIP_CORE}"
        OUTPUT_DIR="${EVALUATION_DIR}/output/clip"
        SYSTEM_CONFIG=""
        ;;
    multimodal)
        SOLR_CORE="${SOLR_CORE:-cards_${MODEL}}"
        OUTPUT_DIR="${EVALUATION_DIR}/output/multimodal_${MODEL}"
        SYSTEM_CONFIG=""
        ;;
    *)
        printf 'Set SYSTEM to default, advanced, semantic, clip, or multimodal.\n' >&2
        exit 1
        ;;
esac

if [[ ! -x "${TREC_EVAL_BIN}" ]]; then
    printf 'trec_eval was not found at %s. Clone and build it as described in evaluation/README.md.\n' \
        "${TREC_EVAL_BIN}" >&2
    exit 1
fi

if [[ "${SYSTEM}" == "default" || "${SYSTEM}" == "advanced" ]]; then
    printf 'Selecting %s search system on %s/%s...\n' "${SYSTEM}" "${SOLR_URI%/}" "${SOLR_CORE}" >&2
    curl --fail --silent --show-error \
        --request POST \
        --header 'Content-Type: application/json' \
        --data-binary "@${SYSTEM_CONFIG}" \
        "${SOLR_URI%/}/${SOLR_CORE}/config" >/dev/null

    curl --fail --silent --show-error \
        "${SOLR_URI%/}/${SOLR_CORE}/config/requestHandler" |
        python3 -c '
import json
import sys
from pathlib import Path

expected = json.loads(Path(sys.argv[1]).read_text(encoding="utf-8"))["update-requesthandler"]
actual = json.load(sys.stdin)["config"]["requestHandler"]["/select"]
if actual.get("class") != expected["class"] or actual.get("defaults") != expected["defaults"]:
    raise SystemExit(f"Failed to activate SYSTEM={sys.argv[2]}: Solr /select configuration does not match.")
' "${SYSTEM_CONFIG}" "${SYSTEM}"
elif [[ "${SYSTEM}" == "semantic" ]]; then
    printf 'Running semantic queries with model %s on %s/%s...\n' \
        "${MODEL}" "${SOLR_URI%/}" "${SOLR_CORE}" >&2
elif [[ "${SYSTEM}" == "clip" ]]; then
    printf 'Running CLIP image queries on %s/%s...\n' \
        "${SOLR_URI%/}" "${CLIP_CORE}" >&2
else
    printf 'Running multimodal queries (CLIP %s + %s %s, fusion=%s, img_w=%s)...\n' \
        "${CLIP_CORE}" "${MODEL}" "${SOLR_CORE}" "${FUSION}" "${IMAGE_WEIGHT}" >&2
fi

mkdir -p "${OUTPUT_DIR}"

uv run python "${EVALUATION_DIR}/scripts/qrels2trec.py" \
    --qrels "${QRELS_DIR}" > "${OUTPUT_DIR}/qrels.trec"

if [[ "${SYSTEM}" == "semantic" ]]; then
    uv run python "${EVALUATION_DIR}/scripts/query_semantic.py" \
        --queries "${QUERIES_DIR}" \
        --uri "${SOLR_URI}" \
        --core "${SOLR_CORE}" \
        --model "${MODEL}" \
        > "${OUTPUT_DIR}/results.trec"
elif [[ "${SYSTEM}" == "clip" ]]; then
    uv run python "${EVALUATION_DIR}/scripts/query_clip.py" \
        --queries "${QUERIES_DIR}" \
        --uri "${SOLR_URI}" \
        --clip-core "${CLIP_CORE}" \
        --print-agg "${PRINT_AGG}" \
        --explain-out "${OUTPUT_DIR}/explain.json" \
        > "${OUTPUT_DIR}/results.trec"
elif [[ "${SYSTEM}" == "multimodal" ]]; then
    uv run python "${EVALUATION_DIR}/scripts/query_clip.py" \
        --queries "${QUERIES_DIR}" \
        --uri "${SOLR_URI}" \
        --clip-core "${CLIP_CORE}" \
        --text-model "${MODEL}" \
        --text-core "${SOLR_CORE}" \
        --fusion "${FUSION}" \
        --image-weight "${IMAGE_WEIGHT}" \
        --print-agg "${PRINT_AGG}" \
        --explain-out "${OUTPUT_DIR}/explain.json" \
        > "${OUTPUT_DIR}/results.trec"
else
    uv run python "${EVALUATION_DIR}/scripts/query_solr.py" \
        --queries "${QUERIES_DIR}" \
        --uri "${SOLR_URI}" \
        --collection "${SOLR_CORE}" \
    | uv run python "${EVALUATION_DIR}/scripts/solr2trec.py" \
        > "${OUTPUT_DIR}/results.trec"
fi

"${TREC_EVAL_BIN}" \
    -q \
    -c \
    -m all_trec \
    "${OUTPUT_DIR}/qrels.trec" \
    "${OUTPUT_DIR}/results.trec" \
    | tee "${OUTPUT_DIR}/metrics.txt"
