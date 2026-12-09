#!/usr/bin/env python3
"""Run every evaluation query against a semantic Solr core.

Reads ``evaluation/queries/*.json``, encodes each query with the same model used
for the documents, asks Solr for the nearest neighbours of every facet vector,
fuses the per-facet lists, and writes TREC run format to stdout.

This is the semantic counterpart of ``query_solr.py`` + ``solr2trec.py``: it
produces the same ``qid Q0 docid rank score run_id`` lines, so the existing
``trec_eval`` step works unchanged.
"""

import argparse
import json
import sys
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parents[2]
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

import requests

from semantic.models import FACETS, MEAN_FIELD, SOLR_FIELDS, encode, get_spec, load_model
from semantic.query_embedding import (
    check_core,
    fuse,
    parse_weights,
    search_facet,
    search_fields,
)


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="Run the evaluation queries against a semantic Solr core.",
    )
    parser.add_argument("--queries", type=Path, required=True)
    parser.add_argument(
        "--uri",
        default="http://localhost:8983/solr",
        help="Solr base URL, with or without the trailing /solr",
    )
    parser.add_argument("--core", help="Solr core (default: cards_<model>)")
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
        "--strategy",
        choices=("fused", "mean", "solr"),
        default="fused",
        help=(
            "fused: one KNN per facet then fuse (default); "
            "mean: one KNN on vec_mean, the mean of the facet vectors; "
            "solr: one request with the three KNN clauses OR-ed"
        ),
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
    parser.add_argument(
        "--candidates",
        type=int,
        default=100,
        help="neighbours fetched per facet before fusion (default: 100)",
    )
    parser.add_argument("--run-id", help="TREC run id (default: semantic_<model>)")
    parser.add_argument("--device", help="torch device (default: auto)")
    return parser.parse_args()


def solr_base(uri: str) -> str:
    """Accept both ``http://host:8983`` and ``http://host:8983/solr``."""
    base = uri.rstrip("/")
    return base[: -len("/solr")] if base.endswith("/solr") else base


def main() -> None:
    args = parse_args()
    spec = get_spec(args.model)
    core = args.core or spec.core
    weights = parse_weights(args.weights)
    run_id = args.run_id or f"semantic_{spec.key}"

    query_files = sorted(args.queries.glob("*.json"))
    if not query_files:
        raise SystemExit(f"No query JSON files found in {args.queries}")

    base = solr_base(args.uri)
    check_core(base, core, spec.key)

    model = load_model(spec.key, device=args.device)
    session = requests.Session()

    print(
        f"model {spec.key} | core {core} | strategy {args.strategy} | "
        f"fusion {args.fusion} | facets {', '.join(FACETS)}",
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

        # Prefer the requested field (e.g. information_need) and fall back to
        # the short query string when it is absent.
        text = request.get(args.query_field) or request.get("query")
        if not text:
            raise SystemExit(
                f"{query_file} has neither {args.query_field!r} nor 'query'."
            )

        limit = int(request.get("limit", 50))
        # One vector per query: every facet field is searched with it and the
        # per-facet lists are fused below, so all three views stay available.
        vector = encode(
            model,
            spec,
            [text],
            kind="query",
            show_progress_bar=False,
        )[0]
        per_facet = {}
        weights_local = weights
        if args.strategy == "mean":
            per_facet["mean"] = search_facet(
                session, base, core, MEAN_FIELD, vector, max(args.candidates, limit)
            )
            weights_local = {"mean": 1.0}
        elif args.strategy == "solr":
            per_facet["all"] = search_fields(
                session,
                base,
                core,
                tuple(SOLR_FIELDS.values()),
                vector,
                max(args.candidates, limit),
            )
            weights_local = {"all": 1.0}
        else:
            for facet in FACETS:
                per_facet[facet] = search_facet(
                    session,
                    base,
                    core,
                    SOLR_FIELDS[facet],
                    vector,
                    max(args.candidates, limit),
                )

        hits = fuse(per_facet, args.fusion, weights_local, limit)
        print(f"  {query_id}: {len(hits)} results", file=sys.stderr)
        for rank, hit in enumerate(hits, start=1):
            print(f"{query_id} Q0 {hit.doc_id} {rank} {hit.score} {run_id}")


if __name__ == "__main__":
    main()
