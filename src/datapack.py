"""定量数据包（只读，失败不阻塞主流程）.

把研究侧已落盘的日频因子（KlinesData/FACTORS/1d）与可选的实时刷新文件
（data/datapack_live.json）合并成给 AI 的“衍生品 / 宏观 / 稳定币 / 链上补充”
上下文，并显式标注覆盖率、过期和缺失。

设计口径：
- 本地因子用于历史分位/连续性与缺失回退；
- 实时文件（由 tools/refresh_datapack.py 生成）优先用于最新值；
- 任何文件缺失/损坏/过期都不抛异常，只降低 coverage 并标记 stale；
- AI 看到的是“值 + z/分位 + as_of + 是否过期”，而不是裸数字。
"""
from __future__ import annotations

import csv
import gzip
import json
import math
import os
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Iterable

_REPO_ROOT = Path(__file__).resolve().parents[2]
_DEFAULT_FACTOR_DIR = _REPO_ROOT / "KlinesData" / "FACTORS" / "1d"
_DEFAULT_LIVE_FILE = _REPO_ROOT / "AlphaEngine" / "data" / "datapack_live.json"

# block, key, file, label, unit, scale, z_file, stale_days
# unit: pct(百分数显示) / bps / num / z
# scale: 本地值 -> 显示值的乘数（0.005 -> 0.5% 用 100）
_SPECS: tuple[dict[str, Any], ...] = (
    # 衍生品 / 杠杆
    {"block": "derivatives", "key": "funding_ann", "file": "fund_ann.csv.gz",
     "label": "资金费年化", "unit": "pct", "scale": 1.0,
     "z_file": "fund_z30.csv.gz", "stale_days": 2},
    {"block": "derivatives", "key": "funding_cum7", "file": "fund_cum7.csv.gz",
     "label": "资金费7d累计", "unit": "pct", "scale": 100.0,
     "z_file": None, "stale_days": 2},
    {"block": "derivatives", "key": "oi_chg_z30", "file": "dv_oi_chg_z30.csv.gz",
     "label": "OI变化Z30", "unit": "z", "scale": 1.0,
     "z_file": None, "stale_days": 2},
    {"block": "derivatives", "key": "oi_level_z30", "file": "dv_oi_z30.csv.gz",
     "label": "OI水平Z30", "unit": "z", "scale": 1.0,
     "z_file": None, "stale_days": 2},
    {"block": "derivatives", "key": "basis_bps", "file": "dv_basis_bps.csv.gz",
     "label": "基差", "unit": "bps", "scale": 1.0,
     "z_file": "dv_basis_z30.csv.gz", "stale_days": 2},
    # 宏观 / 流动性
    # DTWEXBGS（FRED H.10）周更且周末有发布滞后，12 天内视为新鲜；超过则标 stale
    {"block": "macro", "key": "dxy_chg20", "file": "macro_dxy_chg20.csv.gz",
     "label": "DXY 20d变化", "unit": "pct", "scale": 1.0,
     "z_file": None, "stale_days": 12},
    {"block": "macro", "key": "dgs10", "file": "macro_dgs10.csv.gz",
     "label": "US10Y", "unit": "pct", "scale": 1.0,
     "z_file": None, "stale_days": 7},
    {"block": "macro", "key": "real_yield", "file": "macro_real_yield.csv.gz",
     "label": "实际利率", "unit": "pct", "scale": 1.0,
     "z_file": None, "stale_days": 7},
    {"block": "macro", "key": "slope_2s10s", "file": "macro_slope_2s10s.csv.gz",
     "label": "2s10s利差", "unit": "num", "scale": 1.0,
     "z_file": None, "stale_days": 7},
    {"block": "macro", "key": "spx_ret20", "file": "macro_spx_ret20.csv.gz",
     "label": "SPX 20d变化", "unit": "pct", "scale": 1.0,
     "z_file": "macro_spx_z90.csv.gz", "stale_days": 7},
    {"block": "macro", "key": "vix", "file": "macro_vix.csv.gz",
     "label": "VIX", "unit": "num", "scale": 1.0,
     "z_file": "macro_vix_z90.csv.gz", "stale_days": 7},
    # 稳定币 / 场内流动性
    {"block": "stablecoin", "key": "chg7", "file": "stbl_chg7.csv.gz",
     "label": "稳定币7d变化", "unit": "pct", "scale": 100.0,
     "z_file": None, "stale_days": 3},
    {"block": "stablecoin", "key": "chg30", "file": "stbl_chg30.csv.gz",
     "label": "稳定币30d变化", "unit": "pct", "scale": 100.0,
     "z_file": None, "stale_days": 3},
    {"block": "stablecoin", "key": "supply_z90", "file": "stbl_z90.csv.gz",
     "label": "稳定币供应Z90", "unit": "z", "scale": 1.0,
     "z_file": None, "stale_days": 3},
    # 链上活动补充（z90）
    {"block": "onchain_supplement", "key": "hash_z90", "file": "onchain_hash_z90.csv.gz",
     "label": "哈希率Z90", "unit": "z", "scale": 1.0,
     "z_file": None, "stale_days": 3},
    {"block": "onchain_supplement", "key": "fees_z90", "file": "onchain_fees_z90.csv.gz",
     "label": "手续费Z90", "unit": "z", "scale": 1.0,
     "z_file": None, "stale_days": 3},
    {"block": "onchain_supplement", "key": "tx_z90", "file": "onchain_tx_z90.csv.gz",
     "label": "交易数Z90", "unit": "z", "scale": 1.0,
     "z_file": None, "stale_days": 3},
    {"block": "onchain_supplement", "key": "addr_z90", "file": "onchain_addr_z90.csv.gz",
     "label": "活跃地址Z90", "unit": "z", "scale": 1.0,
     "z_file": None, "stale_days": 3},
)

