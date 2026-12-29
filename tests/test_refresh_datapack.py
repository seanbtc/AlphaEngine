import pytest

from tools import refresh_datapack as rd


def test_funding_metrics_and_as_of():
    payload = [{"fundingRate": "0.0001", "fundingTime": 1798502400000}] * 90
    out = rd.funding_metrics(payload)
    assert out["funding_ann"] == 10.95
    assert rd.funding_as_of(payload) == "2026-12-29"


def test_oi_metrics_and_as_of():
    payload = [{"sumOpenInterestValue": str(1000 + i), "timestamp": 1798502400000 + i * 86400000}
               for i in range(30)]
    out = rd.oi_metrics(payload)
    assert out["oi_level_z30"] is not None
    assert rd.oi_as_of(payload)


def test_positioning_metrics():
    rows = [{"longShortRatio": str(1.0 + i * 0.01), "timestamp": 1795996800000 + i * 86400000}
            for i in range(30)]
    out = rd.positioning_metrics(rows)
    item = out["top_pos_ls"]
    assert item["value"] == pytest.approx(1.29)
    assert item["pct_30d"] == 1.0
    assert item["chg_30d"] == pytest.approx(0.29)
    assert item["n_30d"] == 30
    assert item["as_of"] == "2026-12-29"
    assert rd.positioning_metrics([]) == {}


def test_zscore():
    assert rd.zscore(list(range(1, 11)), 10) is not None


def test_parse_fred_csv_skips_missing_and_sorts():
    text = "observation_date,DTWEXBGS\n2026-12-18,125.8\n2026-12-17,.\n2026-12-16,126.1\n"
    points = rd.parse_fred_csv(text)
    assert points == [("2026-12-16", 126.1), ("2026-12-18", 125.8)]


def test_series_change_pct_uses_lookback():
    points = [(f"2026-01-{i:02d}", 100.0 + i) for i in range(1, 22)]
    assert rd.series_change_pct(points, 20) == round((121.0 / 101.0 - 1.0) * 100.0, 4)
    assert rd.series_change_pct(points[:10], 20) is None


def test_parse_block_height():
    assert rd.parse_block_height("982164\n") == 982164
    assert rd.parse_block_height("bad") is None
    assert rd.parse_block_height("0") is None
