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
import re
import sys
import time
from collections import Counter
from pathlib import Path
from typing import Any

import numpy as np
from PIL import Image, ImageDraw, ImageOps, UnidentifiedImageError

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
        help="prints to embed per card: first (baseline) or all (default: first)",
    )
    parser.add_argument(
        "--print-mode",
        choices=("avg", "per_print"),
        default="avg",
        help="when --prints all: 'avg' averages print vectors into 1 doc/card; "
        "'per_print' emits 1 Solr doc per print (<card_id>::p<idx>) for max/avg score aggregation at query time (default: avg)",
    )
    parser.add_argument(
        "--preprocess",
        choices=("full", "pad", "art_crop_v1", "art_crop"),
        default="full",
        help="image preprocessing mode: full (baseline), pad, art_crop_v1 (tag-based + square pad), or art_crop (visual Full Art detector + tight box) (default: full)",
    )
    parser.add_argument(
        "--save-crops",
        type=Path,
        help="save preprocessed images into this directory for visual inspection",
    )
    parser.add_argument(
        "--save-crops-limit",
        type=int,
        default=30,
        help="max number of preprocessed images to save with --save-crops (default: 30, 0 = all)",
    )
    parser.add_argument(
        "--preview-only",
        action="store_true",
        help="only run preprocessing + --save-crops and exit without loading CLIP",
    )
    parser.add_argument(
        "--keep-unembedded",
        action="store_true",
        help="keep cards without a cached image in the output JSON (without vec_image)",
    )
    parser.add_argument("--batch-size", type=int, default=32, help="CLIP encoding batch size (default: 32)")
    parser.add_argument("--device", help="torch device, e.g. cuda, cpu (default: auto)")
    return parser.parse_args()


# Visual thresholds inside the inner lower text area (x: 18%-82%, y: 58%-80%),
# safely inside even thick e-Card yellow borders.
# A portrait card is classified as Full Art only when BOTH chrominance IQR and
# luminance IQR are high:
# - Monochrome gradients / dense black text on light cards have low chroma IQR
#   (e.g. Delcatty c7/l73, Claydol c29/l40).
# - Flat-color cards with bright stamps/watermarks have low luma IQR
#   (e.g. Pikachu 30th c148/l20, Zapdos c69/l25).
# - Real Full Art / V / Legend cards have high spread in BOTH (e.g. Galarian
#   Articuno V c93/l67, Darkrai & Cresselia LEGEND c188/l67).
FULL_ART_CHROMA_IQR_THRESHOLD = 55.0
FULL_ART_LUMA_IQR_THRESHOLD = 50.0


def full_art_metrics(image: Image.Image) -> tuple[float, float]:
    """Return ``(chroma_iqr, luma_iqr)`` for the inner lower text region."""
    arr = np.asarray(image.convert("RGB"), dtype=np.float32)
    h, w, _ = arr.shape
    y1, y2 = int(h * 0.58), int(h * 0.80)
    x1, x2 = int(w * 0.18), int(w * 0.82)
    if y2 <= y1 or x2 <= x1:
        return 0.0, 0.0
    region = arr[y1:y2, x1:x2, :].reshape(-1, 3)
    r, g, b = region[:, 0], region[:, 1], region[:, 2]
    chroma = np.stack([r - g, g - b, r - b], axis=1)
    c25, c75 = np.percentile(chroma, [25, 75], axis=0)
    chroma_iqr = float(np.max(c75 - c25))
    luma = 0.299 * r + 0.587 * g + 0.114 * b
    l25, l75 = np.percentile(luma, [25, 75])
    luma_iqr = float(l75 - l25)
    return chroma_iqr, luma_iqr


def is_full_art_visual(image: Image.Image) -> tuple[bool, float, float]:
    """Detect Full Art cards directly from image pixels (per-print)."""
    chroma_iqr, luma_iqr = full_art_metrics(image)
    is_fa = (
        chroma_iqr >= FULL_ART_CHROMA_IQR_THRESHOLD
        and luma_iqr >= FULL_ART_LUMA_IQR_THRESHOLD
    )
    return is_fa, chroma_iqr, luma_iqr


def is_full_art_tag(document: dict[str, Any]) -> bool:
    """Card-level tag heuristic used in ``art_crop_v1``."""
    tags = document.get("tags") or []
    if isinstance(tags, str):
        tags = [tags]
    lowered = {t.lower() for t in tags}
    return any(
        marker in tag
        for tag in lowered
        for marker in ("full art", "illustration rare", "special illustration")
    )