_BLOCK_TITLES = {
    "derivatives": "衍生品 / 杠杆",
    "macro": "宏观 / 流动性",
    "stablecoin": "稳定币 / 场内资金",
    "onchain_supplement": "链上活动补充",
}

_SERIES_CACHE: dict[str, tuple[float, list[tuple[str, float]]]] = {}


def _resolve(value: str | Path | None, default: Path) -> Path:
    if not value:
        return default
    path = Path(str(value)).expanduser()
    return path if path.is_absolute() else (_REPO_ROOT / path).resolve()


def _num(value) -> float | None:
    try:
        number = float(value)
    except (TypeError, ValueError):
        return None
    return number if math.isfinite(number) else None


def _parse_date(value: str) -> datetime | None:
    text = str(value or "").strip()
    if not text:
        return None
    try:
        return datetime.fromisoformat(text[:19]).replace(tzinfo=timezone.utc)
    except (TypeError, ValueError):
        return None


def read_series(path: Path) -> list[tuple[str, float]]:
    """读取 gzip CSV 的 (date, value) 序列；失败返回 []，按 mtime 缓存。"""
    try:
        mtime = path.stat().st_mtime
    except OSError:
        return []
    cached = _SERIES_CACHE.get(str(path))
    if cached and cached[0] == mtime:
        return cached[1]
    rows: list[tuple[str, float]] = []
    try:
        with gzip.open(path, "rt", encoding="utf-8", newline="") as handle:
            reader = csv.reader(handle)
            header = next(reader, None)
            if not header or len(header) < 2:
                return []
            for row in reader:
                if len(row) < 2:
                    continue
                date_text = str(row[0]).strip()
                value = _num(row[1])
                if date_text and value is not None:
                    rows.append((date_text, value))
    except (OSError, EOFError, ValueError):
        return []
    rows.sort(key=lambda item: item[0])
    _SERIES_CACHE[str(path)] = (mtime, rows)
    return rows


def latest_point(series: Iterable[tuple[str, float]], as_of: datetime) -> tuple[str, float] | None:
    latest = None
    for date_text, value in series:
        stamp = _parse_date(date_text)
        if stamp is None or stamp > as_of:
            continue
        latest = (date_text, value)
    return latest


def percentile(series: list[tuple[str, float]], value: float, as_of: datetime,
               years: float = 4.0) -> float | None:
    cutoff = as_of.timestamp() - max(1.0, years) * 365.0 * 86400.0
    values = []
    for date_text, item in series:
        stamp = _parse_date(date_text)
        if stamp is None or stamp.timestamp() < cutoff or stamp > as_of:
            continue
        values.append(item)
    if len(values) < 30:
        return None
    return round(sum(1 for item in values if item <= value) / len(values), 4)


def load_live(path: Path) -> dict:
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError, TypeError):
        return {}
    return data if isinstance(data, dict) else {}


