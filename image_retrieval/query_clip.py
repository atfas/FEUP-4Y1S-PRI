"""Query-time CLIP image search and multimodal (CLIP + text semantic) fusion.

Supports:
1. Text -> Image search against ``cards_clip`` (``--query "..."``).
2. Image -> Image search against ``cards_clip`` (``--image path/to/card.jpg``).
3. Multimodal fusion combining ``cards_clip`` with an existing text semantic
   core such as ``cards_minilm`` or ``cards_gemma2`` (``--text-model minilm``).
4. Per-result diagnostic breakdown (``--explain``) showing image rank/score,
   text rank/score/facets, image shape (portrait vs. landscape), artist, and
   image URL so you can analyze *why* results rank where they do.

Examples::

    # pure CLIP text-to-image
    uv run python -m image_retrieval.query_clip --query "realistic style" --explain

    # pure CLIP image-to-image
    uv run python -m image_retrieval.query_clip --image data/_images/some_card.jpg --explain

    # multimodal fusion: CLIP + MiniLM (RRF)
    uv run python -m image_retrieval.query_clip --query "realistic style" \
        --text-model minilm --fusion rrf --image-weight 0.5 --explain
"""
from __future__ import annotations

import argparse
import json
import os
import sys
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import numpy as np
import requests
from PIL import Image

from image_retrieval.common import (
    CLIP_MODEL_ID,
    DEFAULT_CORE,
    DEFAULT_MANIFEST,
    IMAGE_FIELD,
)
from image_retrieval.embed_images import load_clip_model
from semantic.models import FACETS, SOLR_FIELDS, encode as encode_text, get_spec, load_model as load_text_model
from semantic.query_embedding import fuse as fuse_text_facets, knn_query, parse_weights

RRF_K = 60


@dataclass
class MultimodalHit:
    """One ranked result with full provenance for error analysis."""

    doc_id: str
    title: str
    score: float
    image_rank: int | None = None
    image_score: float | None = None
    text_rank: int | None = None
    text_score: float | None = None
    text_facets: list[str] = field(default_factory=list)
    artist: str = ""
    image_url: str = ""
    image_shape: str = ""


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="Query the CLIP image core, optionally fused with a text semantic core.",
    )
    group = parser.add_mutually_exclusive_group(required=True)
    group.add_argument("--query", help="natural-language query (Text -> Image or Multimodal)")
    group.add_argument("--image", type=Path, help="local image path (Image -> Image)")

    parser.add_argument("--clip-model", default=CLIP_MODEL_ID, help=f"CLIP model id (default: {CLIP_MODEL_ID})")
    parser.add_argument("--clip-core", default=DEFAULT_CORE, help=f"CLIP Solr core (default: {DEFAULT_CORE})")

    # Optional multimodal text-side parameters
    parser.add_argument(
        "--text-model",
        help="enable multimodal fusion with this text semantic model (e.g. minilm, gemma1, gemma2)",
    )
    parser.add_argument("--text-core", help="text semantic Solr core (default: cards_<text-model>)")
    parser.add_argument(
        "--text-facets",
        default=",".join(FACETS),
        help=f"text facets to query when multimodal (default: {','.join(FACETS)})",
    )
    parser.add_argument(
        "--text-fusion",
        choices=("max", "rrf", "weighted"),
        default="max",
        help="how to fuse the text facets before multimodal fusion (default: max)",
    )
    parser.add_argument("--text-weights", help="per-facet text weights when --text-fusion weighted")

    # Multimodal fusion parameters
    parser.add_argument(
        "--fusion",
        choices=("rrf", "weighted"),
        default="rrf",
        help="multimodal fusion method: rrf (default, scale-safe) or weighted (min-max normalized)",
    )
    parser.add_argument(
        "--image-weight",
        type=float,
        default=0.5,
        help="weight for image retrieval in multimodal fusion, in [0, 1] (default: 0.5)",
    )
    parser.add_argument(
        "--print-agg",
        choices=("max", "avg"),
        default="max",
        help="when cards_clip has per-print docs (<card_id>::p<idx>), aggregate prints by max or avg score (default: max)",
    )
    parser.add_argument("--top-k", type=int, default=10, help="final results to return (default: 10)")
    parser.add_argument(
        "--candidates",
        type=int,
        default=100,
        help="KNN candidates fetched per modality before fusion (default: 100)",
    )
    parser.add_argument(
        "--solr-url",
        default=os.environ.get("SOLR_URL", "http://localhost:8983"),
        help="Solr base URL (default: $SOLR_URL or http://localhost:8983)",
    )
    parser.add_argument("--manifest", type=Path, default=DEFAULT_MANIFEST, help="image manifest for --explain")
    parser.add_argument("--device", help="torch device (default: auto)")
    parser.add_argument("--explain", action="store_true", help="print detailed per-modality rank/score breakdown")
    parser.add_argument("--json", action="store_true", help="print machine-readable JSON")
    return parser.parse_args()


