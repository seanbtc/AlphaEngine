#!/bin/bash
# 每日刷新 AlphaEngine 链上数据集（BGeometrics + CoinMetrics）+ DataPack。
# 由 ubuntu crontab 调用；只写 KlinesData/FACTORS 缓存与 AlphaEngine 数据，不碰交易/服务。
set -u
cd /home/bot/AlphaEngine || exit 1
LOG=/home/bot/logs/alpha_onchain_fetch.log
mkdir -p "$(dirname "$LOG")"
fail_step=""

{
  echo "[$(date -u '+%Y-%m-%dT%H:%M:%SZ')] start"
  /usr/bin/python3 -m tools.alpha_onchain.cli fetch --start 2010-07-01 --end "$(date -u +%F)" || fail_step="fetch"
  if [ -z "$fail_step" ]; then
    /usr/bin/python3 -m tools.alpha_onchain.cli build || fail_step="build"
  fi
  if [ -z "$fail_step" ]; then
    /usr/bin/python3 tools/refresh_datapack.py || fail_step="datapack"
  fi
  if [ -n "$fail_step" ]; then
    echo "[$(date -u '+%Y-%m-%dT%H:%M:%SZ')] FAILED step=$fail_step"
    /usr/bin/python3 - "$fail_step" <<'PY' || echo "[alpha_onchain_daily] alert failed (non-fatal)"
import os, sys
sys.path.insert(0, "/home/bot/AlphaEngine")
from src.alpha import _load_workspace_env
from src.config_loader import load_config
from src.notify import DingTalk
_load_workspace_env()
cfg = load_config()
step = sys.argv[1]
DingTalk(cfg.get("dingtalk", {})).alert(
    "AlphaEngine 数据刷新失败",
    f"步骤: {step}; 日志: /home/bot/logs/alpha_onchain_fetch.log",
)
PY
    exit 1
  fi
  echo "[$(date -u '+%Y-%m-%dT%H:%M:%SZ')] done"
} >> "$LOG" 2>&1
