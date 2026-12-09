"""Offline preprocessing: embed card images with CLIP into Solr dense vectors.

Reads the flattened card collection (``data/_solr/databank.json``), loads the
cached card image(s) from ``data/_images/``, encodes them with CLIP
(``clip-ViT-B-32``, 512-dim), and writes the documents with ``vec_image``
added. Optionally writes the matching Solr ``DenseVectorField`` schema.

Baseline defaults:
* ``--prints first`` (1st print per card)
* ``--preprocess full`` (full image as downloaded)

Future ablation flags already built in:
* ``--prints all`` (L2-normalized average across all prints of a card)
* ``--preprocess pad`` (letterbox to square so CLIP's center-crop keeps the whole card)
* ``--preprocess art_crop`` (crop standard portrait cards to the illustration box,
  leaving Full Art cards and landscape artwork rectangles uncropped)

Examples::

    # fast subset: embed only cards in evaluation/qrels/
    uv run python -m image_retrieval.embed_images --qrels-only \
        --schema data/_solr/clip_schema.json \
        --output data/_solr/databank_clip.json

    # full collection
    uv run python -m image_retrieval.embed_images \
        --schema data/_solr/clip_schema.json \
        --output data/_solr/databank_clip.json
"""
from __future__ import annotations

import argparse
import json
import sys
import time
from collections import Counter
from pathlib import Path
from typing import Any

import numpy as np
from PIL import Image, ImageOps, UnidentifiedImageError

from image_retrieval.common import (
    CLIP_DIM,
    CLIP_MODEL_ID,
    DEFAULT_DATA,
    DEFAULT_IMAGES_DIR,
    DEFAULT_QRELS_DIR,
    IMAGE_FIELD,
    classify_aspect,
    filter_documents,
    load_documents,
    schema_payload,
    select_print_urls,
    url_to_cache_path,
)
from semantic.models import resolve_device


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="Embed cached Pokémon TCG card images with CLIP into Solr vec_image fields.",
    )
    parser.add_argument("--model", default=CLIP_MODEL_ID, help=f"CLIP model id (default: {CLIP_MODEL_ID})")
    parser.add_argument("--data", type=Path, default=DEFAULT_DATA, help="flattened databank.json")
    parser.add_argument("--images-dir", type=Path, default=DEFAULT_IMAGES_DIR, help="image cache directory")
    parser.add_argument("--qrels-dir", type=Path, default=DEFAULT_QRELS_DIR, help="qrels directory for --qrels-only")
    parser.add_argument("--output", type=Path, help="destination JSON (default: stdout)")
    parser.add_argument("--schema", type=Path, help="write the Solr Schema API payload to this path")
    parser.add_argument("--schema-only", action="store_true", help="write schema and exit without encoding")
    parser.add_argument("--no-store", action="store_true", help="mark vec_image as stored=false")
    parser.add_argument(
        "--qrels-only",
        action="store_true",
        help="only process cards appearing in evaluation/qrels/*.txt",
    )
    parser.add_argument("--limit", type=int, help="process only the first N selected documents")
    parser.add_argument(
        "--prints",
        choices=("first", "all"),
        default="first",
        help="prints to embed per card: first (baseline) or all (averaged) (default: first)",
    )
    parser.add_argument(
        "--preprocess",
        choices=("full", "pad", "art_crop"),
        default="full",
        help="image preprocessing mode: full (baseline), pad, or art_crop (default: full)",
    )
    parser.add_argument(
        "--keep-unembedded",
        action="store_true",
        help="keep cards without a cached image in the output JSON (without vec_image)",
    )
    parser.add_argument("--batch-size", type=int, default=32, help="CLIP encoding batch size (default: 32)")
    parser.add_argument("--device", help="torch device, e.g. cuda, cpu (default: auto)")
    return parser.parse_args()


def is_full_art(document: dict[str, Any]) -> bool:
    """Heuristic check for Full Art / Illustration Rare cards whose art fills the card."""
    tags = document.get("tags") or []
    if isinstance(tags, str):
        tags = [tags]
    lowered = {t.lower() for t in tags}
    return any(
        marker in tag
        for tag in lowered
        for marker in ("full art", "illustration rare", "special illustration")
    )


def preprocess_image(image: Image.Image, mode: str, document: dict[str, Any]) -> Image.Image:
    """Prepare a PIL image for CLIP according to ``mode``."""
    rgb = image.convert("RGB")
    if mode == "full":
        return rgb

    w, h = rgb.size
    if mode == "art_crop":
        if classify_aspect(w, h) == "portrait" and not is_full_art(document):
            # Standard Pokémon TCG artwork window sits in the upper half of the card.
            box = (int(w * 0.08), int(h * 0.12), int(w * 0.92), int(h * 0.50))
            rgb = rgb.crop(box)
        # Pad the resulting crop/full-art to square so CLIP doesn't slice off edges.
        side = max(rgb.size)
        return ImageOps.pad(rgb, (side, side), color=(0, 0, 0))

    if mode == "pad":
        side = max(w, h)
        return ImageOps.pad(rgb, (side, side), color=(0, 0, 0))

    raise ValueError(f"Unknown preprocess mode: {mode!r}")


