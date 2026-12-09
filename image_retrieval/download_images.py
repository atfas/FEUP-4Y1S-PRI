"""Resumable, polite image downloader for Bulbapedia Pokémon TCG card scans.

Reads ``data/_solr/databank.json``, extracts each card's image URL(s)
(default: first print only), resolves Bulbapedia ``Special:FilePath`` URLs in
batches of 50 via the MediaWiki ``imageinfo`` API, downloads missing images into
``data/_images/``, and writes ``data/_images/manifest.json`` with image
dimensions and aspect-ratio classification (portrait full card vs. landscape
artwork rectangle).

Examples::

    # fast subset: only cards present in evaluation/qrels/
    uv run python -m image_retrieval.download_images --qrels-only

    # smoke test: first 50 cards
    uv run python -m image_retrieval.download_images --limit 50

    # full collection (first print per card, resumable)
    uv run python -m image_retrieval.download_images
"""
from __future__ import annotations

import argparse
import json
import sys
import time
from collections import Counter
from pathlib import Path
from typing import Any

import requests
from PIL import Image, UnidentifiedImageError

from image_retrieval.common import (
    DEFAULT_DATA,
    DEFAULT_IMAGES_DIR,
    DEFAULT_MANIFEST,
    DEFAULT_QRELS_DIR,
    bulbapedia_filename,
    classify_aspect,
    filter_documents,
    load_documents,
    select_print_urls,
    url_to_cache_path,
)

API = "https://bulbapedia.bulbagarden.net/w/api.php"
HEADERS = {"User-Agent": "Academic_Information_Project/0.1 (up202304387@g.uporto.pt)"}
API_BATCH = 50


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="Download card images from Bulbapedia into a resumable local cache.",
    )
    parser.add_argument("--data", type=Path, default=DEFAULT_DATA, help="flattened databank.json")
    parser.add_argument("--images-dir", type=Path, default=DEFAULT_IMAGES_DIR, help="image cache directory")
    parser.add_argument("--manifest", type=Path, default=DEFAULT_MANIFEST, help="manifest JSON output path")
    parser.add_argument("--qrels-dir", type=Path, default=DEFAULT_QRELS_DIR, help="qrels directory for --qrels-only")
    parser.add_argument(
        "--qrels-only",
        action="store_true",
        help="only download images for cards appearing in evaluation/qrels/*.txt",
    )
    parser.add_argument("--limit", type=int, help="process only the first N selected documents")
    parser.add_argument(
        "--prints",
        choices=("first", "all"),
        default="first",
        help="which print images to download per card (default: first)",
    )
    parser.add_argument(
        "--delay",
        type=float,
        default=0.5,
        help="seconds to wait between image downloads (default: 0.5)",
    )
    parser.add_argument(
        "--api-delay",
        type=float,
        default=2.0,
        help="seconds to wait between MediaWiki API batch calls (default: 2.0)",
    )
    parser.add_argument(
        "--retries",
        type=int,
        default=5,
        help="max retry attempts on HTTP 429/5xx (default: 5)",
    )
    return parser.parse_args()


def load_manifest(path: Path) -> dict[str, dict[str, Any]]:
    if not path.exists():
        return {}
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else {}
    except (OSError, json.JSONDecodeError):
        return {}


