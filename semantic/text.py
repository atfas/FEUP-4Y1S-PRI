"""Build the per-facet embedding texts for a card.

The input is the *flattened* Solr document (``data/_solr/databank.json``): its
field names match the indexed schema and multi-valued fields are lists. Each
card produces up to three independent texts:

* ``gameplay`` -- the card's mechanics (rules text, attacks/abilities, trivia),
* ``species``  -- the linked Pokémon's biology and Pokédex entries,
* ``artist``   -- the linked illustrator's description and artwork text.

Empty facets return an empty string; the embedder skips those vectors.
"""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

from semantic.models import FACETS, ModelSpec, get_spec

# Fields joined, in order, for each facet. Effects come after the rules text so
# the most important gameplay content is never the first thing truncated.
FACET_FIELDS = {
    "gameplay": (
        "title",
        "name",
        "kind",
        "subtype",
        "stage",
        "type",
        "rules_text",
        "trivia",
        "tags",
    ),
    "species": (
        "pokemon__name",
        "pokemon__biology",
    ),
    "artist": (
        "prints__artist__name",
        "prints__artist__description",
        "prints__artist__artwork",
    ),
}

# Prefer the already-joined Pokédex text; fall back to the individual entries.
POKEDEX_FIELDS = ("pokemon__pokedex_text", "pokemon__pokedex_entries__entry")

# ``rules_text`` packs one "Name: effect" pair per line, repeated once per print
# of the card. Split it so identical lines collapse in ``unique_join``.
MULTILINE_FIELDS = frozenset({"rules_text"})


def as_list(value) -> list[str]:
    """Normalize a flattened Solr field to a list of strings."""
    if value is None:
        return []
    items = value if isinstance(value, (list, tuple)) else [value]
    return [str(item) for item in items if item is not None]


def unique_join(values, sep: str = " | ") -> str:
    """Strip, drop empties, and deduplicate values while preserving order."""
    seen: set[str] = set()
    cleaned: list[str] = []
    for value in values:
        text = " ".join(str(value).split())
        if not text or text in seen:
            continue
        seen.add(text)
        cleaned.append(text)
    return sep.join(cleaned)


def cap_text(text: str, limit: int) -> str:
    """Keep at most ``limit`` words; ``limit <= 0`` means no cap."""
    if not text or limit <= 0:
        return text
    words = text.split()
    if len(words) <= limit:
        return text
    return " ".join(words[:limit])


def _facet_parts(doc: dict, facet: str) -> list[str]:
    parts: list[str] = []
    for field in FACET_FIELDS[facet]:
        values = as_list(doc.get(field))
        if field in MULTILINE_FIELDS:
            for value in values:
                parts.extend(line for line in value.splitlines() if line.strip())
        else:
            parts.extend(values)

    if facet == "species":
        for field in POKEDEX_FIELDS:
            entries = as_list(doc.get(field))
            if entries:
                parts.extend(entries)
                break
    return parts


def build_facet_text(doc: dict, facet: str, cap_words: int) -> str:
    """Build one facet text for a flattened card document."""
    if facet not in FACET_FIELDS:
        raise ValueError(f"Unknown facet {facet!r}; choose one of: {', '.join(FACETS)}")
    return cap_text(unique_join(_facet_parts(doc, facet)), cap_words)


def build_all_facets(doc: dict, spec: ModelSpec) -> dict[str, str]:
    """Build every facet text for ``doc`` using the model's word caps."""
    return {
        facet: build_facet_text(doc, facet, spec.caps[facet])
        for facet in FACETS
    }


def _load_documents(path: Path) -> list[dict]:
    if not path.is_file():
        raise SystemExit(f"Missing {path}. Run `make flatten` first.")
    documents = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(documents, list):
        raise SystemExit(f"{path} must contain a JSON array of documents.")
    return documents


def main() -> None:
    parser = argparse.ArgumentParser(
        description="Inspect the facet texts generated for one card.",
    )
    parser.add_argument(
        "--input",
        type=Path,
        default=Path("data/_solr/databank.json"),
        help="flattened collection (default: data/_solr/databank.json)",
    )
    parser.add_argument("--index", type=int, default=0, help="document index")
    parser.add_argument("--id", help="document id, e.g. card:abra-151-63")
    parser.add_argument("--model", default="minilm", help="model key used for the caps")
    args = parser.parse_args()

    spec = get_spec(args.model)
    documents = _load_documents(args.input)

    if args.id:
        doc = next((item for item in documents if item.get("id") == args.id), None)
        if doc is None:
            raise SystemExit(f"Document {args.id!r} not found in {args.input}.")
    else:
        try:
            doc = documents[args.index]
        except IndexError:
            raise SystemExit(
                f"Index {args.index} is out of range (collection has {len(documents)} documents)."
            ) from None

    print(f"id: {doc.get('id')}  title: {doc.get('title')}  model: {spec.key}")
    for facet in FACETS:
        text = build_facet_text(doc, facet, spec.caps[facet])
        words = len(text.split())
        print(f"\n=== {facet} ({words} words, cap {spec.caps[facet]}) ===")
        print(text or "<empty>")


if __name__ == "__main__":
    main()