def preprocess_image(
    image: Image.Image,
    mode: str,
    document: dict[str, Any],
) -> tuple[Image.Image, str, tuple[int, int, int, int] | None]:
    """Prepare a PIL image for CLIP according to ``mode``.

    Returns ``(processed_image, decision_label, crop_box)`` where ``crop_box``
    is ``(x1, y1, x2, y2)`` in original image coordinates when cropped, else None.
    """
    rgb = image.convert("RGB")
    if mode == "full":
        return rgb, "full", None

    w, h = rgb.size
    if mode == "art_crop_v1":
        # Previous approach (kept for ablation comparison in the M3 report):
        # card-level Full Art tag check + fixed (8%-92%, 12%-50%) box + black square padding.
        box = None
        decision = "landscape" if classify_aspect(w, h) != "portrait" else "fullart"
        if classify_aspect(w, h) == "portrait" and not is_full_art_tag(document):
            box = (int(w * 0.08), int(h * 0.12), int(w * 0.92), int(h * 0.50))
            rgb = rgb.crop(box)
            decision = "cropped"
        side = max(rgb.size)
        return ImageOps.pad(rgb, (side, side), color=(0, 0, 0)), decision, box

    if mode == "art_crop":
        if classify_aspect(w, h) != "portrait":
            return rgb, "landscape", None
        is_fa, chroma_iqr, luma_iqr = is_full_art_visual(rgb)
        if is_fa:
            return rgb, f"fullart_c{int(chroma_iqr)}_l{int(luma_iqr)}", None
        # Standard bordered card: crop to the illustration rectangle.
        # Trainer cards have both the TRAINER banner and card title above the art.
        if str(document.get("kind", "")).lower() == "trainer":
            box = (int(w * 0.085), int(h * 0.18), int(w * 0.915), int(h * 0.52))
        else:
            box = (int(w * 0.085), int(h * 0.11), int(w * 0.915), int(h * 0.475))
        return rgb.crop(box), "cropped", box

    if mode == "pad":
        side = max(w, h)
        return ImageOps.pad(rgb, (side, side), color=(0, 0, 0)), "padded", None

    raise ValueError(f"Unknown preprocess mode: {mode!r}")


