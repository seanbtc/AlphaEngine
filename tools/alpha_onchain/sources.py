"""链上数据抓取：BGeometrics（免费档）+ CoinMetrics Community。

设计目标
--------
- 幂等缓存：原始数据落到 ``KlinesData/FACTORS/raw/onchain/``，重复运行不重复下载；
- 限速友好：BGeometrics 免费档 10 请求/小时，抓取失败不阻塞其它源；
- 可审计：保留 ``as_of/fetched_at/source``，解析字段名变化时回退到“第一个非时间字段”；
- 不引入新依赖（requests + pandas）。
"""
from __future__ import annotations

import json
import os
import time
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from typing import Iterable

import pandas as pd
import requests

from . import catalog

ROOT = Path(__file__).resolve().parents[3]
RAW_DIR = ROOT / "KlinesData" / "FACTORS" / "raw" / "onchain"
OUT_DIR = ROOT / "KlinesData" / "FACTORS" / "1d" / "onchain"
USER_AGENT = "investment-alpha-onchain/0.1 (+research)"

BGEOMETRICS_BASE = "https://bitcoin-data.com/api/v1"
COINMETRICS_BASE = "https://community-api.coinmetrics.io/v4/timeseries/asset-metrics"
HTTP_TIMEOUT = 30
BGEOMETRICS_RATE_LIMIT_PER_HOUR = 10


class SourceError(RuntimeError):
    """数据源不可用/返回非法。"""


class RateLimitError(SourceError):
    """供应商限速；调用方应保留已抓取部分并稍后重试。"""


def _now_iso() -> str:
    return datetime.now(timezone.utc).replace(microsecond=0).isoformat()


def _session() -> requests.Session:
    session = requests.Session()
    session.headers.update({"User-Agent": USER_AGENT, "Accept": "application/json"})
    return session


def _today() -> date:
    return datetime.now(timezone.utc).date()


def _date_text(value: str | date | datetime | None, default: date) -> str:
    if value is None:
        return default.isoformat()
    if isinstance(value, datetime):
        return value.date().isoformat()
    if isinstance(value, date):
        return value.isoformat()
    return str(value)[:10]


def _read_csv(path: Path) -> pd.DataFrame:
    frame = pd.read_csv(path)
    if "date" in frame.columns:
        frame["date"] = pd.to_datetime(frame["date"], errors="coerce")
        frame = frame.dropna(subset=["date"]).set_index("date").sort_index()
    else:
        frame.index = pd.to_datetime(frame.index, errors="coerce")
        frame = frame[~frame.index.isna()].sort_index()
    frame.index = pd.to_datetime(frame.index).tz_localize(None)
    return frame


def _write_csv(frame: pd.DataFrame, path: Path) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.name + ".tmp")
    out = frame.copy()
    out.index = pd.to_datetime(out.index)
    out.index.name = "date"
    out.to_csv(tmp, compression="gzip")
    os.replace(tmp, path)
    return path


def _request_json(url: str, *, params: dict | None = None, session: requests.Session | None = None,
                  timeout: int = HTTP_TIMEOUT, retries: int = 3) -> dict | list:
    session = session or _session()
    last_error: Exception | None = None
    for attempt in range(retries):
        try:
            response = session.get(url, params=params, timeout=timeout)
            if response.status_code == 200:
                try:
                    return response.json()
                except ValueError as exc:
                    raise SourceError(f"返回非 JSON: {url} :: {exc}") from exc
            if response.status_code == 429:
                text = response.text[:500]
                raise RateLimitError(
                    "供应商限速（BGeometrics 免费档 10 请求/小时）；已抓取数据保留，"
                    f"请稍后重试。响应: {text}"
                )
            if 400 <= response.status_code < 500:
                raise SourceError(f"HTTP {response.status_code}: {url} :: {response.text[:300]}")
            last_error = SourceError(f"HTTP {response.status_code}: {url}")
        except requests.RequestException as exc:
            last_error = exc
        time.sleep(1.0 * (attempt + 1))
    raise SourceError(f"GET 失败（{retries} 次）: {url} :: {last_error}")


# --------------------------------------------------------------------------------------
# BGeometrics
# --------------------------------------------------------------------------------------
_TIME_KEYS = {"d", "date", "unixTs", "timestamp", "t"}


