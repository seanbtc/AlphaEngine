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
