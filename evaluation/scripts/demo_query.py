#!/usr/bin/env python3
"""Demo one query and print the top results with card image links.

Wraps ``query.py`` (the same retriever the evaluation uses): it writes a
one-query request, runs the selected system/addon, and prints the first
``--top-k`` results as ``rank score title`` followed by the first print image
link of the card.

For ``default``, ``advanced`` and ``hybrid`` the matching ``/select``
configuration is applied first (as ``evaluate.sh`` does); ``--no-apply-config``
skips that if the handler is already set up.

Examples::

    uv run python evaluation/scripts/demo_query.py --query "discard pile" --system advanced
    uv run python evaluation/scripts/demo_query.py --query "ocean" --system semantic --model minilm
    uv run python evaluation/scripts/demo_query.py --query "draw cards" --system hybrid \
        --model minilm --addon hyde
"""

import argparse
import json
import subprocess
import sys
import tempfile
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parents[2]
SCRIPTS = Path(__file__).resolve().parent

import requests

SYSTEM_CONFIG = {
    "default": PROJECT_ROOT / "solr/conf/default-system.json",
    "advanced": PROJECT_ROOT / "solr/conf/advanced-system.json",
    "hybrid": PROJECT_ROOT / "solr/conf/advanced-system.json",
}


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Demo one query with image links.")
    parser.add_argument("--query", required=True, help="query text")
    parser.add_argument("--information-need", help="optional longer description")
    parser.add_argument("--system", choices=("default", "advanced", "semantic", "hybrid"), default="advanced")
    parser.add_argument("--model", default="minilm")
    parser.add_argument("--addon", default="none", help="addon name (info_need, qe_in, qe_syn, qe_llm, hyde)")
    parser.add_argument("--strategy", choices=("fused", "mean", "solr"), default="fused")
    parser.add_argument("--fusion", choices=("max", "rrf", "weighted"), default="max")
    parser.add_argument("--hybrid-fusion", choices=("rrf", "weighted", "combmnz"), default="rrf")
    parser.add_argument("--alpha", type=float, default=0.5)
    parser.add_argument("--rrf-k", type=int, default=60)
    parser.add_argument("--candidates", type=int, default=100)
    parser.add_argument("--query-field", default="query")
    parser.add_argument("--hyde-mode", choices=("single", "mean", "mean_q"), default="mean_q")
    parser.add_argument("--top-k", type=int, default=10)
    parser.add_argument("--uri", default="http://localhost:8983/solr")
    parser.add_argument(
        "--data",
        type=Path,
        default=PROJECT_ROOT / "data/_solr/databank.json",
        help="flattened collection used for titles and image links",
    )
    parser.add_argument("--no-apply-config", action="store_true")
    parser.add_argument("--device")
    return parser.parse_args()


def solr_base(uri: str) -> str:
    base = uri.rstrip("/")
    return base[: -len("/solr")] if base.endswith("/solr") else base


def apply_config(base: str, system: str) -> None:
    path = SYSTEM_CONFIG.get(system)
    if path is None:
        return
    payload = json.loads(path.read_text(encoding="utf-8"))
    response = requests.post(f"{base}/solr/cards/config", json=payload, timeout=60)
    response.raise_for_status()
    print(f"applied {path.name} to /select", file=sys.stderr)


def first_image_link(document: dict) -> str | None:
    links = document.get("prints__image_url")
    if isinstance(links, str):
        return links
    if links:
        return links[0]
    for print_ in document.get("prints", []):
        if isinstance(print_, dict) and print_.get("image_url"):
            return print_["image_url"]
    return None


def main() -> None:
    args = parse_args()
    base = solr_base(args.uri)
    if not args.no_apply_config:
        apply_config(base, args.system)

    with tempfile.TemporaryDirectory() as directory:
        query_file = Path(directory) / "0001.json"
        request = {
            "query": args.query,
            "fields": "id,score",
            "limit": args.top_k,
            "sort": "score desc,id asc",
        }
        if args.information_need:
            request["information_need"] = args.information_need
        query_file.write_text(json.dumps(request), encoding="utf-8")

        command = [
            sys.executable,
            str(SCRIPTS / "query.py"),
            "--queries", directory,
            "--uri", args.uri,
            "--system", args.system,
            "--addon", args.addon,
            "--bm25-core", "cards",
            "--model", args.model,
            "--strategy", args.strategy,
            "--fusion", args.fusion,
            "--hybrid-fusion", args.hybrid_fusion,
            "--alpha", str(args.alpha),
            "--rrf-k", str(args.rrf_k),
            "--candidates", str(args.candidates),
            "--query-field", args.query_field,
            "--hyde-mode", args.hyde_mode,
        ]
        if args.system in ("semantic", "hybrid"):
            command += ["--core", f"cards_{args.model}"]
        if args.device:
            command += ["--device", args.device]

        print(" ".join(command), file=sys.stderr)
        process = subprocess.run(command, capture_output=True, text=True)
        if process.returncode != 0:
            sys.stderr.write(process.stderr)
            raise SystemExit(f"query failed with exit code {process.returncode}")

    documents = {}
    if args.data.is_file():
        for document in json.loads(args.data.read_text(encoding="utf-8")):
            if "id" in document:
                documents[document["id"]] = document

    results = []
    for line in process.stdout.splitlines():
        parts = line.split()
        if len(parts) >= 4:
            results.append((parts[2], float(parts[4]) if len(parts) > 4 else 0.0))
    results = results[: args.top_k]
    if not results:
        print("No results.")
        return

    print(f"\nTop {len(results)} for {args.query!r} ({args.system}/{args.addon}):\n")
    for rank, (doc_id, score) in enumerate(results, start=1):
        document = documents.get(doc_id, {})
        title = document.get("title") or doc_id
        print(f"{rank:2d}. {score:.4f}  {title}")
        link = first_image_link(document)
        print(f"    {link}" if link else "    (no image link)")


if __name__ == "__main__":
    main()
