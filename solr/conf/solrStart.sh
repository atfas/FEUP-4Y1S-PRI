#!/usr/bin/env bash

set -Eeuo pipefail

CONTAINER_NAME="${SOLR_CONTAINER:-cards_solr}"
CORE_NAME="${SOLR_CORE:-cards}"
SOLR_IMAGE="solr:10"
SOLR_PORT="${SOLR_PORT:-8983}"
SOLR_URL="http://localhost:${SOLR_PORT}"

PROJECT_ROOT="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")/../.." && pwd)"
SOLR_DATA_DIR="${PROJECT_ROOT}/data/_solr"
DATA_FILE="${DATA_FILE:-${SOLR_DATA_DIR}/databank.json}"
SCHEMA_FILE="${SCHEMA_FILE:-${SOLR_DATA_DIR}/databank_schema.json}"
EXTRA_SCHEMA_FILE="${EXTRA_SCHEMA_FILE:-}"

if [[ ! -f "${DATA_FILE}" ]]; then
    printf 'Missing data file %s. Run "make flatten" first.\n' "${DATA_FILE}" >&2
    exit 1
fi

if [[ ! -f "${SCHEMA_FILE}" ]]; then
    printf 'Missing schema file %s. Run "make schema-flatten" first.\n' "${SCHEMA_FILE}" >&2
    exit 1
fi

if [[ -n "${EXTRA_SCHEMA_FILE}" && ! -f "${EXTRA_SCHEMA_FILE}" ]]; then
    printf 'Missing extra schema file %s.\n' "${EXTRA_SCHEMA_FILE}" >&2
    exit 1
fi

# `solr post` reads the file from inside the container, which only mounts
# data/_solr. Keep generated collections in that directory.
if [[ "${DATA_FILE}" != "${SOLR_DATA_DIR}/"* ]]; then
    printf 'Data file %s must live under %s (the directory mounted into the container).\n' \
        "${DATA_FILE}" "${SOLR_DATA_DIR}" >&2
    exit 1
fi

wait_for_server() {
    local attempt
    printf 'Waiting for Solr on %s...\n' "${SOLR_URL}"
    for attempt in $(seq 1 60); do
        if curl --fail --silent --show-error \
            "${SOLR_URL}/solr/admin/info/system?wt=json" >/dev/null 2>&1; then
            return 0
        fi
        sleep 2
    done
    printf 'Solr did not become available at %s.\n' "${SOLR_URL}" >&2
    exit 1
}

wait_for_core() {
    local attempt
    for attempt in $(seq 1 60); do
        if curl --fail --silent --show-error \
            "${SOLR_URL}/solr/${CORE_NAME}/admin/ping" >/dev/null 2>&1; then
            return 0
        fi
        sleep 2
    done
    printf 'Core "%s" did not become available.\n' "${CORE_NAME}" >&2
    exit 1
}

if docker container inspect "${CONTAINER_NAME}" >/dev/null 2>&1 &&
    [[ "$(docker inspect --format '{{.State.Status}}' "${CONTAINER_NAME}")" == "created" ]]; then
    docker rm "${CONTAINER_NAME}" >/dev/null
fi

port_owner="$(
    docker ps --filter "publish=${SOLR_PORT}" --format '{{.Names}}' |
        grep -v "^${CONTAINER_NAME}$" |
        head -n 1 || true
)"
if [[ -n "${port_owner}" ]]; then
    printf 'Port %s is already used by container "%s". Stop it or run with another port, for example SOLR_PORT=8984 %s.\n' \
        "${SOLR_PORT}" "${port_owner}" "$0" >&2
    exit 1
fi

if ! docker container inspect "${CONTAINER_NAME}" >/dev/null 2>&1; then
    docker run \
        --name "${CONTAINER_NAME}" \
        --publish "${SOLR_PORT}:8983" \
        --volume "${SOLR_DATA_DIR}:/data/_solr:ro" \
        --detach \
        "${SOLR_IMAGE}" \
        solr-precreate "${CORE_NAME}"
elif [[ "$(docker inspect --format '{{.State.Running}}' "${CONTAINER_NAME}")" != "true" ]]; then
    docker start "${CONTAINER_NAME}" >/dev/null
fi

wait_for_server

# Recreate the core so rerunning this script produces the same index and schema.
docker exec "${CONTAINER_NAME}" solr delete -c "${CORE_NAME}" >/dev/null 2>&1 || true
docker exec "${CONTAINER_NAME}" solr create -c "${CORE_NAME}" >/dev/null

wait_for_core

printf 'Applying schema...\n'
curl --fail --silent --show-error \
    --request POST \
    --header 'Content-Type: application/json' \
    --data-binary "@${SCHEMA_FILE}" \
    "${SOLR_URL}/solr/${CORE_NAME}/schema"

if [[ -n "${EXTRA_SCHEMA_FILE}" ]]; then
    printf 'Applying extra schema from %s...\n' "$(basename -- "${EXTRA_SCHEMA_FILE}")"
    curl --fail --silent --show-error \
        --request POST \
        --header 'Content-Type: application/json' \
        --data-binary "@${EXTRA_SCHEMA_FILE}" \
        "${SOLR_URL}/solr/${CORE_NAME}/schema"
fi

printf 'Indexing %s...\n' "$(basename -- "${DATA_FILE}")"
docker exec "${CONTAINER_NAME}" solr post \
    -c "${CORE_NAME}" \
    "/data/_solr/$(basename -- "${DATA_FILE}")"

printf 'Solr is ready at %s/solr/%s\n' "${SOLR_URL}" "${CORE_NAME}"
