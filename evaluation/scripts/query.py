#!/usr/bin/env python3
"""One query entry point for every retrieval system and addon.

Systems:

* ``default``  -- BM25 with the default /select configuration;
* ``advanced`` -- BM25 with the advanced /select configuration;
* ``semantic`` -- dense facet KNN (the best semantic setup, see
  ``SEMANTIC_BEST``);
* ``hybrid``   -- advanced BM25 + dense facet KNN, fused.

Addons change the query before retrieval and are only allowed on ``advanced``
and ``hybrid``:

* ``info_need`` -- embed/send the ``information_need`` description;
* ``qe_in``     -- the full-description expanded query (query_expansion/IN-expansion);
* ``qe_syn``    -- the synonym-expanded query (query_expansion/synonym-based);
* ``qe_llm``    -- the LLM-rewritten query (query_expansion/LLM-rewrite);
* ``hyde``      -- hypothetical document vectors for the dense side
  (``--hyde-mode``). ``--hyde-bm25 append`` also appends the generated text
  to the BM25 query; that is the default on ``advanced`` (no dense side) and
  off on ``hybrid`` and ``semantic``, where HyDE only replaces the query vector
  as in the original method.

Addons are allowed on ``advanced`` and ``hybrid``; ``hyde`` also on ``semantic``.

Output is TREC run format, so ``trec_eval`` is unchanged.
"""

import argparse
import json
import os
import sys
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parents[2]
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

import requests

from query_hyde import hyde_vector, load_hypothetical, solr_base
from query_hybrid import bm25_search, fuse_branches
from semantic.models import FACETS, SOLR_FIELDS, encode, get_spec, load_model
from semantic.query_embedding import (
    check_core,
    fuse,
    parse_weights,
    search_facet,
)

SYSTEMS = ("default", "advanced", "semantic", "hybrid")
ADDONS = ("none", "info_need", "qe_in", "qe_syn", "qe_llm", "hyde", "image")
ADDONS_ALLOWED = ("advanced", "hybrid")
# HyDE only changes the query vector, so it also applies to the dense-only system.
HYDE_ALLOWED = ("semantic", "advanced", "hybrid")
# The image vector is a dense facet, so it needs a dense branch.
IMAGE_ALLOWED = ("semantic", "hybrid")
IMAGE_FIELD = "vec_image"
IMAGE_MODEL = "clip-ViT-B-32"

# Best semantic setup so far (MAP/nDCG over the judged topics): MiniLM with
# per-facet KNN and max fusion. Revisit when new judgments arrive.
SEMANTIC_BEST = {"model": "minilm", "strategy": "fused", "fusion": "max"}