def load_manifest_shapes(path: Path) -> dict[str, str]:
    """Return url -> shape ('portrait' | 'landscape_or_square') from manifest.json."""
    if not path.exists():
        return {}
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        return {
            url: entry.get("shape", "")
            for url, entry in data.items()
            if isinstance(entry, dict)
        }
    except (OSError, json.JSONDecodeError):
        return {}


def search_knn(
    session: requests.Session,
    solr_url: str,
    core: str,
    field: str,
    vector: np.ndarray,
    top_k: int,
    *,
    fl: str = "id,title,score,prints__image_url,prints__artist_name",
) -> list[dict[str, Any]]:
    """Run a Solr ``{!knn}`` query and return raw doc dicts."""
    payload = {
        "q": knn_query(vector, top_k).replace("__FIELD__", field),
        "fl": fl,
        "rows": top_k,
        "wt": "json",
    }
    response = session.post(
        f"{solr_url.rstrip('/')}/solr/{core}/select",
        data=payload,
        headers={"Content-Type": "application/x-www-form-urlencoded"},
        timeout=30,
    )
    response.raise_for_status()
    return response.json().get("response", {}).get("docs", [])


def collapse_print_docs(
    docs: list[dict[str, Any]],
    *,
    agg: str = "max",
) -> list[dict[str, Any]]:
    """Collapse per-print Solr docs (``<card_id>::p<idx>``) back to card level.

    If the index has 1 doc per card (no ``::p`` suffix), returns ``docs`` as-is.
    When multiple prints of the same card are retrieved, aggregates their scores
    using ``max`` (highest-scoring print wins) or ``avg`` (mean score across the
    card's retrieved prints), keeping the best-scoring print's URL for ``--explain``.
    """
    grouped: dict[str, list[dict[str, Any]]] = {}
    for doc in docs:
        base_id = str(doc["id"]).split("::p", 1)[0]
        grouped.setdefault(base_id, []).append(doc)

    collapsed: list[dict[str, Any]] = []
    for base_id, group in grouped.items():
        group_sorted = sorted(group, key=lambda d: -float(d.get("score", 0.0)))
        best = dict(group_sorted[0])
        best["id"] = base_id
        if agg == "avg":
            scores = [float(d.get("score", 0.0)) for d in group_sorted]
            best["score"] = sum(scores) / len(scores)
        else:
            best["score"] = float(group_sorted[0].get("score", 0.0))
        collapsed.append(best)

    collapsed.sort(key=lambda d: (-float(d.get("score", 0.0)), str(d["id"])))
    return collapsed


def _first_str(value: Any) -> str:
    if isinstance(value, list):
        return str(value[0]) if value else ""
    return str(value) if value else ""


def _minmax_normalize(scores: dict[str, float]) -> dict[str, float]:
    """Scale scores into [0, 1] so different embedding spaces can be weighted."""
    if not scores:
        return {}
    lo = min(scores.values())
    hi = max(scores.values())
    if hi <= lo:
        return {doc_id: 1.0 for doc_id in scores}
    return {doc_id: (val - lo) / (hi - lo) for doc_id, val in scores.items()}


