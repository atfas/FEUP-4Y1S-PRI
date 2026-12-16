#!/usr/bin/env python3
"""Merge evaluation and query-expansion judgments into shared comparison qrels."""

from __future__ import annotations

import argparse
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
COMPARISON_DIR = Path(__file__).resolve().parent
TOPICS = {"1", "2", "3", "4", "5"}


def read_topic_qrels(directory: Path) -> dict[tuple[str, str], int]:
    grades: dict[tuple[str, str], int] = {}
    for path in directory.glob("*.txt"):
        if not path.stem.isdigit() or str(int(path.stem)) not in TOPICS:
            continue
        topic = str(int(path.stem))
        for line_number, line in enumerate(path.read_text(encoding="utf-8").splitlines(), 1):
            parts = line.split("#", 1)[0].split()
            if not parts or len(parts) == 1:
                continue
            if len(parts) != 2:
                raise ValueError(f"Malformed qrels line at {path}:{line_number}")
            document, raw_grade = parts
            grade = int(raw_grade)
            if grade < 0:
                raise ValueError(f"Negative grade at {path}:{line_number}")
            key = (topic, document)
            if key in grades and grades[key] != grade:
                raise ValueError(f"Conflicting grades within {path}: {key}")
            grades[key] = grade
    return grades


def read_trec_qrels(path: Path) -> dict[tuple[str, str], int]:
    grades: dict[tuple[str, str], int] = {}
    for line_number, line in enumerate(path.read_text(encoding="utf-8").splitlines(), 1):
        parts = line.split()
        if not parts:
            continue
        if len(parts) != 4:
            raise ValueError(f"Malformed TREC qrels line at {path}:{line_number}")
        raw_topic, _, document, raw_grade = parts
        topic = str(int(raw_topic))
        if topic not in TOPICS:
            continue
        grade = int(raw_grade)
        if grade < 0:
            raise ValueError(f"Negative grade at {path}:{line_number}")
        key = (topic, document)
        if key in grades and grades[key] != grade:
            raise ValueError(f"Conflicting grades within {path}: {key}")
        grades[key] = grade
    return grades


def merge_into_evaluation_qrels(
    evaluation_grades: dict[tuple[str, str], int],
    merged_grades: dict[tuple[str, str], int],
) -> int:
    added = 0
    for topic in sorted(TOPICS, key=int):
        path = ROOT / "evaluation/qrels" / f"{int(topic):04}.txt"
        additions = sorted(
            (
                (document, grade)
                for (judged_topic, document), grade in merged_grades.items()
                if judged_topic == topic and (judged_topic, document) not in evaluation_grades
            ),
            key=lambda item: item[0],
        )
        if not additions:
            continue
        content = path.read_text(encoding="utf-8")
        content = content.rstrip() + "\n\n# Added from reconciled query-expansion judgments.\n"
        content += "".join(f"{document} {grade}\n" for document, grade in additions)
        path.write_text(content, encoding="utf-8")
        added += len(additions)
    return added


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--merge-into-evaluation",
        action="store_true",
        help="append new reconciled query-expansion judgments to evaluation/qrels",
    )
    args = parser.parse_args()

    sources = [
        ("evaluation/qrels", read_topic_qrels(ROOT / "evaluation/qrels")),
        (
            "LLM rewrite judgments",
            read_topic_qrels(ROOT / "query_expansion/LLM-rewrite/output/review-qrels"),
        ),
        (
            "full-description judgments",
            read_topic_qrels(ROOT / "query_expansion/IN-expansion/output/review-qrels"),
        ),
        (
            "synonym judgments",
            read_trec_qrels(
                ROOT / "query_expansion/synonym-based/comparison/qrels-reviewed.trec"
            ),
        ),
    ]

    merged: dict[tuple[str, str], int] = {}
    source_for: dict[tuple[str, str], str] = {}
    conflicts: list[tuple[tuple[str, str], str, int, str, int]] = []
    for source, grades in sources:
        for key, grade in grades.items():
            if key not in merged:
                merged[key] = grade
                source_for[key] = source
            elif merged[key] != grade:
                previous_source = source_for[key]
                if previous_source == "evaluation/qrels":
                    conflicts.append((key, previous_source, merged[key], source, grade))
                    continue
                if source == "evaluation/qrels":
                    conflicts.append((key, source, grade, previous_source, merged[key]))
                    merged[key] = grade
                    source_for[key] = source
                    continue
                raise ValueError(
                    f"Conflicting query-expansion judgments for {key}: "
                    f"{previous_source}={merged[key]}, {source}={grade}"
                )

    if args.merge_into_evaluation:
        added = merge_into_evaluation_qrels(sources[0][1], merged)
        print(f"Added {added} new judgment(s) to evaluation/qrels.")

    qrels_path = COMPARISON_DIR / "qrels.trec"
    qrels_path.write_text(
        "".join(
            f"{topic} 0 {document} {grade}\n"
            for (topic, document), grade in sorted(
                merged.items(), key=lambda item: (int(item[0][0]), item[0][1])
            )
        ),
        encoding="utf-8",
    )

    synonym_qrels_path = COMPARISON_DIR / "qrels-synonym-topics.trec"
    synonym_qrels_path.write_text(
        "".join(
            line
            for line in qrels_path.read_text(encoding="utf-8").splitlines(keepends=True)
            if line.split(maxsplit=1)[0] in {"2", "4", "5"}
        ),
        encoding="utf-8",
    )

    print(f"Wrote {len(merged)} topic-card judgments to {qrels_path}")
    print(f"Wrote {synonym_qrels_path}")
    print(f"Resolved {len(conflicts)} disagreement(s) in favor of evaluation/qrels:")
    for (topic, document), winner, winning_grade, other, other_grade in conflicts:
        print(
            f"  IN{int(topic)} {document}: {winner}={winning_grade}; "
            f"{other}={other_grade}"
        )


if __name__ == "__main__":
    main()
