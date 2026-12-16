#!/usr/bin/env python3
"""Plot query-expansion precision-recall curves and comparison summaries."""

from __future__ import annotations

from collections import Counter, defaultdict
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
COMPARISON_DIR = Path(__file__).resolve().parent
TOPICS = {
    "five-topic": ["1", "2", "3", "4", "5"],
    "synonym-topics": ["2", "4", "5"],
}
RUNS = {
    "five-topic": {
        "Original": ROOT / "query_expansion/LLM-rewrite/output/original.trec",
        "LLM rewrite": ROOT / "query_expansion/LLM-rewrite/output/rewritten.trec",
        "Full description": ROOT / "query_expansion/IN-expansion/output/full-description.trec",
    },
    "synonym-topics": {
        "Original": ROOT / "query_expansion/LLM-rewrite/output/original.trec",
        "Synonym rewrite": ROOT / "query_expansion/synonym-based/comparison/expanded.trec",
        "LLM rewrite": ROOT / "query_expansion/LLM-rewrite/output/rewritten.trec",
        "Full description": ROOT / "query_expansion/IN-expansion/output/full-description.trec",
    },
}


def read_qrels(path: Path) -> dict[str, dict[str, int]]:
    qrels: dict[str, dict[str, int]] = defaultdict(dict)
    for line in path.read_text(encoding="utf-8").splitlines():
        parts = line.split()
        if not parts or parts[0].startswith("#"):
            continue
        if len(parts) < 4:
            raise ValueError(f"Malformed qrels line in {path}: {line}")
        topic, _, document, grade = parts[:4]
        qrels[str(int(topic))][document] = int(grade)
    return dict(qrels)


def read_run(path: Path, topics: set[str]) -> dict[str, list[str]]:
    run: dict[str, list[tuple[int, str]]] = defaultdict(list)
    for line in path.read_text(encoding="utf-8").splitlines():
        parts = line.split()
        if not parts or parts[0].startswith("#"):
            continue
        if len(parts) < 6:
            raise ValueError(f"Malformed TREC run line in {path}: {line}")
        topic, _, document, rank = parts[:4]
        topic = str(int(topic))
        if topic in topics:
            run[topic].append((int(rank), document))
    return {
        topic: [document for _, document in sorted(results)[:50]]
        for topic, results in run.items()
    }


def load_comparison(
    comparison: str,
) -> tuple[list[str], dict[str, dict[str, int]], dict[str, dict[str, list[str]]]]:
    topics = TOPICS[comparison]
    qrels_path = COMPARISON_DIR / (
        "qrels.trec" if comparison == "five-topic" else "qrels-synonym-topics.trec"
    )
    qrels = read_qrels(qrels_path)
    missing_topics = set(topics) - qrels.keys()
    if missing_topics:
        raise ValueError(f"Missing judged topics in {qrels_path}: {sorted(missing_topics)}")
    for topic in topics:
        if not any(grade > 0 for grade in qrels[topic].values()):
            raise ValueError(f"Topic {topic} has no judged-relevant documents in {qrels_path}.")

    runs = {label: read_run(path, set(topics)) for label, path in RUNS[comparison].items()}
    for label, run in runs.items():
        missing_documents = [
            (topic, document)
            for topic in topics
            for document in run.get(topic, [])
            if document not in qrels[topic]
        ]
        if missing_documents:
            raise ValueError(
                f"{label} has results missing judgments; first is {missing_documents[0]}"
            )
    return topics, qrels, runs


def maximum_recall(
    qrels: dict[str, dict[str, int]],
    runs: dict[str, dict[str, list[str]]],
    topics: list[str],
) -> float:
    return max(
        sum(qrels[topic][document] > 0 for document in run.get(topic, []))
        / sum(grade > 0 for grade in qrels[topic].values())
        for run in runs.values()
        for topic in topics
    )


def interpolated_precision(
    relevant_by_document: dict[str, int],
    ranked_documents: list[str],
    recall_levels: list[float],
) -> list[float]:
    relevant_count = sum(grade > 0 for grade in relevant_by_document.values())
    if relevant_count == 0:
        raise ValueError("Each topic must have at least one judged-relevant document.")

    recalls: list[float] = []
    precisions: list[float] = []
    relevant_retrieved = 0
    for rank, document in enumerate(ranked_documents, start=1):
        if document not in relevant_by_document:
            raise ValueError(f"Retrieved document {document} has no judgment in the common qrels.")
        relevant_retrieved += relevant_by_document[document] > 0
        recalls.append(relevant_retrieved / relevant_count)
        precisions.append(relevant_retrieved / rank)

    return [
        max(
            (precision for recall, precision in zip(recalls, precisions) if recall >= level),
            default=0.0,
        )
        for level in recall_levels
    ]


