# Image Retrieval & Multimodal Fusion (CLIP)

Milestone 3 individual exploration: visual retrieval over Pokémon TCG card scans
using `clip-ViT-B-32` (512-dim cosine vectors in Solr), plus multimodal fusion
with the text semantic cores (`cards_minilm`, `cards_gemma1`, `cards_gemma2`).

## Baseline vs. Planned Ablations

| setting | baseline (default) | follow-up ablations |
|---|---|---|
| Prints per card (`--prints`) | `first` (1st print only) | `all` (L2-normalized average across prints) |
| Preprocessing (`--preprocess`) | `full` (raw full image) | `pad` (letterbox to square), `art_crop` (artwork box for non-Full-Art portrait scans) |
| Retrieval mode | Pure CLIP (`SYSTEM=clip`) | Multimodal fusion (`SYSTEM=multimodal`, RRF or min-max weighted) |

## Quick start (qrels subset first)

Run on the cards referenced in `evaluation/qrels/` before expanding to all 13,972 cards:

```bash
# 1. Download 1st-print images for qrels cards (resumable cache in data/_images/)
make clip-download QRELS_ONLY=1

# 2. Embed full images with clip-ViT-B-32 -> data/_solr/databank_clip.json + clip_schema.json
make clip-embed QRELS_ONLY=1

# 3. Index into Solr core `cards_clip`
make clip-start

# 4. Query with per-result diagnostics (--explain)
make clip-query Q="realistic style" EXPLAIN=1
make clip-query Q="realistic style" TEXT_MODEL=minilm FUSION=rrf IMAGE_WEIGHT=0.5 EXPLAIN=1

# 5. Evaluate with trec_eval (also writes explain.json per query)
make evaluate SYSTEM=clip
make evaluate SYSTEM=multimodal MODEL=minilm FUSION=rrf IMAGE_WEIGHT=0.5
```

## Full corpus expansion

Drop `QRELS_ONLY=1` (already-cached images in `data/_images/` are automatically reused):

```bash
make clip-download
make clip-embed
make clip-start
```

## Understanding *why* results happen

- `data/_images/manifest.json` records `width`, `height`, `aspect_ratio`, and
  `shape` (`portrait` full card vs. `landscape_or_square` artwork rectangle) for
  every downloaded image.
- Pass `EXPLAIN=1` to `make clip-query` (or inspect
  `evaluation/output/clip/explain.json` and
  `evaluation/output/multimodal_<model>/explain.json`) to see each hit's image
  rank, raw CLIP cosine score, text rank, text score, matched facets, artist,
  and image shape.
- Compare `PREPROCESS=full` vs `PREPROCESS=pad` vs `PREPROCESS=art_crop` and
  sweep `IMAGE_WEIGHT` (`0.25`, `0.5`, `0.75`) to analyze where visual features
  help (e.g., art style / visual scenes) vs. hurt (e.g., pure card-mechanics
  queries like `"discard pile"`).
