#!/usr/bin/env python3
"""Run the evaluation for every system and plot the results.

One ``make evaluate`` runs per registered system (each evaluation covers every
query in ``evaluation/queries/``, and ``trec_eval`` reports per-query metrics),
then each registered graph is rendered to an image under
``evaluation/output/graphs/``.

Adding a graph is one decorated function::

    @graph("recall_by_query", "Recall@10 for each query.")
    def recall_by_query(metrics, out_dir):
        plot_metric_by_query(metrics, out_dir / "recall_by_query.png",
                             "Recall@10 by query", "recall_10")

``metrics`` is ``{system_label: {metric: {query_id: value}}}`` where the
aggregate over all queries is stored under the ``"all"`` key.

Examples::

    uv run python evaluation/scripts/eval_graphs.py                 # run + plot
    uv run python evaluation/scripts/eval_graphs.py --no-run        # reuse snapshots
    uv run python evaluation/scripts/eval_graphs.py --systems default advanced
    uv run python evaluation/scripts/eval_graphs.py --queries 0003 0004
    uv run python evaluation/scripts/eval_graphs.py --list-graphs
"""

from __future__ import annotations

import argparse
import json
import subprocess
import sys
from dataclasses import dataclass
from pathlib import Path
from typing import Callable

PROJECT_ROOT = Path(__file__).resolve().parents[2]
DEFAULT_OUTPUT_DIR = PROJECT_ROOT / "evaluation" / "output" / "graphs"

Metrics = dict[str, dict[str, dict[str, float]]]
GraphFn = Callable[[Metrics, Path], None]


@dataclass(frozen=True)
class System:
    """One evaluated system.

    ``make_args`` are passed to ``make evaluate``; ``output`` is where
    ``evaluate.sh`` writes ``metrics.txt`` for that configuration.
    """

    label: str
    make_args: dict[str, str]
    output: Path


# Add systems here. Semantic models share the output directory of their model
# because evaluate.sh keys it on SYSTEM and MODEL only, so each run is captured
# as a snapshot before the next strategy overwrites it.
SYSTEMS: list[System] = [
    System("default", {"SYSTEM": "default"}, PROJECT_ROOT / "evaluation/output/default"),
    System("advanced", {"SYSTEM": "advanced"}, PROJECT_ROOT / "evaluation/output/advanced"),
    System(
        "semantic_minilm_fused",
        {"SYSTEM": "semantic", "MODEL": "minilm", "STRATEGY": "fused"},
        PROJECT_ROOT / "evaluation/output/semantic_minilm",
    ),
    System(
        "semantic_minilm_mean",
        {"SYSTEM": "semantic", "MODEL": "minilm", "STRATEGY": "mean"},
        PROJECT_ROOT / "evaluation/output/semantic_minilm",
    ),
    System(
        "semantic_minilm_solr",
        {"SYSTEM": "semantic", "MODEL": "minilm", "STRATEGY": "solr"},
        PROJECT_ROOT / "evaluation/output/semantic_minilm",
    ),
    System(
        "semantic_gemma2_fused",
        {"SYSTEM": "semantic", "MODEL": "gemma2", "STRATEGY": "fused"},
        PROJECT_ROOT / "evaluation/output/semantic_gemma2",
    ),
    System(
        "semantic_gemma2_mean",
        {"SYSTEM": "semantic", "MODEL": "gemma2", "STRATEGY": "mean"},
        PROJECT_ROOT / "evaluation/output/semantic_gemma2",
    ),
    System(
        "semantic_gemma2_solr",
        {"SYSTEM": "semantic", "MODEL": "gemma2", "STRATEGY": "solr"},
        PROJECT_ROOT / "evaluation/output/semantic_gemma2",
    ),
    System(
        "hybrid_minilm_rrf",
        {"SYSTEM": "hybrid", "MODEL": "minilm", "HYBRID_FUSION": "rrf"},
        PROJECT_ROOT / "evaluation/output/hybrid_minilm_rrf",
    ),
    System(
        "hybrid_minilm_weighted",
        {"SYSTEM": "hybrid", "MODEL": "minilm", "HYBRID_FUSION": "weighted", "HYBRID_ALPHA": "0.5"},
        PROJECT_ROOT / "evaluation/output/hybrid_minilm_weighted",
    ),
    System(
        "hybrid_minilm_combmnz",
        {"SYSTEM": "hybrid", "MODEL": "minilm", "HYBRID_FUSION": "combmnz"},
        PROJECT_ROOT / "evaluation/output/hybrid_minilm_combmnz",
    ),
    System(
        "hyde_minilm_single",
        {"SYSTEM": "hyde", "MODEL": "minilm", "HYDE_MODE": "single"},
        PROJECT_ROOT / "evaluation/output/hyde_minilm_single",
    ),
    System(
        "hyde_minilm_mean",
        {"SYSTEM": "hyde", "MODEL": "minilm", "HYDE_MODE": "mean"},
        PROJECT_ROOT / "evaluation/output/hyde_minilm_mean",
    ),
    System(
        "hyde_minilm_mean_q",
        {"SYSTEM": "hyde", "MODEL": "minilm", "HYDE_MODE": "mean_q"},
        PROJECT_ROOT / "evaluation/output/hyde_minilm_mean_q",
    ),
]

