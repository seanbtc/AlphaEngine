from datetime import datetime, timezone, timedelta

from src import validation


def test_spearman_direction():
    assert validation.spearman([1, 2, 3, 4, 5], [5, 4, 3, 2, 1]) == -1.0
    assert validation.spearman([1, 2, 3, 4, 5], [1, 2, 3, 4, 5]) == 1.0


def test_bucket_stats_monotonic_pairs():
    pairs = [(0.1, 0.5), (0.3, 0.2), (0.5, 0.0), (0.7, -0.1), (0.9, -0.2)]
    buckets = validation.bucket_stats(pairs)
    assert [item["n"] for item in buckets] == [1, 1, 1, 1, 1]
    assert buckets[0]["median"] > buckets[-1]["median"]


def test_horizon_stats_counts_and_pending():
    base = datetime(2024, 1, 1, tzinfo=timezone.utc)
    rows = []
    for i in range(200):
        rows.append({"date": base + timedelta(days=i),
                     "price": 100.0 + i,
                     "score": (i % 100) / 100.0})
    stats = validation.horizon_stats(rows, 90)
    assert stats["n"] == 110
    assert stats["pending"] is False
    assert len(stats["buckets"]) == 5
    stats = validation.horizon_stats(rows, 730)
    assert stats["pending"] is True
    assert stats["n"] == 0


def test_live_horizon_marks_pending():
    base = datetime(2024, 1, 1, tzinfo=timezone.utc)
    prices = [{"date": base + timedelta(days=i), "price": 100.0 + i}
              for i in range(10)]
    predictions = [{"date": base, "price": 100.0, "score": 0.2}]
    stats = validation.live_horizon_stats(predictions, prices, 90)
    assert stats["n"] == 0
    assert stats["pending"] == 1