def macro_curve(
    qrels: dict[str, dict[str, int]],
    run: dict[str, list[str]],
    topics: list[str],
    recall_levels: list[float],
) -> list[float]:
    curves = [
        interpolated_precision(qrels[topic], run.get(topic, []), recall_levels)
        for topic in topics
    ]
    return [
        sum(curve[index] for curve in curves) / len(curves)
        for index in range(len(recall_levels))
    ]


def make_plot(comparison: str) -> None:
    import matplotlib.pyplot as plt

    topics, qrels, runs = load_comparison(comparison)
    max_recall = maximum_recall(qrels, runs, topics)
    recall_levels = [max_recall * index / 100 for index in range(101)]

    figure, axis = plt.subplots(figsize=(7, 5))
    for label, run in runs.items():
        precision = macro_curve(qrels, run, topics, recall_levels)
        axis.plot(recall_levels, precision, label=label, linewidth=2)

    axis.set(
        xlim=(0, max(max_recall, 0.01)),
        ylim=(0, 1.02),
        xlabel="Recall (of judged-relevant cards)",
        ylabel="Interpolated precision",
        title=f"Mean interpolated precision-recall (top 50, {len(topics)} needs)",
    )
    axis.grid(alpha=0.3)
    axis.legend()
    figure.tight_layout()
    output = COMPARISON_DIR / f"precision-recall-{comparison}.png"
    figure.savefig(output, dpi=180)
    plt.close(figure)
    print(f"Wrote {output}")


def make_per_topic_plot(comparison: str) -> None:
    import matplotlib.pyplot as plt

    topics, qrels, runs = load_comparison(comparison)
    max_recall = maximum_recall(qrels, runs, topics)
    recall_levels = [max_recall * index / 100 for index in range(101)]
    columns = 2 if len(topics) > 3 else len(topics)
    rows = (len(topics) + columns - 1) // columns
    figure, axes = plt.subplots(
        rows,
        columns,
        figsize=(6 * columns, 3.8 * rows),
        sharex=True,
        sharey=True,
        squeeze=False,
    )
    flat_axes = axes.flatten()

    for axis, topic in zip(flat_axes, topics):
        for label, run in runs.items():
            curve = interpolated_precision(
                qrels[topic], run.get(topic, []), recall_levels
            )
            axis.plot(recall_levels, curve, label=label, linewidth=1.8)
        axis.set_title(f"IN{int(topic)}")
        axis.set_xlim(0, max(max_recall, 0.01))
        axis.set_ylim(0, 1.02)
        axis.grid(alpha=0.3)

    for axis in flat_axes[len(topics) :]:
        axis.set_visible(False)

    for axis in axes[-1]:
        if axis.get_visible():
            axis.set_xlabel("Recall (of judged-relevant cards)")
    for axis in axes[:, 0]:
        axis.set_ylabel("Interpolated precision")

    handles, labels = flat_axes[0].get_legend_handles_labels()
    figure.legend(
        handles,
        labels,
        loc="upper center",
        bbox_to_anchor=(0.5, 1.06),
        ncol=len(labels),
    )
    figure.suptitle("Per-need interpolated precision-recall (top 50)", y=0.96)
    figure.tight_layout(rect=(0, 0, 1, 0.9))
    output = COMPARISON_DIR / f"precision-recall-by-need-{comparison}.png"
    figure.savefig(output, dpi=180, bbox_inches="tight")
    plt.close(figure)
    print(f"Wrote {output}")