def _live_entry(live: dict, block: str, key: str) -> tuple[float | None, str]:
    """读取 live 值及其观测日期；兼容数字值与 {"value", "as_of"} 对象。"""
    item = (live.get(block) or {}).get(key)
    if isinstance(item, dict):
        return _num(item.get("value")), str(item.get("as_of") or "").strip()
    return _num(item), ""


def _live_value(live: dict, block: str, key: str) -> float | None:
    return _live_entry(live, block, key)[0]


def _format_value(value: float | None, unit: str, scale: float) -> str:
    if value is None:
        return "—"
    shown = value * scale
    if unit == "z":
        return f"{shown:+.2f}"
    if unit == "bps":
        return f"{shown:+.1f} bps"
    if unit == "pct":
        return f"{shown:+.2f}%"
    return f"{shown:.2f}"


def collect_datapack(cfg: dict | None = None, *, now: datetime | None = None) -> dict:
    """合并本地因子与实时刷新文件，返回 blocks/quality；绝不抛异常。"""
    cfg = cfg or {}
    as_of_now = now or datetime.now(timezone.utc)
    factor_dir = _resolve(cfg.get("factor_dir"), _DEFAULT_FACTOR_DIR)
    live_file = _resolve(cfg.get("live_file"), _DEFAULT_LIVE_FILE)
    live = load_live(live_file)
    live_as_of = _parse_date(str(live.get("as_of") or "")) or None
    live_max_age_hours = float(cfg.get("live_max_age_hours", 36) or 36)
    years = float(cfg.get("percentile_years", 4.0) or 4.0)

    blocks: dict[str, dict[str, dict]] = {}
    stale: list[str] = []
    missing: list[str] = []
    available = 0
    fresh = 0
    total = 0

    for spec in _SPECS:
        total += 1
        block = spec["block"]
        key = spec["key"]
        series = read_series(factor_dir / spec["file"])
        local_latest = latest_point(series, as_of_now)
        local_value = local_latest[1] if local_latest else None
        local_date = local_latest[0] if local_latest else ""

        live_value, live_obs_date = _live_entry(live, block, key)
        live_point = _parse_date(live_obs_date) if live_obs_date else live_as_of
        live_age_days = None
        if live_value is not None and live_point is not None:
            live_age_days = max(0.0, (as_of_now - live_point).total_seconds() / 86400.0)
        if live_obs_date:
            # 逐项观测日期存在时，按真实观测日判断新鲜度（由 spec.stale_days 标 stale），
            # 不用 live 文件写入时间掩盖上游（如 FRED 周更）滞后。
            use_live = (live_value is not None and live_point is not None
                        and live_point <= as_of_now)
        else:
            use_live = (live_value is not None and live_age_days is not None
                        and live_age_days * 24.0 <= live_max_age_hours)
        value = live_value if use_live else local_value
        source = "live" if use_live else ("local" if local_value is not None else "missing")
        point_date = live_point.strftime("%Y-%m-%d") if use_live and live_point else local_date
        if use_live:
            age_days = live_age_days or 0.0
        elif local_date:
            stamp = _parse_date(local_date)
            age_days = max(0.0, (as_of_now - stamp).total_seconds() / 86400.0) if stamp else None
        else:
            age_days = None

        z_value = None
        z_age_days = None
        if spec.get("z_file"):
            z_series = read_series(factor_dir / spec["z_file"])
            z_latest = latest_point(z_series, as_of_now)
            z_value = z_latest[1] if z_latest else None
            if z_latest:
                z_stamp = _parse_date(z_latest[0])
                z_age_days = (max(0.0, (as_of_now - z_stamp).total_seconds() / 86400.0)
                              if z_stamp else None)
            # 实时文件也可直接给 z（视为新鲜）
            z_live = _live_value(live, block, f"{key}_z")
            if z_live is not None:
                z_value = z_live
                z_age_days = 0.0
            # 本地 z 过期时不展示，避免“实时值 + 68 天前 z”的错配
            if z_value is not None and z_age_days is not None \
                    and z_age_days > float(spec["stale_days"] or 3):
                z_value = None
        pct = percentile(series, value, as_of_now, years) if value is not None else None

        item = {
            "value": value,
            "display": _format_value(value, spec["unit"], float(spec["scale"])),
            "unit": spec["unit"],
            "z": z_value,
            "pct_4y": pct,
            "as_of": point_date,
            "age_days": round(age_days, 2) if age_days is not None else None,
            "source": source,
        }
        if value is None:
            missing.append(f"{block}.{key}")
        else:
            available += 1
        is_stale = age_days is not None and age_days > float(spec["stale_days"] or 3)
        if is_stale:
            stale.append(f"{block}.{key}")
        elif value is not None:
            fresh += 1
        blocks.setdefault(block, {})[key] = item

    # coverage 按“新鲜可用”计，避免“100% 覆盖但全部过期”的误导。
    coverage = round(fresh / total, 4) if total else 0.0
    dates = [item["as_of"] for items in blocks.values() for item in items.values() if item.get("as_of")]
    return {
        "available": available > 0,
        "as_of": max(dates) if dates else "",
        "live_as_of": live_as_of.strftime("%Y-%m-%dT%H:%M:%SZ") if live_as_of else "",
        "factor_dir": str(factor_dir),
        "live_file": str(live_file),
        "blocks": blocks,
        "quality": {
            "coverage": coverage,
            "fresh": fresh,
            "available": available,
            "total": total,
            "stale": stale,
            "missing": missing,
        },
    }


