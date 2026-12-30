"""链上数据源解析/缓存测试（不联网）。"""
from __future__ import annotations

import sys as _sys
from pathlib import Path as _Path
_ALPHA_ROOT = _Path(__file__).resolve().parents[1]
if str(_ALPHA_ROOT) not in _sys.path:
    _sys.path.insert(0, str(_ALPHA_ROOT))

import pandas as pd

from tools.alpha_onchain import sources


def test_parse_bgeometrics_prefers_requested_column():
    payload = [
        {"d": "2024-01-01", "unixTs": 1704067200, "mvrvZscore": 1.5, "extra": 9.0},
        {"d": "2024-01-02", "unixTs": 1704153600, "mvrvZscore": 1.6, "extra": 9.0},
    ]
    series = sources.parse_bgeometrics(payload, "mvrv_z")
    assert list(series.index.strftime("%Y-%m-%d")) == ["2024-01-01", "2024-01-02"]
    assert series.tolist() == [1.5, 1.6]
    assert series.name == "mvrv_z"


def test_parse_bgeometrics_falls_back_to_first_numeric():
    payload = {"data": [
        {"d": "2024-01-01", "unixTs": 1, "sopr": 1.01},
        {"d": "2024-01-02", "unixTs": 2, "sopr": 1.02},
    ]}
    series = sources.parse_bgeometrics(payload, "unknown_column")
    assert series.tolist() == [1.01, 1.02]


def test_parse_bgeometrics_skips_bad_rows():
    payload = [
        {"d": "bad", "unixTs": 1, "sopr": 1.0},
        {"d": "2024-01-02", "unixTs": 2, "sopr": "not-a-number"},
        {"d": "2024-01-03", "unixTs": 3, "sopr": 1.03},
    ]
    series = sources.parse_bgeometrics(payload, "sopr")
    assert series.tolist() == [1.03]
    assert str(series.index[0].date()) == "2024-01-03"


def test_parse_coinmetrics_drops_status_fields():
    payload = {"data": [
        {
            "asset": "btc",
            "time": "2024-01-01T00:00:00.000000000Z",
            "CapMVRVCur": "1.5",
            "CapMVRVCur-status": "flash",
            "FlowInExUSD": "100",
        },
        {
            "asset": "btc",
            "time": "2024-01-02T00:00:00.000000000Z",
            "CapMVRVCur": "1.6",
            "FlowInExUSD": "200",
        },
    ]}
    frame = sources.parse_coinmetrics(payload)
    assert list(frame.columns) == ["CapMVRVCur", "FlowInExUSD"]
    assert frame["CapMVRVCur"].tolist() == [1.5, 1.6]
    assert str(frame.index[0].date()) == "2024-01-01"


def test_parse_coinmetrics_empty():
    frame = sources.parse_coinmetrics({"data": []})
    assert isinstance(frame, pd.DataFrame)
    assert frame.empty


def test_write_and_read_csv_roundtrip(tmp_path, monkeypatch):
    monkeypatch.setattr(sources, "RAW_DIR", tmp_path)
    frame = pd.DataFrame({"x": [1.0, 2.0]},
                         index=pd.to_datetime(["2024-01-01", "2024-01-02"]))
    path = sources._write_csv(frame, tmp_path / "x.csv.gz")
    loaded = sources._read_csv(path)
    assert loaded["x"].tolist() == [1.0, 2.0]
    assert list(loaded.index.strftime("%Y-%m-%d")) == ["2024-01-01", "2024-01-02"]


def test_fetch_coinmetrics_incremental_preserves_history(tmp_path, monkeypatch):
    monkeypatch.setattr(sources, "RAW_DIR", tmp_path)
    cache = sources._coinmetrics_cache()
    cached = pd.DataFrame({
        "mvrv": [1.0],
        "market_cap_usd": [100.0],
        "supply_btc": [10.0],
        "exchange_inflow_usd": [1.0],
        "exchange_outflow_usd": [2.0],
    }, index=pd.to_datetime(["2024-01-01"]))
    sources._write_csv(cached, cache)

    def fake_request(url, **kwargs):
        return {"data": [{
            "asset": "btc",
            "time": "2024-01-02T00:00:00.000000000Z",
            "CapMVRVCur": "2.0",
            "CapMrktCurUSD": "200",
            "SplyCur": "20",
            "FlowInExUSD": "3",
            "FlowOutExUSD": "4",
        }]}

    monkeypatch.setattr(sources, "_request_json", fake_request)
    frame = sources.fetch_coinmetrics(start="2023-12-01", end="2024-01-02")
    assert frame["mvrv"].tolist() == [1.0, 2.0]
    assert frame["market_cap_usd"].tolist() == [100.0, 200.0]


def test_fetch_bgeometrics_metric_falls_back_to_recent_window(tmp_path, monkeypatch):
    monkeypatch.setattr(sources, "RAW_DIR", tmp_path)
    metric = sources.catalog.by_id("sopr")
    calls = []

    def fake_request(url, **kwargs):
        calls.append(kwargs.get("params", {}))
        if len(calls) == 1:
            raise sources.SourceError("HTTP 400: startday too old")
        return [{"d": "2024-01-01", "unixTs": 1, "sopr": 1.01}]

    monkeypatch.setattr(sources, "_request_json", fake_request)
    series = sources.fetch_bgeometrics_metric(
        metric, start="2011-01-01", end="2024-01-01", sleep_seconds=0)
    assert series.tolist() == [1.01]
    assert len(calls) == 2
    assert calls[0]["startday"] == "2011-01-01"
    assert calls[1]["startday"] != "2011-01-01"


def test_fetch_bgeometrics_metric_cache_and_incremental(tmp_path, monkeypatch):
    monkeypatch.setattr(sources, "RAW_DIR", tmp_path)
    metric = sources.catalog.by_id("sopr")
    calls = []

    def fake_request(url, **kwargs):
        calls.append(kwargs)
        return [
            {"d": "2024-01-01", "unixTs": 1, "sopr": 1.01},
            {"d": "2024-01-02", "unixTs": 2, "sopr": 1.02},
        ]

    monkeypatch.setattr(sources, "_request_json", fake_request)
    first = sources.fetch_bgeometrics_metric(
        metric, start="2024-01-01", end="2024-01-02", sleep_seconds=0)
    assert first.tolist() == [1.01, 1.02]
    assert len(calls) == 1

    # 缓存已覆盖 end → 不再请求
    second = sources.fetch_bgeometrics_metric(
        metric, start="2024-01-01", end="2024-01-02", sleep_seconds=0)
    assert second.tolist() == [1.01, 1.02]
    assert len(calls) == 1

    # 请求更晚的 end → 增量合并
    calls.clear()

    def fake_request_later(url, **kwargs):
        calls.append(kwargs)
        return [{"d": "2024-01-03", "unixTs": 3, "sopr": 1.03}]

    monkeypatch.setattr(sources, "_request_json", fake_request_later)
    third = sources.fetch_bgeometrics_metric(
        metric, start="2024-01-01", end="2024-01-03", sleep_seconds=0)
    assert third.tolist() == [1.01, 1.02, 1.03]
    assert len(calls) == 1