def make_overlap_plot(comparison: str) -> None:
    import matplotlib.pyplot as plt

    topics, qrels, runs = load_comparison(comparison)
    labels = list(runs)
    relevant_pairs = {
        label: {
            (topic, document)
            for topic in topics
            for document in run.get(topic, [])
            if qrels[topic][document] > 0
        }
        for label, run in runs.items()
    }

    intersections: Counter[tuple[str, ...]] = Counter()
    all_pairs = set().union(*relevant_pairs.values())
    for pair in all_pairs:
        pattern = tuple(label for label in labels if pair in relevant_pairs[label])
        intersections[pattern] += 1
    label_order = {label: index for index, label in enumerate(labels)}
    patterns = sorted(
        intersections,
        key=lambda pattern: (
            -intersections[pattern],
            tuple(label_order[label] for label in pattern),
        ),
    )
    counts = [intersections[pattern] for pattern in patterns]
    positions = list(range(len(patterns)))

    figure = plt.figure(figsize=(max(8, len(patterns) * 0.7), 6))
    grid = figure.add_gridspec(2, 1, height_ratios=(3, 1.8), hspace=0.05)
    bars_axis = figure.add_subplot(grid[0])
    matrix_axis = figure.add_subplot(grid[1], sharex=bars_axis)
    bars_axis.bar(positions, counts, color="#4472a1")
    bars_axis.set_ylabel("Relevant topic-card pairs")
    bars_axis.set_title(f"Relevant-result overlap in top-50 runs ({comparison})")
    bars_axis.grid(axis="y", alpha=0.3)
    bars_axis.tick_params(axis="x", labelbottom=False)
    for position, count in zip(positions, counts):
        bars_axis.annotate(
            str(count),
            (position, count),
            xytext=(0, 3),
            textcoords="offset points",
            ha="center",
            fontsize=8,
        )

    row_positions = {
        label: len(labels) - index - 1 for index, label in enumerate(labels)
    }
    matrix_axis.scatter(
        [position for position in positions for _ in labels],
        [row_positions[label] for _ in positions for label in labels],
        color="#d0d0d0",
        s=22,
        zorder=1,
    )
    for position, pattern in zip(positions, patterns):
        active_rows = sorted(row_positions[label] for label in pattern)
        if len(active_rows) > 1:
            matrix_axis.plot(
                [position, position],
                [active_rows[0], active_rows[-1]],
                color="#333333",
                linewidth=1,
                zorder=2,
            )
        matrix_axis.scatter(
            [position] * len(pattern),
            active_rows,
            color="#222222",
            s=28,
            zorder=3,
        )

    matrix_axis.set_yticks(
        range(len(labels)),
        [label for label in reversed(labels)],
    )
    matrix_axis.set_xticks([])
    matrix_axis.set_ylim(-0.5, len(labels) - 0.5)
    matrix_axis.set_xlim(-0.5, len(patterns) - 0.5)
    matrix_axis.spines[["top", "right", "bottom"]].set_visible(False)
    figure.subplots_adjust(left=0.17, right=0.98, top=0.9, bottom=0.1, hspace=0.05)
    output = COMPARISON_DIR / f"relevant-overlap-{comparison}.png"
    figure.savefig(output, dpi=180, bbox_inches="tight")
    plt.close(figure)
    print(f"Wrote {output}")


def make_p10_plot(comparison: str) -> None:
    import matplotlib.pyplot as plt

    topics, qrels, runs = load_comparison(comparison)
    labels = list(runs)
    width = 0.8 / len(labels)
    positions = list(range(len(topics)))
    figure, axis = plt.subplots(figsize=(max(8, len(topics) * 1.8), 5))

    for index, (label, run) in enumerate(runs.items()):
        values = [
            sum(qrels[topic][document] > 0 for document in run.get(topic, [])[:10])
            / 10
            for topic in topics
        ]
        offsets = [
            position + (index - (len(labels) - 1) / 2) * width
            for position in positions
        ]
        axis.bar(offsets, values, width=width, label=label)
        for offset, value in zip(offsets, values):
            if value == 0:
                axis.annotate(
                    "0.0",
                    (offset, 0),
                    xytext=(0, 3),
                    textcoords="offset points",
                    ha="center",
                    fontsize=8,
                )

    axis.set_xticks(positions, [f"IN{int(topic)}" for topic in topics])
    axis.set_ylim(0, 1.05)
    axis.set_ylabel("P@10")
    axis.set_title(f"Precision@10 by need ({comparison})")
    axis.grid(axis="y", alpha=0.3)
    axis.legend(
        loc="upper center",
        bbox_to_anchor=(0.5, -0.12),
        ncol=len(labels),
    )
    figure.tight_layout(rect=(0, 0.13, 1, 1))
    output = COMPARISON_DIR / f"p10-by-need-{comparison}.png"
    figure.savefig(output, dpi=180)
    plt.close(figure)
    print(f"Wrote {output}")


def main() -> None:
    import matplotlib

    matplotlib.use("Agg")
    for comparison in ("five-topic", "synonym-topics"):
        make_plot(comparison)
        make_per_topic_plot(comparison)
        make_overlap_plot(comparison)
        make_p10_plot(comparison)


if __name__ == "__main__":
    main()