def summarize_datapack(datapack: dict | None) -> dict:
    """压缩为可写入 prediction_log 的审计摘要。"""
    if not isinstance(datapack, dict) or not datapack.get("available"):
        return {}
    values = {}
    for block, items in (datapack.get("blocks") or {}).items():
        for key, item in (items or {}).items():
            if not isinstance(item, dict) or item.get("value") is None:
                continue
            values[f"{block}.{key}"] = {
                "value": item.get("value"),
                "z": item.get("z"),
                "pct_4y": item.get("pct_4y"),
                "as_of": item.get("as_of"),
                "source": item.get("source"),
                "age_days": item.get("age_days"),
            }
    return {
        "as_of": datapack.get("as_of"),
        "quality": datapack.get("quality"),
        "values": values,
    }


def format_datapack_context(datapack: dict | None) -> str:
    """把 DataPack 压成给 AI 的短文本；不可用时返回空串。"""
    if not isinstance(datapack, dict) or not datapack.get("available"):
        return ""
    blocks = datapack.get("blocks") or {}
    lines: list[str] = ["", "## 定量数据包（辅助证据；过期/缺失会降低置信度）"]
    for block_id, title in _BLOCK_TITLES.items():
        items = blocks.get(block_id) or {}
        if not items:
            continue

        def part(key: str) -> str:
            item = items.get(key) or {}
            if item.get("value") is None:
                return "—"
            text = f"{item.get('display', '—')}"
            if item.get("z") is not None:
                text += f" (Z {float(item['z']):+.2f})"
            if item.get("pct_4y") is not None:
                text += f" (4y分位 {float(item['pct_4y']):.0%})"
            if item.get("age_days") is not None and float(item["age_days"]) > 3:
                text += f" [过期 {float(item['age_days']):.0f}d]"
            return text

        if block_id == "derivatives":
            lines.append(f"- {title}：资金费 {part('funding_ann')}；7d累计 {part('funding_cum7')}；"
                         f"OI {part('oi_level_z30')}；OI变化 {part('oi_chg_z30')}；基差 {part('basis_bps')}")
        elif block_id == "macro":
            lines.append(f"- {title}：DXY20d {part('dxy_chg20')}；US10Y {part('dgs10')}；"
                         f"实际利率 {part('real_yield')}；2s10s {part('slope_2s10s')}；"
                         f"SPX20d {part('spx_ret20')}；VIX {part('vix')}")
        elif block_id == "stablecoin":
            lines.append(f"- {title}：7d {part('chg7')}；30d {part('chg30')}；供应 {part('supply_z90')}")
        else:
            lines.append(f"- {title}：哈希 {part('hash_z90')}；手续费 {part('fees_z90')}；"
                         f"交易数 {part('tx_z90')}；活跃地址 {part('addr_z90')}")
    quality = datapack.get("quality") or {}
    cov = quality.get("coverage")
    stale = quality.get("stale") or []
    missing = quality.get("missing") or []
    quality_bits = [f"覆盖 {float(cov):.0%}" if cov is not None else "覆盖 —"]
    if stale:
        quality_bits.append("过期: " + ", ".join(stale[:6]) + ("..." if len(stale) > 6 else ""))
    if missing:
        quality_bits.append("缺失: " + ", ".join(missing[:6]) + ("..." if len(missing) > 6 else ""))
    lines.append("- 数据质量：" + "；".join(quality_bits))
    return "\n".join(lines) + "\n"