EXPANSION_DIRS = {
    "qe_in": Path("IN-expansion") / "queries",
    "qe_llm": Path("LLM-rewrite") / "queries",
}


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--queries", type=Path, required=True)
    parser.add_argument("--uri", default="http://localhost:8983/solr")
    parser.add_argument("--bm25-core", default="cards", help="BM25 core (default: cards)")
    parser.add_argument("--core", help="dense core (default: cards_<model>)")
    parser.add_argument("--model", help=f"embedding model (default: {SEMANTIC_BEST['model']})")
    parser.add_argument("--system", choices=SYSTEMS, required=True)
    parser.add_argument("--addon", choices=ADDONS, default="none")
    parser.add_argument(
        "--query-field",
        default="query",
        help="JSON field used as text (default: query; the info_need addon overrides it)",
    )
    parser.add_argument(
        "--strategy",
        choices=("fused", "mean", "solr"),
        help=f"dense strategy (default: {SEMANTIC_BEST['strategy']})",
    )
    parser.add_argument("--fusion", choices=("max", "rrf", "weighted"), help="dense facet fusion")
    parser.add_argument("--weights", help="facet weights for --fusion weighted")
    parser.add_argument("--hybrid-fusion", choices=("rrf", "weighted", "combmnz"), default="rrf")
    parser.add_argument("--alpha", type=float, default=0.5, help="BM25 weight for hybrid weighted")
    parser.add_argument(
        "--mm",
        help=(
            "override the BM25 minimum-should-match, e.g. 2 or '2<50%%' "
            "(default: the system configuration; also read from $MM)"
        ),
    )
    parser.add_argument("--rrf-k", type=int, default=60)
    parser.add_argument("--candidates", type=int, default=100)
    parser.add_argument(
        "--image-weight",
        type=float,
        default=0.2,
        help="weight of the image facet for --fusion weighted with --addon image (default: 0.2)",
    )
    parser.add_argument("--image-model", default=IMAGE_MODEL, help=f"CLIP model (default: {IMAGE_MODEL})")
    parser.add_argument("--hyde-mode", choices=("single", "mean", "mean_q"), default="mean_q")
    parser.add_argument(
        "--hyde-bm25",
        choices=("none", "append"),
        help=(
            "HyDE on the BM25 side: none keeps the original query, append adds the "
            "generated text (default: append on advanced, none otherwise; "
            "also read from $HYDE_BM25)"
        ),
    )
    parser.add_argument(
        "--generated",
        type=Path,
        default=PROJECT_ROOT / "hyde" / "generated",
        help="HyDE hypothetical cards (default: hyde/generated)",
    )
    parser.add_argument("--expansion-root", type=Path, default=PROJECT_ROOT / "query_expansion")
    parser.add_argument("--run-id")
    parser.add_argument("--device")
    return parser.parse_args()


def addon_text(args, request: dict, query_file: Path) -> str:
    """Query text after applying the addon (falls back to the original query)."""
    original = request.get(args.query_field) or request.get("query", "")
    if args.addon == "info_need":
        return request.get("information_need") or original
    if args.addon in EXPANSION_DIRS:
        path = args.expansion_root / EXPANSION_DIRS[args.addon] / query_file.name
    elif args.addon == "qe_syn":
        path = args.expansion_root / "synonym-based" / f"q{int(query_file.stem):04d}" / query_file.name
    else:
        return original
    if path.is_file():
        return json.loads(path.read_text(encoding="utf-8")).get("query") or original
    print(f"  {query_file.stem}: no {args.addon} query at {path}, using the original", file=sys.stderr)
    return original


def dense_list(
    session,
    base: str,
    core: str,
    vector,
    *,
    strategy: str,
    fusion: str,
    weights: dict[str, float],
    depth: int,
    image_vector=None,
    image_weight: float = 0.2,
) -> list[tuple[str, float]]:
    per_facet: dict[str, list[dict]] = {}
    weights_local = dict(weights)
    if strategy == "mean":
        from semantic.models import MEAN_FIELD

        per_facet["mean"] = search_facet(session, base, core, MEAN_FIELD, vector, depth)
        weights_local = {"mean": 1.0}
    else:
        for facet in FACETS:
            per_facet[facet] = search_facet(session, base, core, SOLR_FIELDS[facet], vector, depth)
    if image_vector is not None:
        per_facet["image"] = search_facet(session, base, core, IMAGE_FIELD, image_vector, depth)
        weights_local.setdefault("image", image_weight)
    hits = fuse(per_facet, fusion, weights_local, depth)
    return [(hit.doc_id, hit.score) for hit in hits]


