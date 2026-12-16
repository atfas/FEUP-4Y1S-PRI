"""Prompt used to generate hypothetical cards for HyDE.

HyDE (Gao et al., 2023) asks a language model to write a document that would
answer the query, embeds that document and searches with its vector instead of
the query vector. The generated document may be wrong in its details; what
matters is that it is written like the documents in the collection.

The prompt only sees the query and its information need, never the relevance
judgments or any card judged for that query. Its output imitates the text that
``semantic/text.py`` embeds for the ``gameplay`` facet ("Name | kind | stage |
type | Attack: effect"), optionally followed by one sentence about the Pokémon's
habitat or appearance, so that the hypothetical card lands close to the real
cards in the embedding space.
"""
from __future__ import annotations

PROMPT_VERSION = "v1"

# Number of hypothetical cards written per query. HyDE averages several samples
# so that no single hallucinated detail dominates the query vector.
N_DOCUMENTS = 5

SYSTEM_PROMPT = """\
You write hypothetical Pokémon Trading Card Game cards for a search engine.
Given a search query and the information need behind it, write cards that
would be a perfect answer. The cards do not have to exist: invent names and
numbers freely, but use the exact wording style of real card text."""

USER_TEMPLATE = """\
Search query: {query}
Information need: {information_need}

Write {n} different hypothetical cards that answer this need. Vary the card
kind (Pokémon, Trainer or Energy) and the mechanics when the need allows it.

Format each card on a single line, with fields separated by " | ":
Name | kind | stage or trainer subtype | type | Attack or Ability name: effect text

- kind is one of: pokemon, trainer, energy.
- Write effect text in the official style, e.g. "Once during your turn, you
  may ...", "Search your deck for ...", "Then, shuffle your deck.",
  "Discard an Energy from ...".
- If the need is about the Pokémon itself (where it lives, what it looks like)
  or about its artwork, append one more " | " field with one sentence
  describing it, as an encyclopedia would.

Answer with a JSON array of {n} strings and nothing else."""


def build_messages(query: str, information_need: str, n: int = N_DOCUMENTS) -> tuple[str, str]:
    """Return the (system, user) prompt pair for one query."""
    user = USER_TEMPLATE.format(
        query=query,
        information_need=information_need or query,
        n=n,
    )
    return SYSTEM_PROMPT, user
