"""Query-time encoding and facet fusion for the semantic Solr cores.

Encodes a query with the same model used for the documents, asks Solr for the
nearest neighbours of each facet vector (``{!knn}``), and fuses the per-facet
lists into one ranked result set.

Examples::

    uv run python -m semantic.query_embedding --model minilm --query "discard pile"
    uv run python -m semantic.query_embedding --model minilm \
        --query "Pokémon that live in the ocean" --facets species
    uv run python -m semantic.query_embedding --model minilm \
        --query "realistic illustration style" --facets artist --json
"""
from __future__ import annotations

import argparse
import json
import os
import sys
from dataclasses import dataclass

import numpy as np
import requests

from semantic.models import FACETS, SOLR_FIELDS, encode, get_spec, load_model

DEFAULT_WEIGHTS = {"gameplay": 0.6, "species": 0.2, "artist": 0.2}
RRF_K = 60


@dataclass
class Hit:
    """One fused result."""

    doc_id: str
    title: str
    score: float
    facets: list[str]


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="Query a semantic Solr core with facet KNN and fuse the results.",
    )
    parser.add_argument("--model", default="minilm", help="model key from the registry")
    parser.add_argument("--core", help="Solr core (default: cards_<model>)")
    parser.add_argument("--query", required=True, help="natural-language query")
    parser.add_argument(
        "--facets",
        default=",".join(FACETS),
        help=f"comma-separated facets to search (default: {','.join(FACETS)})",
    )
    parser.add_argument(
        "--fusion",
        choices=("max", "rrf", "weighted"),
        default="max",
        help="how to combine the per-facet rankings (default: max)",
    )
    parser.add_argument(
        "--weights",
        help="weighted-fusion weights, e.g. gameplay=0.6,species=0.2,artist=0.2",
    )
    parser.add_argument("--top-k", type=int, default=10, help="final results (default: 10)")
    parser.add_argument(
        "--candidates",
        type=int,
        default=100,
        help="neighbours fetched per facet before fusion (default: 100)",
    )
    parser.add_argument(
        "--solr-url",
        default=os.environ.get("SOLR_URL", "http://localhost:8983"),
        help="Solr base URL (default: $SOLR_URL or http://localhost:8983)",
    )
    parser.add_argument("--device", help="torch device (default: auto)")
    parser.add_argument("--json", action="store_true", help="print machine-readable JSON")
    return parser.parse_args()


def parse_weights(raw: str | None) -> dict[str, float]:
    if not raw:
        return dict(DEFAULT_WEIGHTS)
    weights: dict[str, float] = {}
    for part in raw.split(","):
        key, _, value = part.partition("=")
        key = key.strip()
        if key not in FACETS:
            raise SystemExit(f"Unknown facet {key!r} in --weights; choose from {FACETS}.")
        try:
            weights[key] = float(value)
        except ValueError:
            raise SystemExit(f"Invalid weight {value!r} for facet {key!r}.") from None
    return weights


def knn_query(vector: np.ndarray, top_k: int) -> str:
    values = ",".join(f"{value:.6f}" for value in vector)
    return f"{{!knn f=__FIELD__ topK={top_k}}}[{values}]"


def search_facet(
    session: requests.Session,
    solr_url: str,
    core: str,
    field: str,
    vector: np.ndarray,
    top_k: int,
) -> list[dict]:
    payload = {
        "q": knn_query(vector, top_k).replace("__FIELD__", field),
        "fl": "id,title,score",
        "rows": top_k,
        "wt": "json",
    }
    response = session.post(
        f"{solr_url}/solr/{core}/select",
        data=payload,
        headers={"Content-Type": "application/x-www-form-urlencoded"},
        timeout=30,
    )
    response.raise_for_status()
    return response.json().get("response", {}).get("docs", [])


def fuse(
    per_facet: dict[str, list[dict]],
    method: str,
    weights: dict[str, float],
    top_k: int,
) -> list[Hit]:
    """Combine per-facet result lists into one ranking."""
    scores: dict[str, float] = {}
    titles: dict[str, str] = {}
    facets: dict[str, set[str]] = {}

    for facet, docs in per_facet.items():
        for rank, doc in enumerate(docs, start=1):
            doc_id = doc["id"]
            titles.setdefault(doc_id, doc.get("title", ""))
            facets.setdefault(doc_id, set()).add(facet)

            if method == "rrf":
                contribution = 1.0 / (RRF_K + rank)
            elif method == "weighted":
                contribution = weights.get(facet, 0.0) * float(doc.get("score", 0.0))
            else:  # max
                contribution = float(doc.get("score", 0.0))

            if method == "max":
                scores[doc_id] = max(scores.get(doc_id, float("-inf")), contribution)
            else:
                scores[doc_id] = scores.get(doc_id, 0.0) + contribution

    ranked = sorted(scores.items(), key=lambda item: item[1], reverse=True)[:top_k]
    return [
        Hit(doc_id, titles[doc_id], score, sorted(facets[doc_id]))
        for doc_id, score in ranked
    ]


def main() -> None:
    args = parse_args()
    spec = get_spec(args.model)
    core = args.core or spec.core
    facets = tuple(part.strip() for part in args.facets.split(",") if part.strip())
    unknown = set(facets) - set(FACETS)
    if unknown:
        raise SystemExit(f"Unknown facets {sorted(unknown)}; choose from {FACETS}.")
    weights = parse_weights(args.weights)

    model = load_model(spec.key, device=args.device)
    vectors = {
        facet: encode(
            model,
            spec,
            [args.query],
            kind="query",
            show_progress_bar=False,
        )[0]
        for facet in facets
    }

    session = requests.Session()
    per_facet: dict[str, list[dict]] = {}
    for facet in facets:
        per_facet[facet] = search_facet(
            session,
            args.solr_url,
            core,
            SOLR_FIELDS[facet],
            vectors[facet],
            args.candidates,
        )

    hits = fuse(per_facet, args.fusion, weights, args.top_k)

    if args.json:
        json.dump(
            [
                {
                    "id": hit.doc_id,
                    "title": hit.title,
                    "score": round(hit.score, 6),
                    "facets": hit.facets,
                }
                for hit in hits
            ],
            sys.stdout,
            ensure_ascii=False,
            indent=2,
        )
        sys.stdout.write("\n")
        return

    print(
        f"model {spec.key} | core {core} | fusion {args.fusion} | "
        f"facets {', '.join(facets)}",
        file=sys.stderr,
    )
    if not hits:
        print("No results found.")
        return
    for rank, hit in enumerate(hits, start=1):
        print(f"{rank:2d}. {hit.score:.4f}  {hit.title or hit.doc_id}  [{', '.join(hit.facets)}]")


if __name__ == "__main__":
    main()