def make_comparison_preview(
    original: Image.Image,
    processed: Image.Image,
    crop_box: tuple[int, int, int, int] | None,
) -> Image.Image:
    """Build a side-by-side image: original card (with red crop box) | result."""
    left = original.convert("RGB").copy()
    if crop_box is not None:
        draw = ImageDraw.Draw(left)
        thickness = max(2, min(left.size) // 100)
        draw.rectangle(crop_box, outline=(255, 40, 40), width=thickness)

    target_h = left.height
    right = processed.convert("RGB")
    # Scale right image to fit nicely beside the full card without upscaling wildly.
    scale = min(1.0, target_h / max(1, right.height))
    if right.width > left.width:
        scale = min(scale, left.width / right.width)
    if scale < 1.0:
        right = right.resize(
            (max(1, int(right.width * scale)), max(1, int(right.height * scale))),
            Image.Resampling.LANCZOS,
        )

    gap = 12
    canvas = Image.new("RGB", (left.width + gap + right.width, target_h), color=(30, 30, 30))
    canvas.paste(left, (0, 0))
    y_offset = (target_h - right.height) // 2
    canvas.paste(right, (left.width + gap, y_offset))
    return canvas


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

    # Resolve cached image paths (and their original URLs) per document.
    doc_paths: list[tuple[int, list[tuple[str, Path]]]] = []
    missing_docs = 0
    for idx, doc in enumerate(selected):
        urls = select_print_urls(doc, args.prints)
        entries = [
            (url, path)
            for url in urls
            if (path := url_to_cache_path(url, args.images_dir)).exists()
        ]
        if entries:
            doc_paths.append((idx, entries))
        else:
            missing_docs += 1

    if not doc_paths:
        raise SystemExit(
            f"No cached images found in {args.images_dir}. "
            "Run `uv run python -m image_retrieval.download_images` first."
        )

    total_images = sum(len(entries) for _, entries in doc_paths)
    print(
        f"model {args.model} | {len(doc_paths)}/{len(selected)} cards with cached images "
        f"({total_images} images, {missing_docs} missing) | "
        f"prints={args.prints} print_mode={args.print_mode} preprocess={args.preprocess}",
        file=sys.stderr,
    )

    started = time.perf_counter()
    if args.save_crops:
        args.save_crops.mkdir(parents=True, exist_ok=True)

    # Encode in chunks so we never hold thousands of decoded PIL images in RAM.
    chunk_size = max(args.batch_size * 4, 64)
    flat_items: list[tuple[int, int, str, Path]] = [
        (doc_idx, print_idx, url, path)
        for doc_idx, entries in doc_paths
        for print_idx, (url, path) in enumerate(entries)
    ]
    vectors_by_doc: dict[int, list[tuple[int, str, np.ndarray]]] = {}
    shape_counts: Counter[str] = Counter()
    decision_counts: Counter[str] = Counter()
    corrupt_count = 0
    saved_crops = 0

    model = None if args.preview_only else load_clip_model(args.model, device=args.device)

    for start in range(0, len(flat_items), chunk_size):
        chunk = flat_items[start : start + chunk_size]
        images: list[Image.Image] = []
        valid_meta: list[tuple[int, int, str]] = []

        for doc_idx, print_idx, url, path in chunk:
            try:
                with Image.open(path) as img:
                    shape_counts[classify_aspect(*img.size)] += 1
                    processed, decision, crop_box = preprocess_image(img, args.preprocess, selected[doc_idx])
                    decision_bucket = decision.split("_", 1)[0]
                    decision_counts[decision_bucket] += 1
                    if args.save_crops and (
                        args.save_crops_limit == 0 or saved_crops < args.save_crops_limit
                    ):
                        safe_id = re.sub(
                            r"[^0-9A-Za-z_-]", "_", str(selected[doc_idx].get("id", f"doc_{doc_idx}"))
                        )
                        suffix = f"_p{print_idx}" if args.prints == "all" else ""
                        out_crop = args.save_crops / f"{decision}_{safe_id}{suffix}.jpg"
                        preview = make_comparison_preview(img, processed, crop_box)
                        preview.save(out_crop, format="JPEG", quality=90)
                        saved_crops += 1
                    if not args.preview_only:
                        images.append(processed)
                        valid_meta.append((doc_idx, print_idx, url))
            except (OSError, UnidentifiedImageError):
                corrupt_count += 1

        if args.preview_only or not images:
            continue

        assert model is not None
        encoded = model.encode(
            images,
            batch_size=args.batch_size,
            normalize_embeddings=True,
            convert_to_numpy=True,
            show_progress_bar=False,
        )
        for (doc_idx, print_idx, url), vec in zip(valid_meta, encoded, strict=True):
            vectors_by_doc.setdefault(doc_idx, []).append((print_idx, url, vec))

        done = min(start + chunk_size, len(flat_items))
        print(f"  encoded {done}/{len(flat_items)} images...", file=sys.stderr)

    if args.preview_only:
        elapsed = time.perf_counter() - started
        print(
            f"preview done in {elapsed:.1f}s | saved {saved_crops} image(s) -> {args.save_crops} | "
            f"decisions={dict(decision_counts)} shapes={dict(shape_counts)} corrupt={corrupt_count}",
            file=sys.stderr,
        )
        return

    output_docs: list[dict[str, Any]] = []
    for idx, doc in enumerate(selected):
        entries = vectors_by_doc.get(idx)
        if not entries:
            if args.keep_unembedded:
                output_docs.append(doc)
            continue

        if args.print_mode == "per_print" and args.prints == "all":
            for print_idx, url, vec in entries:
                if vec.shape[0] != CLIP_DIM:
                    raise SystemExit(f"Expected {CLIP_DIM}-dim CLIP vectors, got {vec.shape[0]}.")
                out_doc = dict(doc)
                out_doc["id"] = f"{doc['id']}::p{print_idx}"
                out_doc["prints__image_url"] = [url]
                out_doc[IMAGE_FIELD] = np.round(vec, 6).tolist()
                output_docs.append(out_doc)
            continue

        vecs = [vec for _, _, vec in entries]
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
        f"-> {len(output_docs)} Solr docs (corrupt={corrupt_count}, shapes={dict(shape_counts)}, "
        f"decisions={dict(decision_counts)}) -> {args.output or 'stdout'}",
        file=sys.stderr,
    )


if __name__ == "__main__":
    main()