def fuse_multimodal(
    image_docs: list[dict[str, Any]],
    text_hits: list[Any] | None,
    *,
    method: str = "rrf",
    image_weight: float = 0.5,
    top_k: int = 10,
    shapes_by_url: dict[str, str] | None = None,
) -> list[MultimodalHit]:
    """Combine image KNN results with optional text semantic results."""
    shapes_by_url = shapes_by_url or {}
    text_weight = 1.0 - image_weight

    # Metadata & per-modality maps
    meta: dict[str, dict[str, str]] = {}
    img_rank: dict[str, int] = {}
    img_score: dict[str, float] = {}

    for rank, doc in enumerate(image_docs, start=1):
        doc_id = doc["id"]
        url = _first_str(doc.get("prints__image_url"))
        meta[doc_id] = {
            "title": doc.get("title", ""),
            "artist": _first_str(doc.get("prints__artist_name")),
            "image_url": url,
            "image_shape": shapes_by_url.get(url, ""),
        }
        img_rank[doc_id] = rank
        img_score[doc_id] = float(doc.get("score", 0.0))

    # Pure image retrieval (no text side)
    if text_hits is None:
        hits = [
            MultimodalHit(
                doc_id=doc["id"],
                title=meta[doc["id"]]["title"],
                score=img_score[doc["id"]],
                image_rank=img_rank[doc["id"]],
                image_score=img_score[doc["id"]],
                artist=meta[doc["id"]]["artist"],
                image_url=meta[doc["id"]]["image_url"],
                image_shape=meta[doc["id"]]["image_shape"],
            )
            for doc in image_docs[:top_k]
        ]
        return hits

    txt_rank: dict[str, int] = {}
    txt_score: dict[str, float] = {}
    txt_facets: dict[str, list[str]] = {}
    for rank, hit in enumerate(text_hits, start=1):
        doc_id = hit.doc_id
        meta.setdefault(
            doc_id,
            {"title": hit.title, "artist": "", "image_url": "", "image_shape": ""},
        )
        if not meta[doc_id]["title"] and hit.title:
            meta[doc_id]["title"] = hit.title
        txt_rank[doc_id] = rank
        txt_score[doc_id] = float(hit.score)
        txt_facets[doc_id] = list(hit.facets)

    all_ids = set(img_rank) | set(txt_rank)
    final_scores: dict[str, float] = {}

    if method == "weighted":
        norm_img = _minmax_normalize(img_score)
        norm_txt = _minmax_normalize(txt_score)
        for doc_id in all_ids:
            final_scores[doc_id] = (
                image_weight * norm_img.get(doc_id, 0.0)
                + text_weight * norm_txt.get(doc_id, 0.0)
            )
    else:  # rrf
        for doc_id in all_ids:
            score = 0.0
            if doc_id in img_rank:
                score += image_weight / (RRF_K + img_rank[doc_id])
            if doc_id in txt_rank:
                score += text_weight / (RRF_K + txt_rank[doc_id])
            final_scores[doc_id] = score

    ranked = sorted(final_scores.items(), key=lambda item: (-item[1], item[0]))[:top_k]
    return [
        MultimodalHit(
            doc_id=doc_id,
            title=meta[doc_id]["title"],
            score=score,
            image_rank=img_rank.get(doc_id),
            image_score=img_score.get(doc_id),
            text_rank=txt_rank.get(doc_id),
            text_score=txt_score.get(doc_id),
            text_facets=txt_facets.get(doc_id, []),
            artist=meta[doc_id]["artist"],
            image_url=meta[doc_id]["image_url"],
            image_shape=meta[doc_id]["image_shape"],
        )
        for doc_id, score in ranked
    ]


def query_text_semantic(
    session: requests.Session,
    solr_url: str,
    text_model_obj: Any,
    text_spec: Any,
    text_core: str,
    query: str,
    facets: tuple[str, ...],
    fusion: str,
    weights: dict[str, float],
    candidates: int,
) -> list[Any]:
    """Query the existing text semantic core and return fused Hit objects."""
    query_vec = encode_text(
        text_model_obj,
        text_spec,
        [query],
        kind="query",
        show_progress_bar=False,
    )[0]
    per_facet: dict[str, list[dict[str, Any]]] = {}
    for facet in facets:
        per_facet[facet] = search_knn(
            session,
            solr_url,
            text_core,
            SOLR_FIELDS[facet],
            query_vec,
            candidates,
            fl="id,title,score",
        )
    return fuse_text_facets(per_facet, fusion, weights, candidates)


