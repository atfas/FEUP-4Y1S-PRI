#!/usr/bin/env python3
"""Generate hypothetical cards for every evaluation query.

Reads ``evaluation/queries/*.json`` and writes one file per query to
``hyde/generated/<id>.json``::

    {"query_id": "0007", "query": "...", "information_need": "...",
     "generator": "...", "prompt_version": "v1", "temperature": 0.7,
     "generated_at": "2026-12-16", "documents": ["card 1", "card 2", ...]}

The generated files are committed, so the evaluation never calls a language
model: ``query_hyde.py`` only reads them. Run this script only to regenerate
them on purpose. Existing files are kept unless ``--overwrite`` is given.

Providers (no extra dependencies, plain HTTP):

* ``anthropic`` -- Claude API, needs ``ANTHROPIC_API_KEY`` in the environment;
* ``ollama``    -- a local Ollama server (default http://localhost:11434).

Examples::

    uv run python -m hyde.generate --provider ollama --model llama3.1
    ANTHROPIC_API_KEY=... uv run python -m hyde.generate --provider anthropic \
        --model claude-haiku-5-5 --overwrite
"""
from __future__ import annotations

import argparse
import datetime as dt
import json
import os
import sys
from pathlib import Path

import requests

from hyde.prompts import N_DOCUMENTS, PROMPT_VERSION, build_messages

PROJECT_ROOT = Path(__file__).resolve().parents[1]
QUERIES_DIR = PROJECT_ROOT / "evaluation" / "queries"
OUTPUT_DIR = PROJECT_ROOT / "hyde" / "generated"


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Generate HyDE hypothetical cards.")
    parser.add_argument("--provider", choices=("anthropic", "ollama"), required=True)
    parser.add_argument("--model", required=True, help="model name for the provider")
    parser.add_argument("--queries", type=Path, default=QUERIES_DIR)
    parser.add_argument("--out-dir", type=Path, default=OUTPUT_DIR)
    parser.add_argument("--n", type=int, default=N_DOCUMENTS, help="cards per query")
    parser.add_argument("--temperature", type=float, default=0.7)
    parser.add_argument("--ollama-url", default="http://localhost:11434")
    parser.add_argument("--overwrite", action="store_true")
    return parser.parse_args()


def call_anthropic(model: str, system: str, user: str, temperature: float) -> str:
    key = os.environ.get("ANTHROPIC_API_KEY")
    if not key:
        raise SystemExit("Set ANTHROPIC_API_KEY to use the anthropic provider.")
    response = requests.post(
        "https://api.anthropic.com/v1/messages",
        headers={
            "x-api-key": key,
            "anthropic-version": "2023-06-01",
            "content-type": "application/json",
        },
        json={
            "model": model,
            "max_tokens": 2000,
            "temperature": temperature,
            "system": system,
            "messages": [{"role": "user", "content": user}],
        },
        timeout=120,
    )
    response.raise_for_status()
    return "".join(
        block.get("text", "") for block in response.json().get("content", [])
    )


def call_ollama(url: str, model: str, system: str, user: str, temperature: float) -> str:
    response = requests.post(
        f"{url.rstrip('/')}/api/chat",
        json={
            "model": model,
            "stream": False,
            "options": {"temperature": temperature},
            "messages": [
                {"role": "system", "content": system},
                {"role": "user", "content": user},
            ],
        },
        timeout=600,
    )
    response.raise_for_status()
    return response.json()["message"]["content"]


def parse_documents(raw: str, n: int) -> list[str]:
    """Extract the JSON array of cards from the model's answer."""
    start, end = raw.find("["), raw.rfind("]")
    if start == -1 or end == -1:
        raise ValueError(f"no JSON array in the answer: {raw[:200]!r}")
    documents = [str(doc).strip() for doc in json.loads(raw[start : end + 1])]
    documents = [doc for doc in documents if doc]
    if len(documents) < n:
        raise ValueError(f"expected {n} cards, got {len(documents)}")
    return documents[:n]


def write_output(path: Path, payload: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(payload, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")


def main() -> None:
    args = parse_args()
    query_files = sorted(args.queries.glob("*.json"))
    if not query_files:
        raise SystemExit(f"No query JSON files found in {args.queries}")

    for query_file in query_files:
        out_path = args.out_dir / query_file.name
        if out_path.exists() and not args.overwrite:
            print(f"  {query_file.stem}: kept existing {out_path.name}", file=sys.stderr)
            continue

        request = json.loads(query_file.read_text(encoding="utf-8"))
        query = request["query"]
        need = request.get("information_need", "")
        system, user = build_messages(query, need, args.n)

        if args.provider == "anthropic":
            raw = call_anthropic(args.model, system, user, args.temperature)
        else:
            raw = call_ollama(args.ollama_url, args.model, system, user, args.temperature)

        write_output(
            out_path,
            {
                "query_id": query_file.stem,
                "query": query,
                "information_need": need,
                "generator": f"{args.provider}:{args.model}",
                "prompt_version": PROMPT_VERSION,
                "temperature": args.temperature,
                "generated_at": dt.date.today().isoformat(),
                "documents": parse_documents(raw, args.n),
            },
        )
        print(f"  {query_file.stem}: wrote {out_path.name}", file=sys.stderr)


if __name__ == "__main__":
    main()