def main() -> None:
    args = parse_args()
    if args.addon == "hyde":
        allowed = HYDE_ALLOWED
    elif args.addon == "image":
        allowed = IMAGE_ALLOWED
    else:
        allowed = ADDONS_ALLOWED
    if args.addon != "none" and args.system not in allowed:
        raise SystemExit(
            f"Addon {args.addon!r} is only applied to {', '.join(allowed)}, "
            f"not {args.system!r}."
        )

    model_key = args.model or SEMANTIC_BEST["model"]
    strategy = args.strategy or SEMANTIC_BEST["strategy"]
    fusion = args.fusion or SEMANTIC_BEST["fusion"]
    spec = get_spec(model_key)
    dense_core = args.core or spec.core
    base = solr_base(args.uri)
    weights = parse_weights(args.weights)
    run_id = args.run_id or f"{args.system}_{args.addon}"
    mm = args.mm or os.environ.get("MM") or None
    hyde_bm25 = args.hyde_bm25 or os.environ.get("HYDE_BM25") or (
        "append" if args.system == "advanced" else "none"
    )
    if hyde_bm25 not in ("none", "append"):
        raise SystemExit(f"HYDE_BM25 must be none or append, not {hyde_bm25!r}.")

    query_files = sorted(args.queries.glob("*.json"))
    if not query_files:
        raise SystemExit(f"No query JSON files found in {args.queries}")

    needs_dense = args.system in ("semantic", "hybrid")
    needs_bm25 = args.system in ("default", "advanced", "hybrid")
    if needs_dense:
        check_core(base, dense_core, spec.key)

    model = load_model(spec.key, device=args.device) if needs_dense else None
    clip_model = None
    if needs_dense and args.addon == "image":
        from sentence_transformers import SentenceTransformer

        clip_model = SentenceTransformer(args.image_model, device=args.device)
    session = requests.Session()

    print(
        f"system {args.system} | addon {args.addon} | model {spec.key} | "
        f"bm25 {args.bm25_core} | dense {dense_core} | strategy {strategy} | "
        f"facet fusion {fusion} | hybrid fusion {args.hybrid_fusion}"
        + (f" | hyde bm25 {hyde_bm25}" if args.addon == "hyde" else ""),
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

        limit = int(request.get("limit", 50))
        depth = max(args.candidates, limit)
        text = addon_text(args, request, query_file)
        documents: list[str] = []

        if args.addon == "hyde":
            documents = load_hypothetical(args.generated, query_file)
            if needs_dense:
                vector = hyde_vector(model, spec, request.get("query", text), documents, args.hyde_mode)
        elif needs_dense:
            vector = encode(model, spec, [text], kind="query", show_progress_bar=False)[0]

        image_vector = None
        if clip_model is not None:
            image_vector = clip_model.encode(
                [text],
                normalize_embeddings=True,
                convert_to_numpy=True,
                show_progress_bar=False,
            )[0]

        branches: dict[str, list[tuple[str, float]]] = {}
        if needs_bm25:
            bm25_text = text
            if args.addon == "hyde" and documents and hyde_bm25 == "append":
                bm25_text = f"{request.get('query', text)} {' '.join(documents)}"
            bm25_request = dict(request, query=bm25_text)
            if mm:
                params = dict(bm25_request.get("params") or {})
                params["mm"] = mm
                bm25_request["params"] = params
            branches["bm25"] = bm25_search(session, base, args.bm25_core, bm25_request, depth)

        if needs_dense:
            branches["dense"] = dense_list(
                session,
                base,
                dense_core,
                vector,
                strategy=strategy,
                fusion=fusion,
                weights=weights,
                depth=depth,
                image_vector=image_vector,
                image_weight=args.image_weight,
            )

        if args.system == "hybrid":
            fused = fuse_branches(
                branches, args.hybrid_fusion, alpha=args.alpha, rrf_k=args.rrf_k
            )[:limit]
        elif needs_bm25:
            fused = branches["bm25"][:limit]
        else:
            fused = branches["dense"][:limit]

        print(
            f"  {query_id}: " + " + ".join(f"{name} {len(items)}" for name, items in branches.items())
            + f" -> {len(fused)}",
            file=sys.stderr,
        )
        for rank, (doc_id, score) in enumerate(fused, start=1):
            print(f"{query_id} Q0 {doc_id} {rank} {score:.6f} {run_id}")


if __name__ == "__main__":
    main()
