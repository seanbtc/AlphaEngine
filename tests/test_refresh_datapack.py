from tools import refresh_datapack as rd


def test_funding_metrics():
    payload = [{"fundingRate": "0.0001"}] * 90
    out = rd.funding_metrics(payload)
    assert out["funding_ann"] == 10.95
    assert out["funding_cum7"] > 0
    assert out["funding_ann_z"] is not None


def test_oi_metrics():
    payload = [{"sumOpenInterestValue": str(1000 + i)} for i in range(30)]
    out = rd.oi_metrics(payload)
    assert out["oi_level_z30"] is not None
    assert out["oi_chg_z30"] is not None


def test_basis_bps():
    assert rd.basis_bps({"markPrice": "101", "indexPrice": "100"}) == 100.0
    assert rd.basis_bps({"markPrice": "99", "indexPrice": "100"}) == -100.0


def test_stablecoin_metrics():
    payload = [{"totalCirculatingUSD": {"peggedUSD": 1000 + i}} for i in range(40)]
    out = rd.stablecoin_metrics(payload)
    assert out["chg7"] is not None
    assert out["chg30"] is not None
    assert out["supply_z90"] is not None


def test_zscore_and_pct_change():
    assert rd.zscore(list(range(1, 11)), 10) is not None
    assert rd.pct_change(110, 100) == 0.1


def test_parse_fred_csv_skips_missing_and_sorts():
    text = "observation_date,DTWEXBGS\n2026-12-18,125.8\n2026-12-17,.\n2026-12-16,126.1\n"
    points = rd.parse_fred_csv(text)
    assert points == [("2026-12-16", 126.1), ("2026-12-18", 125.8)]


def test_series_change_pct_uses_lookback():
    points = [(f"2026-01-{i:02d}", 100.0 + i) for i in range(1, 22)]
    assert rd.series_change_pct(points, 20) == round((121.0 / 101.0 - 1.0) * 100.0, 4)
    assert rd.series_change_pct(points[:10], 20) is None


def test_coinmetrics_activity_metrics_zscore_and_as_of():
    rows = []
    for i in range(100):
        rows.append({
            "time": f"2026-{1 + i // 28:02d}-{1 + i % 28:02d}T00:00:00.000000000Z",
            "HashRate": str(100 + i),
            "FeeTotNtv": str(10 + i * 0.1),
            "TxCnt": str(1000 + i),
            "AdrActCnt": str(500 + i),
        })
    out = rd.coinmetrics_activity_metrics({"data": rows}, window=90)
    assert set(out) == {"hash_z90", "fees_z90", "tx_z90", "addr_z90"}
    assert all(item["value"] > 0 for item in out.values())
    assert out["hash_z90"]["as_of"] == rows[-1]["time"][:10]


def test_coinmetrics_activity_metrics_partial_and_empty():
    assert rd.coinmetrics_activity_metrics({}) == {}
    rows = [{"time": f"2026-01-{i:02d}T00:00:00Z", "TxCnt": str(1000 + i)} for i in range(1, 15)]
    out = rd.coinmetrics_activity_metrics({"data": rows})
    assert list(out) == ["tx_z90"]
