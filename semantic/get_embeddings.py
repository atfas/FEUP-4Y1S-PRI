"""Offline preprocessing: embed the card collection into Solr dense vectors.

Reads the *flattened* collection from stdin (``data/_solr/databank.json``),
builds one text per facet, embeds each facet with the same model, and writes the
documents back to stdout with ``vec_gameplay`` / ``vec_species`` / ``vec_artist``
added. Optionally writes the matching Solr ``DenseVectorField`` schema.

Examples::

    # smoke test: three documents, schema included
    uv run python -m semantic.get_embeddings --model minilm --limit 3 \
        --schema data/_solr/semantic_schema_minilm.json \
        < data/_solr/databank.json > /tmp/semantic_smoke.json

    # full run
    uv run python -m semantic.get_embeddings --model minilm \
        --schema data/_solr/semantic_schema_minilm.json \
        < data/_solr/databank.json > data/_solr/databank_semantic_minilm.json
"""
from __future__ import annotations

import argparse
import json
import sys
import time
from pathlib import Path

import numpy as np

from semantic.models import (
    FACETS,
    MEAN_FIELD,
    SOLR_FIELDS,
    encode,
    get_spec,
    load_model,
    schema_payload,
)
from semantic.text import build_facet_text


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="Embed a flattened card collection into per-facet Solr vectors.",
    )
    parser.add_argument("--model", default="minilm", help="model key from the registry")
    parser.add_argument(
        "--input",
        type=Path,
        help="flattened collection JSON (default: stdin)",
    )
    parser.add_argument(
        "--output",
        type=Path,
        help="destination JSON (default: stdout)",
    )
    parser.add_argument(
        "--schema",
        type=Path,
        help="write the Solr Schema API payload for this model to this path",
    )
    parser.add_argument(
        "--schema-only",
        action="store_true",
        help="write the schema and exit without encoding",
    )
    parser.add_argument(
        "--no-store",
        action="store_true",
        help="mark vector fields as stored=false (smaller index, no dashboard view)",
    )
    parser.add_argument(
        "--limit",
        type=int,
        help="embed only the first N documents (smoke test)",
    )
    parser.add_argument(
        "--batch-size",
        type=int,
        help="override the registry batch size",
    )
    parser.add_argument(
        "--device",
        help="torch device, e.g. cuda, cpu (default: auto)",
    )
    parser.add_argument(
        "--facets",
        default=",".join(FACETS),
        help=f"comma-separated facets to embed (default: {','.join(FACETS)})",
    )
    return parser.parse_args()


def load_documents(path: Path | None) -> list[dict]:
    stream = path.open(encoding="utf-8") if path else sys.stdin
    with stream:
        documents = json.load(stream)
    if not isinstance(documents, list):
        raise SystemExit("Input must be a JSON array of card documents.")
    return documents


def embed_facet(model, spec, texts: list[str], batch_size: int | None):
    """Embed the non-empty texts of one facet and return an index -> vector map."""
    positions = [i for i, text in enumerate(texts) if text]
    if not positions:
        return {}

    vectors = encode(
        model,
        spec,
        [texts[i] for i in positions],
        kind="document",
        batch_size=batch_size,
    )
    if vectors.shape[1] != spec.dim:
        raise SystemExit(
            f"Model {spec.hf_id} produced {vectors.shape[1]}-dim vectors, "
            f"but the registry says {spec.dim}. Fix the registry before indexing."
        )
    # Six decimals is far below the noise floor of these models and keeps the
    # generated JSON (and the POST body) noticeably smaller.
    vectors = np.round(vectors, 6)
    return dict(zip(positions, vectors.tolist(), strict=True))


def add_mean_vectors(documents: list[dict]) -> None:
    """Add ``vec_mean``: the renormalised mean of a document's facet vectors.

    Only facets that produced a vector participate, so Trainer/Energy cards are
    the mean of their gameplay and artist vectors. Documents without any facet
    vector get no mean field, matching how empty facets are skipped.
    """
    for document in documents:
        vectors = [document[field] for field in SOLR_FIELDS.values() if field in document]
        if not vectors:
            continue
        mean = np.mean(np.asarray(vectors, dtype="float32"), axis=0)
        norm = float(np.linalg.norm(mean))
        if norm == 0.0:
            continue
        document[MEAN_FIELD] = np.round(mean / norm, 6).tolist()


def write_json(payload, path: Path | None) -> None:
    stream = path.open("w", encoding="utf-8") if path else sys.stdout
    with stream:
        json.dump(payload, stream, ensure_ascii=False, separators=(",", ":"))
        stream.write("\n")


def main() -> None:
    args = parse_args()
    spec = get_spec(args.model)
    facets = tuple(part.strip() for part in args.facets.split(",") if part.strip())
    unknown = set(facets) - set(FACETS)
    if unknown:
        raise SystemExit(f"Unknown facets {sorted(unknown)}; choose from {FACETS}.")

    if args.schema:
        write_json(schema_payload(spec, stored=not args.no_store), args.schema)
        print(f"wrote schema -> {args.schema}", file=sys.stderr)
    if args.schema_only:
        return

    documents = load_documents(args.input)
    if args.limit is not None:
        documents = documents[: args.limit]
    if not documents:
        raise SystemExit("No documents to embed.")

    print(
        f"model {spec.key} ({spec.hf_id}, {spec.dim}d) | "
        f"{len(documents)} documents | facets {', '.join(facets)}",
        file=sys.stderr,
    )

    started = time.perf_counter()
    model = load_model(spec.key, device=args.device)

    for facet in facets:
        texts = [
            build_facet_text(doc, facet, spec.caps[facet]) for doc in documents
        ]
        vectors = embed_facet(model, spec, texts, args.batch_size)
        field = SOLR_FIELDS[facet]
        for index, vector in vectors.items():
            documents[index][field] = vector
        print(
            f"  {facet}: {len(vectors)}/{len(documents)} vectors -> {field}",
            file=sys.stderr,
        )

    add_mean_vectors(documents)
    filled = sum(1 for document in documents if MEAN_FIELD in document)
    print(
        f"  mean: {filled}/{len(documents)} vectors -> {MEAN_FIELD}",
        file=sys.stderr,
    )

    write_json(documents, args.output)
    elapsed = time.perf_counter() - started
    print(
        f"done in {elapsed:.1f}s -> {args.output or 'stdout'}",
        file=sys.stderr,
    )


if __name__ == "__main__":
    main()
