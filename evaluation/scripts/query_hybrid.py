#!/usr/bin/env python3
"""Hybrid retrieval: BM25 + dense facet KNN, fused into one ranking.

For every query file in ``evaluation/queries/``:

* the **BM25 branch** posts the query JSON (minus metadata fields) to the
  ``/select`` handler of the BM25 core, which ``evaluate.sh`` has configured
  with ``solr/conf/advanced-system.json``;
* the **dense branch** encodes the query once, runs one KNN per facet vector
  against the semantic core, and fuses the facet lists;
* the two ranked lists are combined with RRF, a normalised weighted sum, or
  CombMNZ.

The output is TREC run format (``qid Q0 docid rank score run_id``), so the
existing ``trec_eval`` step works unchanged.
"""

import argparse
import json
import sys
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parents[2]
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

import requests

from semantic.models import FACETS, SOLR_FIELDS, encode, get_spec, load_model
from semantic.query_embedding import check_core, fuse, parse_weights, search_facet


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="Run the evaluation queries as a BM25 + dense hybrid.",
    )
    parser.add_argument("--queries", type=Path, required=True)
    parser.add_argument(
        "--uri",
        default="http://localhost:8983/solr",
        help="Solr base URL, with or without the trailing /solr",
    )
    parser.add_argument("--core", help="dense core (default: cards_<model>)")
    parser.add_argument(
        "--bm25-core",
        default="cards",
        help="BM25 core, with the advanced system applied (default: cards)",
    )
    parser.add_argument("--model", default="minilm", help="model key from the registry")
    parser.add_argument(
        "--query-field",
        default="query",
        help=(
            "JSON field to embed as the query text (default: query). "
            "Use information_need to embed the longer information-need description."
        ),
    )
    parser.add_argument(
        "--fusion",
        choices=("rrf", "weighted", "combmnz"),
        default="rrf",
        help="BM25/dense fusion: rrf (default), weighted or combmnz",
    )
    parser.add_argument(
        "--alpha",
        type=float,
        default=0.5,
        help="BM25 weight for weighted fusion, dense gets 1-alpha (default: 0.5)",
    )
    parser.add_argument("--rrf-k", type=int, default=60, help="RRF constant (default: 60)")
    parser.add_argument(
        "--facet-fusion",
        choices=("max", "rrf", "weighted"),
        default="max",
        help="how the dense facet lists are combined (default: max)",
    )
    parser.add_argument("--weights", help="facet weights for --facet-fusion weighted")
    parser.add_argument(
        "--candidates",
        type=int,
        default=100,
        help="documents retrieved per branch before hybrid fusion (default: 100)",
    )
    parser.add_argument("--run-id", help="TREC run id (default: hybrid_<model>_<fusion>)")
    parser.add_argument("--device", help="torch device (default: auto)")
    return parser.parse_args()


def solr_base(uri: str) -> str:
    """Accept both ``http://host:8983`` and ``http://host:8983/solr``."""
    base = uri.rstrip("/")
    return base[: -len("/solr")] if base.endswith("/solr") else base


def bm25_search(
    session: requests.Session,
    base: str,
    core: str,
    request: dict,
    depth: int,
) -> list[tuple[str, float]]:
    """Run the query JSON on the BM25 core and return (doc id, score) in order."""
    payload = dict(request)
    # Metadata for the dense side; Solr rejects it as an unknown parameter.
    payload.pop("information_need", None)
    # The ranking depth must match the dense branch for a fair fusion.
    payload["fields"] = "id,score"
    payload["limit"] = depth

    response = session.post(f"{base}/solr/{core}/select", json=payload, timeout=60)
    if response.status_code != 200:
        detail = response.text.strip()
        try:
            detail = response.json().get("error", {}).get("msg", detail)
        except ValueError:
            pass
        raise SystemExit(
            f"Solr returned {response.status_code} on BM25 core {core!r}: {detail}"
        )
    documents = response.json().get("response", {}).get("docs", [])
    return [(doc["id"], float(doc.get("score", 0.0))) for doc in documents]


def rank_list(items: list[tuple[str, float]]) -> list[tuple[str, float]]:
    """Deduplicate a ranked list, keeping the best score per document."""
    best: dict[str, float] = {}
    order: list[str] = []
    for doc_id, score in items:
        if doc_id not in best:
            order.append(doc_id)
            best[doc_id] = score
        else:
            best[doc_id] = max(best[doc_id], score)
    return [(doc_id, best[doc_id]) for doc_id in order]