def save_manifest(path: Path, manifest: dict[str, dict[str, Any]]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(path.suffix + ".tmp")
    tmp.write_text(json.dumps(manifest, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    tmp.replace(path)


def inspect_image(path: Path) -> tuple[int, int] | None:
    """Verify an image file is readable and return (width, height), or None."""
    if not path.exists() or path.stat().st_size == 0:
        return None
    try:
        with Image.open(path) as img:
            img.verify()
        with Image.open(path) as img:
            return img.size
    except (OSError, UnidentifiedImageError):
        return None


def resolve_bulbapedia_urls(
    session: requests.Session,
    urls: list[str],
    *,
    api_delay: float,
    retries: int,
) -> dict[str, str]:
    """Resolve Bulbapedia Special:FilePath URLs to direct CDN URLs in batches of 50."""
    by_filename: dict[str, list[str]] = {}
    for url in urls:
        fname = bulbapedia_filename(url)
        if fname:
            by_filename.setdefault(fname, []).append(url)

    filenames = list(by_filename)
    resolved: dict[str, str] = {}
    if not filenames:
        return resolved

    total_batches = (len(filenames) + API_BATCH - 1) // API_BATCH
    print(f"Resolving {len(filenames)} Bulbapedia file URL(s) in {total_batches} API batch(es)...", file=sys.stderr)

    for start in range(0, len(filenames), API_BATCH):
        batch = filenames[start : start + API_BATCH]
        titles = "|".join(f"File:{name}" for name in batch)
        params = {
            "action": "query",
            "titles": titles,
            "prop": "imageinfo",
            "iiprop": "url",
            "redirects": 1,
            "format": "json",
            "formatversion": 2,
            "maxlag": 5,
        }
        data = None
        for attempt in range(retries):
            try:
                resp = session.get(API, params=params, timeout=30)
            except requests.RequestException as exc:
                wait = 5 * (2**attempt)
                print(f"  API error ({exc}), retrying in {wait}s...", file=sys.stderr)
                time.sleep(wait)
                continue
            if resp.status_code in (429, 500, 502, 503, 504):
                try:
                    wait = int(resp.headers.get("Retry-After", ""))
                except ValueError:
                    wait = 5 * (2**attempt)
                print(f"  API HTTP {resp.status_code}, waiting {wait}s...", file=sys.stderr)
                time.sleep(wait)
                continue
            resp.raise_for_status()
            payload = resp.json()
            if payload.get("error", {}).get("code") == "maxlag":
                time.sleep(5)
                continue
            data = payload
            break

        if not data or "query" not in data:
            continue

        query = data["query"]
        norm = {n["from"]: n["to"] for n in query.get("normalized", [])}
        redir = {r["from"]: r["to"] for r in query.get("redirects", [])}
        direct_by_title: dict[str, str] = {}
        for page in query.get("pages", []):
            info = page.get("imageinfo")
            if info and info[0].get("url"):
                direct_by_title[page["title"]] = info[0]["url"]

        for name in batch:
            title = f"File:{name}"
            title = norm.get(title, title)
            title = redir.get(title, title)
            direct_url = direct_by_title.get(title)
            if direct_url:
                for orig_url in by_filename[name]:
                    resolved[orig_url] = direct_url

        if start + API_BATCH < len(filenames):
            time.sleep(api_delay)

    print(f"Resolved {len(resolved)}/{len(urls)} URL(s) via MediaWiki API.", file=sys.stderr)
    return resolved


def download_one(
    session: requests.Session,
    download_url: str,
    dest: Path,
    *,
    retries: int,
) -> tuple[bool, str]:
    """Download a single image atomically. Returns (ok, error_message)."""
    dest.parent.mkdir(parents=True, exist_ok=True)
    tmp = dest.with_suffix(dest.suffix + ".part")

    for attempt in range(retries):
        try:
            resp = session.get(download_url, timeout=30, stream=True)
        except requests.RequestException as exc:
            wait = min(60, 2 * (2**attempt))
            if attempt + 1 == retries:
                return False, str(exc)
            time.sleep(wait)
            continue

        if resp.status_code in (429, 500, 502, 503, 504):
            try:
                wait = int(resp.headers.get("Retry-After", ""))
            except ValueError:
                wait = min(60, 4 * (2**attempt))
            if attempt + 1 == retries:
                return False, f"HTTP {resp.status_code}"
            time.sleep(wait)
            continue

        if resp.status_code != 200:
            return False, f"HTTP {resp.status_code}"

        try:
            with tmp.open("wb") as out:
                for chunk in resp.iter_content(chunk_size=65536):
                    if chunk:
                        out.write(chunk)
        except OSError as exc:
            tmp.unlink(missing_ok=True)
            return False, str(exc)

        if inspect_image(tmp) is None:
            tmp.unlink(missing_ok=True)
            return False, "downloaded content is not a valid image"

        tmp.replace(dest)
        return True, ""

    return False, "exceeded retries"


def main() -> None:
    args = parse_args()
    documents = load_documents(args.data)
    selected = filter_documents(
        documents,
        qrels_only=args.qrels_only,
        qrels_dir=args.qrels_dir,
        limit=args.limit,
    )
    if not selected:
        raise SystemExit("No documents selected.")

    urls_to_fetch: list[str] = []
    seen_urls: set[str] = set()
    cards_without_url = 0
    for doc in selected:
        urls = select_print_urls(doc, args.prints)
        if not urls:
            cards_without_url += 1
            continue
        for url in urls:
            if url not in seen_urls:
                seen_urls.add(url)
                urls_to_fetch.append(url)

    print(
        f"Selected {len(selected)} cards ({cards_without_url} without image URLs) -> "
        f"{len(urls_to_fetch)} unique image URL(s) [prints={args.prints}]",
        file=sys.stderr,
    )

    manifest = load_manifest(args.manifest)
    args.images_dir.mkdir(parents=True, exist_ok=True)

    # Check what is already cached locally.
    missing_urls: list[str] = []
    cached_count = 0
    for url in urls_to_fetch:
        dest = url_to_cache_path(url, args.images_dir)
        size = inspect_image(dest)
        if size is not None:
            w, h = size
            manifest[url] = {
                "path": str(dest.relative_to(args.images_dir)),
                "status": "ok",
                "width": w,
                "height": h,
                "aspect_ratio": round(w / h, 4) if h else None,
                "shape": classify_aspect(w, h),
            }
            cached_count += 1
        else:
            missing_urls.append(url)

    print(f"Already cached: {cached_count} | To download: {len(missing_urls)}", file=sys.stderr)

    session = requests.Session()
    session.headers.update(HEADERS)

    resolved = (
        resolve_bulbapedia_urls(
            session,
            missing_urls,
            api_delay=args.api_delay,
            retries=args.retries,
        )
        if missing_urls
        else {}
    )

    downloaded = 0
    failed = 0
    for idx, url in enumerate(missing_urls, start=1):
        dest = url_to_cache_path(url, args.images_dir)
        target_url = resolved.get(url, url)
        ok, err = download_one(session, target_url, dest, retries=args.retries)
        if not ok and target_url != url:
            # Fallback to original Special:FilePath URL if direct URL failed.
            ok, err = download_one(session, url, dest, retries=args.retries)

        if ok:
            size = inspect_image(dest)
            assert size is not None
            w, h = size
            manifest[url] = {
                "path": str(dest.relative_to(args.images_dir)),
                "status": "ok",
                "width": w,
                "height": h,
                "aspect_ratio": round(w / h, 4) if h else None,
                "shape": classify_aspect(w, h),
            }
            downloaded += 1
        else:
            manifest[url] = {
                "path": str(dest.relative_to(args.images_dir)),
                "status": "failed",
                "error": err,
            }
            failed += 1
            print(f"  [{idx}/{len(missing_urls)}] FAILED {url}: {err}", file=sys.stderr)

        if idx % 25 == 0 or idx == len(missing_urls):
            save_manifest(args.manifest, manifest)
            print(
                f"  progress {idx}/{len(missing_urls)} | downloaded={downloaded} failed={failed}",
                file=sys.stderr,
            )
        if args.delay > 0 and idx < len(missing_urls):
            time.sleep(args.delay)

    save_manifest(args.manifest, manifest)

    shapes = Counter(
        manifest[url].get("shape", "unknown")
        for url in urls_to_fetch
        if manifest.get(url, {}).get("status") == "ok"
    )
    print(
        f"Done. ok={cached_count + downloaded}/{len(urls_to_fetch)} "
        f"(cached={cached_count}, new={downloaded}, failed={failed}) | "
        f"shapes={dict(shapes)} -> {args.manifest}",
        file=sys.stderr,
    )


if __name__ == "__main__":
    main()
