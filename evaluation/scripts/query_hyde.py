#!/usr/bin/env python3
"""Run every evaluation query against a semantic Solr core using HyDE.

HyDE (Hypothetical Document Embeddings, Gao et al. 2023) searches with a fake
answer instead of the question: a language model writes cards that would answer
the query (``hyde/generated/<id>.json``, produced once by ``hyde.generate``),
they are embedded with the *document* encoder of the semantic core, and that
vector replaces the query vector in the KNN search.

Modes (``--mode``):

* ``single`` -- the first hypothetical card only;
* ``mean``   -- mean of all hypothetical cards;
* ``mean_q`` -- mean of all hypothetical cards plus the encoded query, as in
  the original paper.

Everything after the vector is the same as ``query_semantic.py`` (same core,
facets, strategies and fusion, imported from ``semantic/``), so any difference
in the results comes from the query vector alone. Output is TREC run format on
stdout, ready for ``trec_eval``.
"""

import argparse
import json
import sys
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parents[2]
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

import numpy as np
import requests

from semantic.models import FACETS, MEAN_FIELD, SOLR_FIELDS, encode, get_spec, load_model
from semantic.query_embedding import (
    check_core,
    fuse,
    parse_weights,
    search_facet,
    search_fields,
)

MODES = ("single", "mean", "mean_q")


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="Run the evaluation queries against a semantic core with HyDE.",
    )
    parser.add_argument("--queries", type=Path, required=True)
    parser.add_argument(
        "--generated",
        type=Path,
        default=PROJECT_ROOT / "hyde" / "generated",
        help="directory with the hypothetical cards (default: hyde/generated)",
    )
    parser.add_argument(
        "--uri",
        default="http://localhost:8983/solr",
        help="Solr base URL, with or without the trailing /solr",
    )
    parser.add_argument("--core", help="Solr core (default: cards_<model>)")
    parser.add_argument("--model", default="minilm", help="model key from the registry")
    parser.add_argument("--mode", choices=MODES, default="mean_q")
    parser.add_argument(
        "--strategy",
        choices=("fused", "mean", "solr"),
        default="fused",
        help="same meaning as in query_semantic.py (default: fused)",
    )
    parser.add_argument(
        "--fusion",
        choices=("max", "rrf", "weighted"),
        default="max",
        help="how to combine the per-facet rankings (default: max)",
    )
    parser.add_argument("--weights", help="weighted-fusion weights, as in query_semantic.py")
    parser.add_argument("--candidates", type=int, default=100)
    parser.add_argument("--run-id", help="TREC run id (default: hyde_<model>_<mode>)")
    parser.add_argument("--device", help="torch device (default: auto)")
    return parser.parse_args()


def solr_base(uri: str) -> str:
    """Accept both ``http://host:8983`` and ``http://host:8983/solr``."""
    base = uri.rstrip("/")
    return base[: -len("/solr")] if base.endswith("/solr") else base


def load_hypothetical(generated_dir: Path, query_file: Path) -> list[str]:
    path = generated_dir / query_file.name
    if not path.exists():
        raise SystemExit(
            f"No hypothetical cards for {query_file.stem}: {path} is missing. "
            "Generate them with `make hyde-generate`."
        )
    documents = json.loads(path.read_text(encoding="utf-8")).get("documents") or []
    if not documents:
        raise SystemExit(f"{path} has no documents.")
    return documents


def hyde_vector(model, spec, query: str, documents: list[str], mode: str) -> np.ndarray:
    """Build the HyDE query vector for one query."""
    if mode == "single":
        documents = documents[:1]
    vectors = encode(model, spec, documents, kind="document", show_progress_bar=False)
    if mode == "mean_q":
        query_vector = encode(model, spec, [query], kind="query", show_progress_bar=False)
        vectors = np.vstack([vectors, query_vector])
    vector = vectors.mean(axis=0)
    # Averaged unit vectors are shorter than 1; renormalise like every other
    # vector in the index.
    norm = np.linalg.norm(vector)
    return vector / norm if norm > 0 else vector


def main() -> None:
    args = parse_args()
    spec = get_spec(args.model)
    core = args.core or spec.core
    weights = parse_weights(args.weights)
    run_id = args.run_id or f"hyde_{spec.key}_{args.mode}"

    query_files = sorted(args.queries.glob("*.json"))
    if not query_files:
        raise SystemExit(f"No query JSON files found in {args.queries}")

    base = solr_base(args.uri)
    check_core(base, core, spec.key)

    model = load_model(spec.key, device=args.device)
    session = requests.Session()

    print(
        f"hyde | model {spec.key} | core {core} | mode {args.mode} | "
        f"strategy {args.strategy} | fusion {args.fusion}",
        file=sys.stderr,
    )

    for query_file in query_files:
        try:
            query_id = int(query_file.stem)
        except ValueError as error:
            raise SystemExit(f"Query filename must be numeric: {query_file}") from error

        request = json.loads(query_file.read_text(encoding="utf-8"))
        documents = load_hypothetical(args.generated, query_file)
        limit = int(request.get("limit", 50))
        vector = hyde_vector(model, spec, request["query"], documents, args.mode)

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