def parse_bgeometrics(payload: dict | list, column: str) -> pd.Series:
    """解析 BGeometrics JSON → Series(index=UTC date, name=column).

    兼容两种结构：``[{d, unixTs, <metric>}, ...]`` 或 ``{data: [...]}``。
    字段名可能随供应商变化，因此优先按列名匹配，匹配不到时取第一个非时间字段。
    """
    rows = payload.get("data") if isinstance(payload, dict) else payload
    if not isinstance(rows, list) or not rows:
        raise SourceError("BGeometrics 返回为空或结构非法")
    values: list[tuple[pd.Timestamp, float]] = []
    normalized = column.replace("_", "").lower()
    for row in rows:
        if not isinstance(row, dict):
            continue
        raw_date = row.get("d") or row.get("date") or row.get("t")
        if raw_date is None:
            continue
        candidates = [
            (key, value) for key, value in row.items()
            if key not in _TIME_KEYS and isinstance(value, (int, float))
            and not str(key).endswith("_status")
        ]
        if not candidates:
            continue
        picked = None
        for key, value in candidates:
            if key.replace("_", "").lower() == normalized:
                picked = value
                break
        if picked is None:
            picked = candidates[0][1]
        try:
            stamp = pd.to_datetime(raw_date, errors="coerce")
            if pd.isna(stamp):
                continue
            values.append((stamp.normalize(), float(picked)))
        except (TypeError, ValueError):
            continue
    if not values:
        raise SourceError(f"BGeometrics 无有效数值字段: {column}")
    series = pd.Series(
        [value for _, value in values],
        index=pd.DatetimeIndex([stamp for stamp, _ in values], name="date"),
        name=column,
        dtype="float64",
    )
    series = series[~series.index.duplicated(keep="last")].sort_index()
    return series


def _bgeometrics_cache(metric: catalog.Metric) -> Path:
    return RAW_DIR / "bgeometrics" / f"{metric.id}.csv.gz"


def fetch_bgeometrics_metric(
    metric: catalog.Metric,
    *,
    start: str = "2010-07-01",
    end: str | None = None,
    refresh: bool = False,
    session: requests.Session | None = None,
    sleep_seconds: float = 1.0,
) -> pd.Series:
    """抓单个 BGeometrics 指标（增量缓存）。"""
    end_text = _date_text(end, _today())
    cache = _bgeometrics_cache(metric)
    cached: pd.Series | None = None
    if cache.exists() and not refresh:
        try:
            frame = _read_csv(cache)
            if metric.column in frame.columns:
                cached = frame[metric.column].dropna().astype(float)
        except (OSError, ValueError):
            cached = None
    if cached is not None and not cached.empty:
        last = cached.index.max().date()
        start_text = (last - timedelta(days=7)).isoformat()
        if last >= datetime.fromisoformat(end_text).date():
            return cached
    else:
        start_text = start

    payload = None
    series = None
    four_years_ago = (_today() - timedelta(days=4 * 365 + 7)).isoformat()
    try:
        payload = _request_json(
            f"{BGEOMETRICS_BASE}/{metric.endpoint}",
            params={"startday": start_text, "endday": end_text},
            session=session,
        )
        series = parse_bgeometrics(payload, metric.column)
    except RateLimitError:
        raise
    except SourceError:
        # 免费档可能拒绝过早的 startday；回退到最近 4 年再试一次
        if start_text >= four_years_ago:
            raise
        payload = _request_json(
            f"{BGEOMETRICS_BASE}/{metric.endpoint}",
            params={"startday": four_years_ago, "endday": end_text},
            session=session,
        )
        series = parse_bgeometrics(payload, metric.column)
    if cached is not None and not cached.empty:
        series = pd.concat([cached, series])
        series = series[~series.index.duplicated(keep="last")].sort_index()
    frame = series.to_frame(metric.column)
    _write_csv(frame, cache)
    if sleep_seconds > 0:
        time.sleep(sleep_seconds)
    return series


def load_bgeometrics(metric_id: str) -> pd.Series | None:
    metric = catalog.by_id(metric_id)
    cache = _bgeometrics_cache(metric)
    if not cache.exists():
        return None
    try:
        frame = _read_csv(cache)
    except (OSError, ValueError):
        return None
    if metric.column not in frame.columns:
        return None
    series = frame[metric.column].dropna().astype(float)
    return series if not series.empty else None


# --------------------------------------------------------------------------------------
# CoinMetrics
# --------------------------------------------------------------------------------------
def _coinmetrics_cache() -> Path:
    return RAW_DIR / "coinmetrics" / "btc_daily.csv.gz"


def parse_coinmetrics(payload: dict) -> pd.DataFrame:
    rows = payload.get("data")
    if not isinstance(rows, list):
        raise SourceError("CoinMetrics 返回缺少 data 数组")
    records: list[dict] = []
    for row in rows:
        if not isinstance(row, dict) or "time" not in row:
            continue
        parsed: dict = {"date": row["time"]}
        for key, value in row.items():
            if key in ("asset", "time"):
                continue
            if key.endswith("-status") or key.endswith("-status-time"):
                continue
            try:
                parsed[key] = float(value)
            except (TypeError, ValueError):
                continue
        records.append(parsed)
    if not records:
        return pd.DataFrame()
    frame = pd.DataFrame(records)
    frame["date"] = pd.to_datetime(frame["date"], errors="coerce", utc=True).dt.tz_localize(None)
    frame = frame.dropna(subset=["date"]).set_index("date").sort_index()
    return frame