# name -> (description, function)
GRAPHS: dict[str, tuple[str, GraphFn]] = {}


def graph(name: str, description: str = "") -> Callable[[GraphFn], GraphFn]:
    """Register a graph so it runs by default and can be selected by name."""

    def register(function: GraphFn) -> GraphFn:
        GRAPHS[name] = (description, function)
        return function

    return register


# --------------------------------------------------------------------------- #
# Reading metrics
# --------------------------------------------------------------------------- #


def parse_metrics(path: Path) -> dict[str, dict[str, float]]:
    """Parse a trec_eval ``-q -m all_trec`` metrics file.

    Returns ``{metric: {query_id: value}}``; the aggregate line uses query id
    ``"all"``. Non-numeric metrics (``relstring``) are skipped.
    """
    if not path.is_file():
        raise SystemExit(
            f"Missing {path}. Run without --no-run first, or check the system configuration."
        )

    metrics: dict[str, dict[str, float]] = {}
    for line in path.read_text(encoding="utf-8").splitlines():
        parts = line.split()
        if len(parts) != 3:
            continue
        metric, query_id, raw_value = parts
        try:
            value = float(raw_value)
        except ValueError:
            continue
        metrics.setdefault(metric, {})[query_id] = value
    return metrics


def snapshot_path(output_dir: Path, label: str) -> Path:
    return output_dir / "metrics" / f"{label}.json"


def load_snapshot(output_dir: Path, label: str) -> dict[str, dict[str, float]] | None:
    path = snapshot_path(output_dir, label)
    if not path.is_file():
        return None
    return json.loads(path.read_text(encoding="utf-8"))


def save_snapshot(output_dir: Path, label: str, metrics: dict[str, dict[str, float]]) -> None:
    path = snapshot_path(output_dir, label)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(metrics, indent=2) + "\n", encoding="utf-8")


def run_evaluation(system: System) -> bool:
    """Run ``make evaluate`` for one system; return False if it fails."""
    arguments = [f"{key}={value}" for key, value in system.make_args.items()]
    command = ["make", "evaluate", *arguments]
    print(f"\n==> {' '.join(command)}", flush=True)
    try:
        subprocess.run(command, cwd=PROJECT_ROOT, check=True)
    except (OSError, subprocess.CalledProcessError) as error:
        print(f"    failed ({error}), skipping {system.label}", file=sys.stderr)
        return False
    return True


def collect_metrics(
    systems: list[System],
    output_dir: Path,
    *,
    run: bool,
) -> Metrics:
    collected: Metrics = {}
    for system in systems:
        if run and not run_evaluation(system):
            continue

        metrics = load_snapshot(output_dir, system.label)
        if metrics is None:
            metrics_file = system.output / "metrics.txt"
            if not metrics_file.is_file():
                print(f"    no metrics for {system.label} ({metrics_file}), skipping", file=sys.stderr)
                continue
            metrics = parse_metrics(metrics_file)
            save_snapshot(output_dir, system.label, metrics)
        collected[system.label] = metrics
        print(f"    {system.label}: {len(metrics)} metrics from {system.output / 'metrics.txt'}")
    if not collected:
        raise SystemExit("No metrics available; nothing to plot.")
    return collected


# --------------------------------------------------------------------------- #
# Plot helpers
# --------------------------------------------------------------------------- #


def query_ids(metrics: Metrics, queries: list[str] | None = None) -> list[str]:
    """Sorted per-query ids present in any system (``all`` excluded)."""
    ids: set[str] = set()
    for per_metric in metrics.values():
        for per_query in per_metric.values():
            ids.update(per_query)
    ids.discard("all")
    if queries:
        wanted = {str(int(query)) for query in queries}
        ids &= wanted
    return sorted(ids, key=int)


def filter_queries(metrics: Metrics, queries: list[str]) -> Metrics:
    """Keep only the requested query ids (plus the ``all`` aggregate)."""
    wanted = {str(int(query)) for query in queries}
    return {
        system: {
            metric: {
                query_id: value
                for query_id, value in per_query.items()
                if query_id == "all" or query_id in wanted
            }
            for metric, per_query in per_metric.items()
        }
        for system, per_metric in metrics.items()
    }


