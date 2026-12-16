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
ADDON="${ADDON:-none}"
ADDON_SUFFIX=""
[[ "${ADDON}" != "none" ]] && ADDON_SUFFIX="_${ADDON}"
# HYDE_BM25=append on hybrid also sends the generated text to BM25; keep it apart.
if [[ "${ADDON}" == "hyde" && "${SYSTEM}" == "hybrid" && "${HYDE_BM25:-}" == "append" ]]; then
    ADDON_SUFFIX="${ADDON_SUFFIX}_append"
fi

case "${SYSTEM}" in
    default|advanced)
        SOLR_CORE="${SOLR_CORE:-cards}"
        OUTPUT_DIR="${EVALUATION_DIR}/output/${SYSTEM}${ADDON_SUFFIX}"
        SYSTEM_CONFIG="${PROJECT_ROOT}/solr/conf/${SYSTEM}-system.json"
        ;;
    semantic)
        SOLR_CORE="${SOLR_CORE:-cards_${MODEL}}"
        OUTPUT_DIR="${EVALUATION_DIR}/output/semantic_${MODEL}${ADDON_SUFFIX}"
        SYSTEM_CONFIG=""
        ;;
    hybrid)
        # BM25 branch uses the advanced system on the base core; the dense
        # branch reads the model's vector core.
        SOLR_CORE="${SOLR_CORE:-cards}"
        OUTPUT_DIR="${EVALUATION_DIR}/output/hybrid_${MODEL}_${HYBRID_FUSION:-rrf}${ADDON_SUFFIX}"
        SYSTEM_CONFIG="${PROJECT_ROOT}/solr/conf/advanced-system.json"
        ;;
    *)
        printf 'Set SYSTEM to default, advanced, semantic or hybrid.\n' >&2
        exit 1
        ;;
esac

if [[ ! -x "${TREC_EVAL_BIN}" ]]; then
    printf 'trec_eval was not found at %s. Clone and build it as described in evaluation/README.md.\n' \
        "${TREC_EVAL_BIN}" >&2
    exit 1
fi

if ! curl --silent --show-error --output /dev/null \
    "${SOLR_URI%/}/admin/info/system?wt=json" 2>/dev/null; then
    printf 'Solr is not reachable at %s.\n' "${SOLR_URI%/}" >&2
    if [[ "${SYSTEM}" == "semantic" ]]; then
        printf 'Start it and index the model with: make semantic-start MODEL=%s\n' "${MODEL}" >&2
    else
        printf 'Start it with: ./solr/conf/solrStart.sh\n' >&2
    fi
    exit 1
fi

core_status="$(
    curl --silent --show-error --output /dev/null --write-out '%{http_code}' \
        "${SOLR_URI%/}/admin/cores?action=STATUS&core=${SOLR_CORE}&wt=json" 2>/dev/null
)" || core_status="000"

if [[ "${core_status}" != "200" ]]; then
    printf 'Solr core "%s" does not exist on %s.\n' "${SOLR_CORE}" "${SOLR_URI%/}" >&2
    if [[ "${SYSTEM}" == "semantic" ]]; then
        printf 'Build and index it with: make embed MODEL=%s && make semantic-start MODEL=%s\n' \
            "${MODEL}" "${MODEL}" >&2
    else
        printf 'Create and index it with: ./solr/conf/solrStart.sh\n' >&2
    fi
    exit 1
fi

if [[ "${SYSTEM}" != "semantic" && "${SYSTEM}" != "hyde" ]]; then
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
else
    printf 'Running semantic queries with model %s on %s/%s...\n' \
        "${MODEL}" "${SOLR_URI%/}" "${SOLR_CORE}" >&2
fi

mkdir -p "${OUTPUT_DIR}"

uv run python "${EVALUATION_DIR}/scripts/qrels2trec.py" \
    --qrels "${QRELS_DIR}" > "${OUTPUT_DIR}/qrels.trec"

uv run python "${EVALUATION_DIR}/scripts/query.py" \
    --queries "${QUERIES_DIR}" \
    --uri "${SOLR_URI}" \
    --system "${SYSTEM}" \
    --addon "${ADDON}" \
    --bm25-core "${SOLR_CORE}" \
    --core "cards_${MODEL}" \
    --model "${MODEL}" \
    --strategy "${STRATEGY:-fused}" \
    --fusion "${FACET_FUSION:-max}" \
    --hybrid-fusion "${HYBRID_FUSION:-rrf}" \
    --alpha "${HYBRID_ALPHA:-0.5}" \
    --rrf-k "${HYBRID_RRF_K:-60}" \
    --candidates "${HYBRID_CANDIDATES:-100}" \
    --hyde-mode "${HYDE_MODE:-mean_q}" \
    ${HYDE_BM25:+--hyde-bm25 "${HYDE_BM25}"} \
    --query-field "${QUERY_FIELD:-query}" \
    > "${OUTPUT_DIR}/results.trec"

"${TREC_EVAL_BIN}" \
    -q \
    -c \
    -m all_trec \
    "${OUTPUT_DIR}/qrels.trec" \
    "${OUTPUT_DIR}/results.trec" \
    | tee "${OUTPUT_DIR}/metrics.txt"
