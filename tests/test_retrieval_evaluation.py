from __future__ import annotations

from scripts.evaluate_retrieval import _location_metrics


def test_file_metrics_deduplicate_chunks_by_path_and_use_all_gold_files() -> None:
    metrics = _location_metrics(
        ["src/a.py", "tests/test_a.py", "src/b.py"],
        ["src/a.py", "src/b.py"],
    )
    assert metrics["file_hit_at_1"] == 1
    assert metrics["file_hit_at_5"] == 1
    assert metrics["file_recall_at_5"] == 1.0
    assert metrics["first_relevant_rank"] == 1
    assert metrics["mrr"] == 1.0


def test_file_recall_and_hit_are_distinct_for_multiple_gold_files() -> None:
    metrics = _location_metrics(
        ["src/a.py", "src/no.py", "tests/test_a.py"], ["src/a.py", "src/b.py"]
    )
    assert metrics["file_hit_at_5"] == 1
    assert metrics["file_recall_at_5"] == 0.5
    assert metrics["file_recall_at_10"] == 0.5
    assert metrics["first_relevant_rank"] == 1
    assert metrics["mrr"] == 1.0