def plot_metric_by_query(
    metrics: Metrics,
    path: Path,
    title: str,
    metric: str,
    queries: list[str] | None = None,
) -> None:
    """Grouped bar chart: one group per query, one bar per system."""
    import matplotlib.pyplot as plt

    ids = query_ids(metrics, queries)
    systems = list(metrics)
    if not ids or not systems:
        print(f"    no data for {metric}, skipping {path.name}")
        return

    width = 0.8 / len(systems)
    positions = range(len(ids))
    figure, axis = plt.subplots(figsize=(max(8, len(ids) * 1.4), 5))

    for index, system in enumerate(systems):
        values = [metrics[system].get(metric, {}).get(query_id, 0.0) for query_id in ids]
        offsets = [position + (index - (len(systems) - 1) / 2) * width for position in positions]
        axis.bar(offsets, values, width=width, label=system)

    axis.set_xticks(list(positions))
    axis.set_xticklabels([f"{int(query_id):04d}" for query_id in ids])
    axis.set_xlabel("query")
    axis.set_ylabel(metric)
    axis.set_title(title)
    axis.legend(fontsize="small")
    axis.grid(axis="y", alpha=0.3)
    path.parent.mkdir(parents=True, exist_ok=True)
    figure.tight_layout()
    figure.savefig(path, dpi=150)
    plt.close(figure)
    print(f"    wrote {path}")


def plot_overall(
    metrics: Metrics,
    path: Path,
    title: str,
    metric: str,
) -> None:
    """One bar per system for the aggregate (all queries) value."""
    import matplotlib.pyplot as plt

    systems = list(metrics)
    values = [metrics[system].get(metric, {}).get("all", 0.0) for system in systems]
    if not systems:
        return

    figure, axis = plt.subplots(figsize=(max(6, len(systems) * 1.2), 4))
    axis.bar(systems, values)
    axis.set_ylabel(metric)
    axis.set_title(title)
    axis.tick_params(axis="x", rotation=30)
    axis.grid(axis="y", alpha=0.3)
    path.parent.mkdir(parents=True, exist_ok=True)
    figure.tight_layout()
    figure.savefig(path, dpi=150)
    plt.close(figure)
    print(f"    wrote {path}")


# --------------------------------------------------------------------------- #
# Graphs
# --------------------------------------------------------------------------- #


@graph("map_by_query", "Mean average precision for each query, one bar per system.")
def map_by_query(metrics: Metrics, out_dir: Path) -> None:
    plot_metric_by_query(metrics, out_dir / "map_by_query.png", "MAP by query", "map")


@graph("ndcg_by_query", "nDCG for each query, one bar per system.")
def ndcg_by_query(metrics: Metrics, out_dir: Path) -> None:
    plot_metric_by_query(metrics, out_dir / "ndcg_by_query.png", "nDCG by query", "ndcg")


@graph("p10_by_query", "Precision@10 for each query, one bar per system.")
def p10_by_query(metrics: Metrics, out_dir: Path) -> None:
    plot_metric_by_query(metrics, out_dir / "p10_by_query.png", "P@10 by query", "P_10")


@graph("map_overall", "Mean average precision over all queries, one bar per system.")
def map_overall(metrics: Metrics, out_dir: Path) -> None:
    plot_overall(metrics, out_dir / "map_overall.png", "MAP (all queries)", "map")


# --------------------------------------------------------------------------- #
# CLI
# --------------------------------------------------------------------------- #


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--systems", nargs="+", choices=[system.label for system in SYSTEMS], help="systems to evaluate (default: all)")
    parser.add_argument("--queries", nargs="+", help="only plot these query ids, e.g. 0003 0004")
    parser.add_argument("--graphs", nargs="+", choices=list(GRAPHS), help="graphs to render (default: all)")
    parser.add_argument("--no-run", action="store_true", help="reuse snapshots/metrics instead of running make evaluate")
    parser.add_argument("--output-dir", type=Path, default=DEFAULT_OUTPUT_DIR, help=f"where images and snapshots go (default: {DEFAULT_OUTPUT_DIR})")
    parser.add_argument("--list-graphs", action="store_true", help="print the registered graphs and exit")
    return parser.parse_args()


def main() -> None:
    args = parse_args()
    if args.list_graphs:
        for name, (description, _) in GRAPHS.items():
            print(f"{name}: {description}")
        return

    import matplotlib

    matplotlib.use("Agg")

    selected = [
        system for system in SYSTEMS if not args.systems or system.label in args.systems
    ]
    metrics = collect_metrics(selected, args.output_dir, run=not args.no_run)
    if args.queries:
        metrics = filter_queries(metrics, args.queries)

    names = args.graphs or list(GRAPHS)
    print(f"\nRendering {len(names)} graph(s) -> {args.output_dir}")
    for name in names:
        GRAPHS[name][1](metrics, args.output_dir)


if __name__ == "__main__":
    main()