def min_max(scores: list[float]) -> list[float]:
    if not scores:
        return []
    low, high = min(scores), max(scores)
    if high == low:
        return [1.0 for _ in scores]
    return [(score - low) / (high - low) for score in scores]


def fuse_branches(
    branches: dict[str, list[tuple[str, float]]],
    method: str,
    *,
    alpha: float = 0.5,
    rrf_k: int = 60,
) -> list[tuple[str, float]]:
    """Combine ranked lists from several retrievers into one ranking."""
    branches = {name: rank_list(items) for name, items in branches.items()}
    scores: dict[str, float] = {}

    if method == "rrf":
        for ranking in branches.values():
            for rank, (doc_id, _) in enumerate(ranking, start=1):
                scores[doc_id] = scores.get(doc_id, 0.0) + 1.0 / (rrf_k + rank)
    elif method == "weighted":
        for name, ranking in branches.items():
            weight = alpha if name == "bm25" else 1.0 - alpha
            for doc_id, value in zip(
                (doc_id for doc_id, _ in ranking),
                min_max([score for _, score in ranking]),
                strict=True,
            ):
                scores[doc_id] = scores.get(doc_id, 0.0) + weight * value
    elif method == "combmnz":
        counts: dict[str, int] = {}
        for ranking in branches.values():
            for doc_id, value in zip(
                (doc_id for doc_id, _ in ranking),
                min_max([score for _, score in ranking]),
                strict=True,
            ):
                scores[doc_id] = scores.get(doc_id, 0.0) + value
                counts[doc_id] = counts.get(doc_id, 0) + 1
        scores = {doc_id: score * counts[doc_id] for doc_id, score in scores.items()}
    else:
        raise SystemExit(f"Unknown fusion method {method!r}.")

    return sorted(scores.items(), key=lambda item: (-item[1], item[0]))


def main() -> None:
    args = parse_args()
    spec = get_spec(args.model)
    dense_core = args.core or spec.core
    base = solr_base(args.uri)
    run_id = args.run_id or f"hybrid_{spec.key}_{args.fusion}"
    weights = parse_weights(args.weights)

    query_files = sorted(args.queries.glob("*.json"))
    if not query_files:
        raise SystemExit(f"No query JSON files found in {args.queries}")

    check_core(base, dense_core, spec.key)
    check_core(base, args.bm25_core, spec.key)

    model = load_model(spec.key, device=args.device)
    session = requests.Session()

    print(
        f"model {spec.key} | bm25 {args.bm25_core} | dense {dense_core} | "
        f"hybrid fusion {args.fusion} | facets {', '.join(FACETS)}",
        file=sys.stderr,
    )

    for query_file in query_files:
        try:
            query_id = int(query_file.stem)
        except ValueError as error:
            raise SystemExit(f"Query filename must be numeric: {query_file}") from error

        try:
            request = json.loads(query_file.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError) as error:
            raise SystemExit(f"Could not read {query_file}: {error}") from error

        text = request.get(args.query_field) or request.get("query")
        if not text:
            raise SystemExit(f"{query_file} has neither {args.query_field!r} nor 'query'.")
        limit = int(request.get("limit", 50))
        depth = max(args.candidates, limit)

        bm25 = bm25_search(session, base, args.bm25_core, request, depth)

        vector = encode(
            model, spec, [text], kind="query", show_progress_bar=False
        )[0]
        per_facet = {
            facet: search_facet(
                session, base, dense_core, SOLR_FIELDS[facet], vector, depth
            )
            for facet in FACETS
        }
        dense_hits = fuse(per_facet, args.facet_fusion, weights, depth)
        dense = [(hit.doc_id, hit.score) for hit in dense_hits]

        fused = fuse_branches(
            {"bm25": bm25, "dense": dense},
            args.fusion,
            alpha=args.alpha,
            rrf_k=args.rrf_k,
        )[:limit]

        print(f"  {query_id}: {len(bm25)} bm25 + {len(dense)} dense -> {len(fused)}", file=sys.stderr)
        for rank, (doc_id, score) in enumerate(fused, start=1):
            print(f"{query_id} Q0 {doc_id} {rank} {score:.6f} {run_id}")


if __name__ == "__main__":
    main()