def fetch_coinmetrics(
    *,
    start: str = "2010-07-01",
    end: str | None = None,
    refresh: bool = False,
    session: requests.Session | None = None,
    page_size: int = 10000,
) -> pd.DataFrame:
    """抓 CoinMetrics Community 长历史日频（一次请求多指标 + 分页）。"""
    end_text = _date_text(end, _today())
    cache = _coinmetrics_cache()
    if cache.exists() and not refresh:
        try:
            cached = _read_csv(cache)
        except (OSError, ValueError):
            cached = pd.DataFrame()
        if not cached.empty:
            last = cached.index.max().date()
            if last >= datetime.fromisoformat(end_text).date():
                return cached
            start_text = (last - timedelta(days=7)).isoformat()
            # 缓存文件是重命名后的列（mvrv/...）；增量合并前先还原成 CoinMetrics 端点名，
            # 否则旧行在 fresh[endpoint] 中不存在，会被写成 NaN（2026-12-09 实测踩坑）。
            cached = cached.rename(columns={
                metric.column: metric.endpoint for metric in catalog.COINMETRICS_METRICS
            })
        else:
            start_text = start
    else:
        cached = pd.DataFrame()
        start_text = start

    metrics = ",".join(metric.endpoint for metric in catalog.COINMETRICS_METRICS)
    params = {
        "assets": "btc",
        "metrics": metrics,
        "frequency": "1d",
        "page_size": max(100, min(page_size, 10000)),
        "start_time": start_text,
        "end_time": end_text,
    }
    frames: list[pd.DataFrame] = []
    next_token: str | None = None
    seen_pages = 0
    while True:
        if next_token:
            params["next_page_token"] = next_token
        else:
            params.pop("next_page_token", None)
        payload = _request_json(COINMETRICS_BASE, params=params, session=session)
        frame = parse_coinmetrics(payload)
        if not frame.empty:
            frames.append(frame)
        next_token = payload.get("next_page_token") if isinstance(payload, dict) else None
        seen_pages += 1
        if not next_token or seen_pages >= 100:
            break
    if not frames:
        raise SourceError("CoinMetrics 返回无有效数据")
    fresh = pd.concat(frames).sort_index()
    fresh = fresh[~fresh.index.duplicated(keep="last")]
    if not cached.empty:
        fresh = pd.concat([cached, fresh])
        fresh = fresh[~fresh.index.duplicated(keep="last")].sort_index()
    # 把 CoinMetrics 字段重命名为本包统一列名
    renamed = pd.DataFrame(index=fresh.index)
    for metric in catalog.COINMETRICS_METRICS:
        if metric.endpoint in fresh.columns:
            renamed[metric.column] = fresh[metric.endpoint]
    renamed.index.name = "date"
    _write_csv(renamed, cache)
    return renamed


def load_coinmetrics() -> pd.DataFrame | None:
    cache = _coinmetrics_cache()
    if not cache.exists():
        return None
    try:
        frame = _read_csv(cache)
    except (OSError, ValueError):
        return None
    return frame if not frame.empty else None


# --------------------------------------------------------------------------------------
# 一次抓取
# --------------------------------------------------------------------------------------
def fetch_all(
    *,
    start: str = "2010-07-01",
    end: str | None = None,
    refresh: bool = False,
    bgeometrics_metrics: Iterable[str] | None = None,
    include_coinmetrics: bool = True,
    sleep_seconds: float = 1.0,
) -> dict:
    """抓取链上数据；单源失败不阻塞其它源，返回 QC 摘要。"""
    session = _session()
    report: dict = {
        "started_at": _now_iso(),
        "start": start,
        "end": _date_text(end, _today()),
        "sources": {},
        "errors": [],
        "warnings": [],
    }
    if include_coinmetrics:
        try:
            frame = fetch_coinmetrics(start=start, end=end, refresh=refresh, session=session)
            report["sources"]["coinmetrics"] = {
                "ok": True, "rows": int(len(frame)),
                "start": str(frame.index.min().date()) if len(frame) else None,
                "end": str(frame.index.max().date()) if len(frame) else None,
                "columns": list(frame.columns),
            }
        except Exception as exc:  # noqa: BLE001 - 单源隔离
            report["errors"].append(f"coinmetrics: {exc}")

    metric_ids = list(bgeometrics_metrics or catalog.DEFAULT_BGEOMETRICS_IDS)
    for metric_id in metric_ids:
        metric = catalog.by_id(metric_id)
        try:
            series = fetch_bgeometrics_metric(
                metric, start=start, end=end, refresh=refresh, session=session,
                sleep_seconds=sleep_seconds,
            )
            report["sources"][metric.id] = {
                "ok": True, "rows": int(len(series)),
                "start": str(series.index.min().date()) if len(series) else None,
                "end": str(series.index.max().date()) if len(series) else None,
                "column": metric.column,
            }
        except RateLimitError as exc:
            report["errors"].append(f"{metric.id}: {exc}")
            report["warnings"].append(
                "BGeometrics 已限速：已抓取的指标保留；其余指标稍后单独重试"
            )
            break
        except Exception as exc:  # noqa: BLE001
            report["errors"].append(f"{metric.id}: {exc}")
    report["finished_at"] = _now_iso()
    return report
