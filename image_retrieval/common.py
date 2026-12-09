"""Shared constants and helpers for CLIP image retrieval."""
from __future__ import annotations

import hashlib
import json
import re
from pathlib import Path
from typing import Any
from urllib.parse import unquote, urlparse

PROJECT_ROOT = Path(__file__).resolve().parents[1]
DEFAULT_DATA = PROJECT_ROOT / "data" / "_solr" / "databank.json"
DEFAULT_IMAGES_DIR = PROJECT_ROOT / "data" / "_images"
DEFAULT_MANIFEST = DEFAULT_IMAGES_DIR / "manifest.json"
DEFAULT_QRELS_DIR = PROJECT_ROOT / "evaluation" / "qrels"

CLIP_MODEL_ID = "clip-ViT-B-32"
CLIP_DIM = 512
IMAGE_FIELD = "vec_image"
DEFAULT_CORE = "cards_clip"
VECTOR_TYPE = f"cardVector{CLIP_DIM}Cosine"

# Aspect ratio (width / height) threshold separating full vertical card scans
# (~0.71) from cropped artwork-only rectangles (~1.0 - 1.5).
PORTRAIT_RATIO_THRESHOLD = 0.85


def image_links(document: dict[str, Any]) -> list[str]:
    """Return deduplicated image URLs for a card document, preserving print order."""
    links = document.get("prints__image_url")
    if isinstance(links, str):
        links = [links]
    if not links:
        links = [
            print_["image_url"]
            for print_ in document.get("prints", [])
            if isinstance(print_, dict) and print_.get("image_url")
        ]
    return list(dict.fromkeys(url for url in (links or []) if url))


def select_print_urls(document: dict[str, Any], prints_mode: str = "first") -> list[str]:
    """Select image URLs for a card according to ``prints_mode`` (first | all)."""
    links = image_links(document)
    if not links:
        return []
    if prints_mode == "first":
        return [links[0]]
    if prints_mode == "all":
        return links
    raise ValueError(f"Unknown prints mode {prints_mode!r}; choose 'first' or 'all'.")


def bulbapedia_filename(url: str) -> str | None:
    """Extract the wiki filename from a Bulbapedia Special:FilePath URL."""
    marker = "/Special:FilePath/"
    if marker not in url:
        return None
    raw_name = url.split(marker, 1)[1].split("?", 1)[0]
    return unquote(raw_name).replace("_", " ").strip() or None


def url_to_cache_path(url: str, images_dir: Path = DEFAULT_IMAGES_DIR) -> Path:
    """Deterministic, filesystem-safe cache path for an image URL."""
    digest = hashlib.sha1(url.encode("utf-8")).hexdigest()[:12]
    parsed = urlparse(url)
    raw_name = unquote(Path(parsed.path).name) or "image.jpg"
    safe_name = re.sub(r"[^0-9A-Za-z._-]", "_", raw_name)
    if "." not in safe_name:
        safe_name += ".jpg"
    return images_dir / f"{digest}_{safe_name}"


def load_qrels_ids(qrels_dir: Path = DEFAULT_QRELS_DIR, *, judged_only: bool = False) -> set[str]:
    """Collect all card IDs referenced in ``evaluation/qrels/*.txt``."""
    ids: set[str] = set()
    if not qrels_dir.exists():
        return ids
    for path in sorted(qrels_dir.glob("*.txt")):
        for line in path.read_text(encoding="utf-8").splitlines():
            parts = line.split("#", 1)[0].split()
            if not parts:
                continue
            if judged_only and len(parts) < 2:
                continue
            ids.add(parts[0])
    return ids


def filter_documents(
    documents: list[dict[str, Any]],
    *,
    qrels_only: bool = False,
    qrels_dir: Path = DEFAULT_QRELS_DIR,
    limit: int | None = None,
) -> list[dict[str, Any]]:
    """Apply optional qrels subsetting and document limit."""
    selected = documents
    if qrels_only:
        qrels_ids = load_qrels_ids(qrels_dir)
        selected = [doc for doc in selected if doc.get("id") in qrels_ids]
    if limit is not None:
        selected = selected[:limit]
    return selected


def load_documents(path: Path = DEFAULT_DATA) -> list[dict[str, Any]]:
    """Load the flattened card collection JSON."""
    with path.open(encoding="utf-8") as stream:
        documents = json.load(stream)
    if not isinstance(documents, list):
        raise SystemExit(f"Expected a JSON array in {path}.")
    return documents


def classify_aspect(width: int, height: int) -> str:
    """Classify an image as a full-card portrait scan or a landscape/square art crop."""
    if height <= 0:
        return "unknown"
    ratio = width / height
    return "portrait" if ratio < PORTRAIT_RATIO_THRESHOLD else "landscape_or_square"


def schema_payload(*, dim: int = CLIP_DIM, stored: bool = True) -> dict[str, Any]:
    """Solr Schema API payload for the CLIP image vector field."""
    vector_type = f"cardVector{dim}Cosine"
    return {
        "add-field-type": [
            {
                "name": vector_type,
                "class": "solr.DenseVectorField",
                "vectorDimension": dim,
                "similarityFunction": "cosine",
                "knnAlgorithm": "hnsw",
            }
        ],
        "add-field": [
            {
                "name": IMAGE_FIELD,
                "type": vector_type,
                "indexed": True,
                "stored": stored,
                "multiValued": False,
            }
        ],
    }