def load_clip_model(model_id: str, device: str | None = None):
    """Load CLIP via sentence-transformers."""
    from sentence_transformers import SentenceTransformer

    model = SentenceTransformer(model_id, device=resolve_device(device))
    model.eval()
    return model


def write_json(payload: Any, path: Path | None) -> None:
    stream = path.open("w", encoding="utf-8") if path else sys.stdout
    with stream:
        json.dump(payload, stream, ensure_ascii=False, separators=(",", ":"))
        stream.write("\n")


def main() -> None:
    args = parse_args()

    if args.schema:
        write_json(schema_payload(dim=CLIP_DIM, stored=not args.no_store), args.schema)
        print(f"wrote schema -> {args.schema}", file=sys.stderr)
    if args.schema_only:
        return

    documents = load_documents(args.data)
    selected = filter_documents(
        documents,
        qrels_only=args.qrels_only,
        qrels_dir=args.qrels_dir,
        limit=args.limit,
    )
    if not selected:
        raise SystemExit("No documents selected.")

    # Resolve cached image paths per document.
    doc_paths: list[tuple[int, list[Path]]] = []
    missing_docs = 0
    for idx, doc in enumerate(selected):
        urls = select_print_urls(doc, args.prints)
        paths = [
            path
            for url in urls
            if (path := url_to_cache_path(url, args.images_dir)).exists()
        ]
        if paths:
            doc_paths.append((idx, paths))
        else:
            missing_docs += 1

    if not doc_paths:
        raise SystemExit(
            f"No cached images found in {args.images_dir}. "
            "Run `uv run python -m image_retrieval.download_images` first."
        )

    total_images = sum(len(paths) for _, paths in doc_paths)
    print(
        f"model {args.model} | {len(doc_paths)}/{len(selected)} cards with cached images "
        f"({total_images} images, {missing_docs} missing) | "
        f"prints={args.prints} preprocess={args.preprocess}",
        file=sys.stderr,
    )

    started = time.perf_counter()
    model = load_clip_model(args.model, device=args.device)

    # Encode in chunks so we never hold thousands of decoded PIL images in RAM.
    chunk_size = max(args.batch_size * 4, 64)
    flat_items: list[tuple[int, Path]] = [
        (doc_idx, path) for doc_idx, paths in doc_paths for path in paths
    ]
    vectors_by_doc: dict[int, list[np.ndarray]] = {}
    shape_counts: Counter[str] = Counter()
    corrupt_count = 0

    for start in range(0, len(flat_items), chunk_size):
        chunk = flat_items[start : start + chunk_size]
        images: list[Image.Image] = []
        valid_doc_indices: list[int] = []

        for doc_idx, path in chunk:
            try:
                with Image.open(path) as img:
                    shape_counts[classify_aspect(*img.size)] += 1
                    images.append(preprocess_image(img, args.preprocess, selected[doc_idx]))
                    valid_doc_indices.append(doc_idx)
            except (OSError, UnidentifiedImageError):
                corrupt_count += 1

        if not images:
            continue

        encoded = model.encode(
            images,
            batch_size=args.batch_size,
            normalize_embeddings=True,
            convert_to_numpy=True,
            show_progress_bar=False,
        )
        for doc_idx, vec in zip(valid_doc_indices, encoded, strict=True):
            vectors_by_doc.setdefault(doc_idx, []).append(vec)

        done = min(start + chunk_size, len(flat_items))
        print(f"  encoded {done}/{len(flat_items)} images...", file=sys.stderr)

    output_docs: list[dict[str, Any]] = []
    for idx, doc in enumerate(selected):
        vecs = vectors_by_doc.get(idx)
        if not vecs:
            if args.keep_unembedded:
                output_docs.append(doc)
            continue

        if len(vecs) == 1:
            combined = vecs[0]
        else:
            combined = np.mean(np.stack(vecs, axis=0), axis=0)
            norm = float(np.linalg.norm(combined))
            if norm > 0:
                combined = combined / norm

        if combined.shape[0] != CLIP_DIM:
            raise SystemExit(
                f"Expected {CLIP_DIM}-dim CLIP vectors, got {combined.shape[0]}."
            )

        out_doc = dict(doc)
        out_doc[IMAGE_FIELD] = np.round(combined, 6).tolist()
        output_docs.append(out_doc)

    if args.output:
        args.output.parent.mkdir(parents=True, exist_ok=True)
    write_json(output_docs, args.output)
    elapsed = time.perf_counter() - started
    print(
        f"done in {elapsed:.1f}s | embedded {len(vectors_by_doc)}/{len(selected)} cards "
        f"(corrupt={corrupt_count}, shapes={dict(shape_counts)}) -> {args.output or 'stdout'}",
        file=sys.stderr,
    )


if __name__ == "__main__":
    main()
