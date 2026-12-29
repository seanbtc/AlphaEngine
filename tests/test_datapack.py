import gzip
import json
from datetime import datetime, timezone, timedelta
from pathlib import Path

from src import datapack


def _write_factor(path: Path, values, start="2026-01-01"):
    path.parent.mkdir(parents=True, exist_ok=True)
    base = datetime.fromisoformat(start).replace(tzinfo=timezone.utc)
    lines = ["timestamp,BTCUSDT"]
    for i, value in enumerate(values):
        lines.append(f"{(base + timedelta(days=i)).date()},{value}")
    with gzip.open(path, "wt", encoding="utf-8") as handle:
        handle.write("\n".join(lines) + "\n")


def test_collect_prefers_fresh_live_and_marks_coverage(tmp_path):
    factor_dir = tmp_path / "factors"
    _write_factor(factor_dir / "fund_ann.csv.gz", [1.0] * 30 + [2.0])
    _write_factor(factor_dir / "fund_z30.csv.gz", [0.1] * 30 + [0.5])
    live = {
        "as_of": "2026-12-15T00:00:00Z",
        "derivatives": {"funding_ann": 9.9},
        "macro": {},
        "stablecoin": {},
    }
    live_file = tmp_path / "live.json"
    live_file.write_text(json.dumps(live), encoding="utf-8")

    data = datapack.collect_datapack(
        {"factor_dir": str(factor_dir), "live_file": str(live_file)},
        now=datetime(2026, 12, 15, 12, tzinfo=timezone.utc),
    )
    item = data["blocks"]["derivatives"]["funding_ann"]
    assert item["value"] == 9.9
    assert item["source"] == "live"
    assert item["display"].startswith("+9.90%")
    assert data["quality"]["coverage"] > 0
    assert "derivatives.funding_ann" not in data["quality"]["missing"]


def test_collect_fail_open_on_missing_files(tmp_path):
    data = datapack.collect_datapack(
        {"factor_dir": str(tmp_path / "missing"), "live_file": str(tmp_path / "none.json")},
        now=datetime(2026, 12, 15, tzinfo=timezone.utc),
    )
    assert data["available"] is False
    assert data["quality"]["coverage"] == 0
    assert data["quality"]["missing"]


def test_format_datapack_context_contains_blocks_and_quality(tmp_path):
    factor_dir = tmp_path / "factors"
    _write_factor(factor_dir / "fund_ann.csv.gz", [3.0])
    live_file = tmp_path / "live.json"
    live_file.write_text(json.dumps({"as_of": "2026-12-15T00:00:00Z"}), encoding="utf-8")
    data = datapack.collect_datapack(
        {"factor_dir": str(factor_dir), "live_file": str(live_file)},
        now=datetime(2026, 12, 15, 12, tzinfo=timezone.utc),
    )
    text = datapack.format_datapack_context(data)
    assert "定量数据包" in text
    assert "资金费" in text
    assert "数据质量" in text


def test_percentile_requires_enough_history():
    now = datetime(2026, 12, 15, tzinfo=timezone.utc)
    series = [("2026-12-01", 1.0), ("2026-12-02", 2.0)]
    assert datapack.percentile(series, 1.5, now) is None


def test_live_per_key_observation_date_marks_stale(tmp_path):
    live_file = tmp_path / "live.json"
    live_file.write_text(json.dumps({
        "as_of": "2026-12-26T00:00:00Z",
        "macro": {
            "dxy_chg20": {"value": -1.2, "as_of": "2026-12-01"},
            "vix": {"value": 15.0, "as_of": "2026-12-24"},
        },
    }), encoding="utf-8")
    data = datapack.collect_datapack(
        {"factor_dir": str(tmp_path / "missing"), "live_file": str(live_file)},
        now=datetime(2026, 12, 26, 12, tzinfo=timezone.utc),
    )
    dxy = data["blocks"]["macro"]["dxy_chg20"]
    vix = data["blocks"]["macro"]["vix"]
    assert dxy["source"] == "live"
    assert dxy["as_of"] == "2026-12-01"
    assert dxy["age_days"] > 12
    assert "macro.dxy_chg20" in data["quality"]["stale"]
    assert vix["source"] == "live"
    assert vix["as_of"] == "2026-12-24"
    assert "macro.vix" not in data["quality"]["stale"]
    assert data["quality"]["fresh"] == 1


def test_live_per_key_old_date_not_rejected_by_file_age(tmp_path):
    """实时文件很新，但逐项观测日远超 spec.stale_days：保留值以便标 stale，而不是伪装成缺数据。"""
    live_file = tmp_path / "live.json"
    live_file.write_text(json.dumps({
        "as_of": "2026-12-26T00:00:00Z",
        "derivatives": {"top_pos_ls": {"value": 1.5, "as_of": "2026-11-01"}},
    }), encoding="utf-8")
    data = datapack.collect_datapack(
        {"factor_dir": str(tmp_path / "missing"), "live_file": str(live_file)},
        now=datetime(2026, 12, 26, 12, tzinfo=timezone.utc),
    )
    item = data["blocks"]["derivatives"]["top_pos_ls"]
    assert item["value"] == 1.5
    assert item["source"] == "live"
    assert "derivatives.top_pos_ls" in data["quality"]["stale"]


def test_format_datapack_context_only_marks_true_stale(tmp_path):
    live_file = tmp_path / "live.json"
    live_file.write_text(json.dumps({
        "as_of": "2026-12-29T00:00:00Z",
        "macro": {"vix": {"value": 14.8, "as_of": "2026-12-24"}},
        "derivatives": {"funding_ann": {"value": 3.5, "as_of": "2026-12-29"}},
    }), encoding="utf-8")
    data = datapack.collect_datapack(
        {"factor_dir": str(tmp_path / "missing"), "live_file": str(live_file)},
        now=datetime(2026, 12, 29, 12, tzinfo=timezone.utc),
    )
    assert data["quality"]["stale"] == []
    text = datapack.format_datapack_context(data)
    assert "[过期" not in text.split("数据质量")[0]
    assert "as_of 2026-12-24" in text
