#!/usr/bin/env python3
"""Run every evaluation query against the CLIP image core (or multimodal fusion).

Reads ``evaluation/queries/*.json``, queries ``cards_clip`` with CLIP text
embeddings, optionally fuses with an existing text semantic core
(``--text-model minilm|gemma1|gemma2``), and writes TREC run format to stdout.

Also optionally saves a per-query explanation JSON (``--explain-out``) with
image rank/score, text rank/score/facets, artist, and image shape so you can
inspect *why* each card was ranked where it was.
"""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parents[2]
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

import requests

from image_retrieval.common import CLIP_MODEL_ID, DEFAULT_CORE, DEFAULT_MANIFEST, IMAGE_FIELD
from image_retrieval.embed_images import load_clip_model
from image_retrieval.query_clip import (
    collapse_print_docs,
    fuse_multimodal,
    load_manifest_shapes,
    query_text_semantic,
    search_knn,
)
from semantic.models import FACETS, get_spec, load_model as load_text_model
from semantic.query_embedding import parse_weights


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="Run evaluation queries against cards_clip or multimodal (CLIP + text).",
    )
    parser.add_argument("--queries", type=Path, required=True)
    parser.add_argument("--uri", default="http://localhost:8983/solr", help="Solr base URL")
    parser.add_argument("--clip-core", default=DEFAULT_CORE, help=f"CLIP core (default: {DEFAULT_CORE})")
    parser.add_argument("--clip-model", default=CLIP_MODEL_ID, help=f"CLIP model (default: {CLIP_MODEL_ID})")
    parser.add_argument(
        "--text-model",
        help="if set, fuse CLIP with this text semantic model (minilm, gemma1, gemma2)",
    )
    parser.add_argument("--text-core", help="text semantic core (default: cards_<text-model>)")
    parser.add_argument("--text-facets", default=",".join(FACETS))
    parser.add_argument("--text-fusion", choices=("max", "rrf", "weighted"), default="max")
    parser.add_argument("--text-weights")
    parser.add_argument("--fusion", choices=("rrf", "weighted"), default="rrf")
    parser.add_argument("--image-weight", type=float, default=0.5)
    parser.add_argument("--print-agg", choices=("max", "avg"), default="max")
    parser.add_argument("--candidates", type=int, default=100)
    parser.add_argument("--run-id", help="TREC run id (default: clip or multimodal_<text-model>)")
    parser.add_argument("--manifest", type=Path, default=DEFAULT_MANIFEST)
    parser.add_argument("--explain-out", type=Path, help="optional path to write per-query breakdown JSON")
    parser.add_argument("--device", help="torch device (default: auto)")
    return parser.parse_args()


def solr_base(uri: str) -> str:
    base = uri.rstrip("/")
    return base[: -len("/solr")] if base.endswith("/solr") else base


def main() -> None:
    args = parse_args()
    query_files = sorted(args.queries.glob("*.json"))
    if not query_files:
        raise SystemExit(f"No query JSON files found in {args.queries}")

    clip_model = load_clip_model(args.clip_model, device=args.device)

    text_spec = None
    text_model_obj = None
    text_core = None
    text_facets: tuple[str, ...] = ()
    text_weights: dict[str, float] = {}
    if args.text_model:
        text_spec = get_spec(args.text_model)
        text_core = args.text_core or text_spec.core
        text_facets = tuple(p.strip() for p in args.text_facets.split(",") if p.strip())
        unknown = set(text_facets) - set(FACETS)
        if unknown:
            raise SystemExit(f"Unknown text facets {sorted(unknown)}; choose from {FACETS}.")
        text_weights = parse_weights(args.text_weights)
        text_model_obj = load_text_model(text_spec.key, device=args.device)

    run_id = args.run_id or (f"multimodal_{args.text_model}" if args.text_model else "clip")
    base = solr_base(args.uri)
    session = requests.Session()
    shapes = load_manifest_shapes(args.manifest)

    print(
        f"run_id={run_id} | clip_core={args.clip_core} | "
        f"text_core={text_core or 'none'} | fusion={args.fusion} | img_w={args.image_weight}",
        file=sys.stderr,
    )

    explain_payload: dict[str, list[dict]] = {}

    for query_file in query_files:
        try:
            query_id = int(query_file.stem)
        except ValueError as error:
            raise SystemExit(f"Query filename must be numeric: {query_file}") from error

        try:
            request = json.loads(query_file.read_text(encoding="utf-8"))
            text = request["query"]
        except (OSError, json.JSONDecodeError, KeyError) as error:
            raise SystemExit(f"Could not read query string from {query_file}: {error}") from error

        limit = int(request.get("limit", 50))
        candidates = max(args.candidates, limit)

        clip_vec = clip_model.encode(
            text,
            normalize_embeddings=True,
            convert_to_numpy=True,
            show_progress_bar=False,
        )
        raw_image_docs = search_knn(
            session,
            base,
            args.clip_core,
            IMAGE_FIELD,
            clip_vec,
            candidates * 2,
        )
        image_docs = collapse_print_docs(raw_image_docs, agg=args.print_agg)[:candidates]

        text_hits = None
        if text_model_obj is not None and text_spec is not None and text_core is not None:
            text_hits = query_text_semantic(
                session,
                base,
                text_model_obj,
                text_spec,
                text_core,
                text,
                text_facets,
                args.text_fusion,
                text_weights,
                candidates,
            )

        hits = fuse_multimodal(
            image_docs,
            text_hits,
            method=args.fusion,
            image_weight=args.image_weight,
            top_k=limit,
            shapes_by_url=shapes,
        )

        print(f"  {query_id}: {len(hits)} results", file=sys.stderr)
        for rank, hit in enumerate(hits, start=1):
            print(f"{query_id} Q0 {hit.doc_id} {rank} {hit.score} {run_id}")

        if args.explain_out:
            explain_payload[f"{query_id:04d}"] = [
                {
                    "rank": rank,
                    "id": hit.doc_id,
                    "title": hit.title,
                    "score": round(hit.score, 6),
                    "image_rank": hit.image_rank,
                    "image_score": round(hit.image_score, 6) if hit.image_score is not None else None,
                    "text_rank": hit.text_rank,
                    "text_score": round(hit.text_score, 6) if hit.text_score is not None else None,
                    "text_facets": hit.text_facets,
                    "artist": hit.artist,
                    "image_shape": hit.image_shape,
                    "image_url": hit.image_url,
                }
                for rank, hit in enumerate(hits, start=1)
            ]

    if args.explain_out:
        args.explain_out.parent.mkdir(parents=True, exist_ok=True)
        args.explain_out.write_text(
            json.dumps(explain_payload, indent=2, ensure_ascii=False) + "\n",
            encoding="utf-8",
        )
        print(f"wrote explanation breakdown -> {args.explain_out}", file=sys.stderr)


if __name__ == "__main__":
    main()