def main() -> None:
    args = parse_args()
    if not 0.0 <= args.image_weight <= 1.0:
        raise SystemExit("--image-weight must be between 0.0 and 1.0.")
    if args.image and args.text_model:
        raise SystemExit("--text-model multimodal fusion requires --query (text), not --image.")

    clip_model = load_clip_model(args.clip_model, device=args.device)
    if args.image:
        with Image.open(args.image) as img:
            clip_vec = clip_model.encode(
                img.convert("RGB"),
                normalize_embeddings=True,
                convert_to_numpy=True,
                show_progress_bar=False,
            )
    else:
        clip_vec = clip_model.encode(
            args.query,
            normalize_embeddings=True,
            convert_to_numpy=True,
            show_progress_bar=False,
        )

    session = requests.Session()
    raw_image_docs = search_knn(
        session,
        args.solr_url,
        args.clip_core,
        IMAGE_FIELD,
        clip_vec,
        max(args.candidates, args.top_k) * 2,
    )
    image_docs = collapse_print_docs(raw_image_docs, agg=args.print_agg)[
        : max(args.candidates, args.top_k)
    ]

    text_hits = None
    if args.text_model:
        text_spec = get_spec(args.text_model)
        text_core = args.text_core or text_spec.core
        facets = tuple(p.strip() for p in args.text_facets.split(",") if p.strip())
        unknown = set(facets) - set(FACETS)
        if unknown:
            raise SystemExit(f"Unknown text facets {sorted(unknown)}; choose from {FACETS}.")
        weights = parse_weights(args.text_weights)
        text_model_obj = load_text_model(text_spec.key, device=args.device)
        text_hits = query_text_semantic(
            session,
            args.solr_url,
            text_model_obj,
            text_spec,
            text_core,
            args.query,
            facets,
            args.text_fusion,
            weights,
            max(args.candidates, args.top_k),
        )

    shapes = load_manifest_shapes(args.manifest)
    hits = fuse_multimodal(
        image_docs,
        text_hits,
        method=args.fusion,
        image_weight=args.image_weight,
        top_k=args.top_k,
        shapes_by_url=shapes,
    )

    if args.json:
        json.dump(
            [
                {
                    "id": h.doc_id,
                    "title": h.title,
                    "score": round(h.score, 6),
                    "image_rank": h.image_rank,
                    "image_score": round(h.image_score, 6) if h.image_score is not None else None,
                    "text_rank": h.text_rank,
                    "text_score": round(h.text_score, 6) if h.text_score is not None else None,
                    "text_facets": h.text_facets,
                    "artist": h.artist,
                    "image_shape": h.image_shape,
                    "image_url": h.image_url,
                }
                for h in hits
            ],
            sys.stdout,
            ensure_ascii=False,
            indent=2,
        )
        sys.stdout.write("\n")
        return

    mode = (
        f"multimodal ({args.clip_model} + {args.text_model}, {args.fusion}, img_w={args.image_weight})"
        if args.text_model
        else f"clip ({args.clip_model})"
    )
    print(f"mode: {mode} | clip_core: {args.clip_core}", file=sys.stderr)

    if not hits:
        print("No results found.")
        return

    for rank, h in enumerate(hits, start=1):
        base = f"{rank:2d}. {h.score:.4f}  {h.title or h.doc_id} ({h.doc_id})"
        if not args.explain:
            print(base)
            continue

        img_part = (
            f"img=#{h.image_rank} ({h.image_score:.4f})"
            if h.image_rank is not None and h.image_score is not None
            else "img=miss"
        )
        parts = [img_part]
        if args.text_model:
            txt_part = (
                f"txt=#{h.text_rank} ({h.text_score:.4f} [{','.join(h.text_facets)}])"
                if h.text_rank is not None and h.text_score is not None
                else "txt=miss"
            )
            parts.append(txt_part)
        if h.artist:
            parts.append(f"artist={h.artist}")
        if h.image_shape:
            parts.append(f"shape={h.image_shape}")
        print(f"{base}\n      {' | '.join(parts)}")
        if h.image_url:
            print(f"      {h.image_url}")


if __name__ == "__main__":
    main()
