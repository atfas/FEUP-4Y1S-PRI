"""Model registry and encoding helpers for semantic search.

This module is the single source of truth for:

* the Hugging Face model id and embedding dimension,
* the model's query/document prompt names (asymmetric encoding),
* the per-facet text caps,
* the Solr field names and ``DenseVectorField`` schema payload.

Only :func:`load_model` imports ``sentence-transformers``, so the registry can be
used by schema and text tooling without loading torch.
"""
from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from typing import Any

FACETS = ("gameplay", "species", "artist")
SOLR_FIELDS = {facet: f"vec_{facet}" for facet in FACETS}
# Mean of the facet vectors that exist for a document, renormalised. Lets a
# query search one combined representation instead of fusing three lists.
MEAN_FIELD = "vec_mean"


@dataclass(frozen=True)
class ModelSpec:
    """Everything the embedding and query scripts need to know about a model."""

    key: str
    hf_id: str
    dim: int
    max_seq_length: int
    batch_size: int
    query_prompt: str | None
    doc_prompt: str | None
    caps: dict[str, int]
    notes: str = ""

    @property
    def vector_type(self) -> str:
        """Solr field-type name; one per dimension."""
        return f"cardVector{self.dim}Cosine"

    @property
    def core(self) -> str:
        """Default Solr core for this model."""
        return f"cards_{self.key}"


MODELS: dict[str, ModelSpec] = {
    "minilm": ModelSpec(
        key="minilm",
        hf_id="sentence-transformers/all-MiniLM-L6-v2",
        dim=384,
        max_seq_length=256,
        batch_size=64,
        query_prompt=None,
        doc_prompt=None,
        caps={"gameplay": 200, "species": 125, "artist": 125},
        notes="Small English model; fastest baseline.",
    ),
    "gemma1": ModelSpec(
        key="gemma1",
        hf_id="google/embeddinggemma-300m",
        dim=768,
        max_seq_length=2048,
        batch_size=16,
        query_prompt="query",
        doc_prompt="document",
        caps={"gameplay": 1000, "species": 500, "artist": 500},
        notes="Gated: accept the license on Hugging Face and run `hf auth login`.",
    ),
    "gemma2": ModelSpec(
        key="gemma2",
        hf_id="google/embeddinggemma-2",
        dim=768,
        max_seq_length=8192,
        batch_size=8,
        query_prompt="query",
        doc_prompt="document",
        caps={"gameplay": 1200, "species": 600, "artist": 500},
        notes="Apache 2.0; 740M multimodal model, text backbone used here.",
    ),
}

MODEL_KEYS = tuple(MODELS)


def get_spec(key: str) -> ModelSpec:
    """Return the registry entry for ``key`` or fail with the available keys."""
    try:
        return MODELS[key]
    except KeyError:
        choices = ", ".join(MODEL_KEYS)
        raise ValueError(f"Unknown model {key!r}; choose one of: {choices}") from None


def resolve_device(device: str | None = None) -> str:
    """Resolve ``None``/``auto`` to cuda when available, otherwise cpu."""
    if device and device != "auto":
        return device
    try:
        import torch
    except ImportError:
        return "cpu"
    return "cuda" if torch.cuda.is_available() else "cpu"


def load_model(key: str, device: str | None = None):
    """Load a ``SentenceTransformer`` with the registry's max sequence length."""
    spec = get_spec(key)
    from sentence_transformers import SentenceTransformer

    model = SentenceTransformer(spec.hf_id, device=resolve_device(device))
    model.max_seq_length = spec.max_seq_length
    model.eval()
    return model


def prompt_name(model: Any, spec: ModelSpec, kind: str) -> str | None:
    """Return the model prompt to use for ``kind`` ("query" or "document").

    Models without prompts (MiniLM) return ``None``. If a prompt name is
    configured but the loaded model does not define it, fall back to no prompt
    and emit a warning instead of failing the run.
    """
    name = spec.query_prompt if kind == "query" else spec.doc_prompt
    if not name:
        return None
    prompts = getattr(model, "prompts", None) or {}
    if name not in prompts:
        import logging

        logging.getLogger(__name__).warning(
            "Model %s does not define prompt %r; encoding without a prompt.",
            spec.hf_id,
            name,
        )
        return None
    return name


def encode(
    model: Any,
    spec: ModelSpec,
    texts: Sequence[str],
    *,
    kind: str,
    batch_size: int | None = None,
    show_progress_bar: bool = True,
    normalize: bool = True,
):
    """Batch-encode texts with the correct prompt and normalization."""
    if not texts:
        import numpy as np

        return np.empty((0, spec.dim), dtype="float32")

    kwargs: dict[str, Any] = {
        "batch_size": batch_size or spec.batch_size,
        "normalize_embeddings": normalize,
        "convert_to_numpy": True,
        "show_progress_bar": show_progress_bar,
    }
    prompt = prompt_name(model, spec, kind)
    if prompt:
        kwargs["prompt_name"] = prompt
    return model.encode(texts, **kwargs)


def schema_payload(spec: ModelSpec, *, stored: bool = True) -> dict[str, Any]:
    """Solr Schema API commands for the facet vector fields and their mean."""
    return {
        "add-field-type": [
            {
                "name": spec.vector_type,
                "class": "solr.DenseVectorField",
                "vectorDimension": spec.dim,
                "similarityFunction": "cosine",
                "knnAlgorithm": "hnsw",
            }
        ],
        "add-field": [
            {
                "name": field,
                "type": spec.vector_type,
                "indexed": True,
                "stored": stored,
                "multiValued": False,
            }
            for field in (*SOLR_FIELDS.values(), MEAN_FIELD)
        ],
    }


def describe(spec: ModelSpec) -> str:
    """One-line human-readable summary."""
    return (
        f"{spec.key}: {spec.hf_id} "
        f"({spec.dim}d, max {spec.max_seq_length} tokens) -> core {spec.core}"
    )


if __name__ == "__main__":
    for model_spec in MODELS.values():
        print(describe(model_spec))
        if model_spec.notes:
            print(f"  {model_spec.notes}")
