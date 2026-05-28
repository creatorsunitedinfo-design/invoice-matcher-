"""API利用量・コストの追跡（CSVログ + 月次集計）"""
from __future__ import annotations
import csv
from datetime import datetime
from pathlib import Path

import pandas as pd

from .config import LOG_DIR
from .models import CostRecord


COST_LOG = LOG_DIR / "api_cost.csv"
_COLUMNS = ["timestamp", "model", "input_tokens", "output_tokens",
            "cached_tokens", "estimated_jpy", "image_count", "cache_hit"]


def _ensure_header():
    if not COST_LOG.exists():
        with open(COST_LOG, "w", encoding="utf-8", newline="") as f:
            csv.writer(f).writerow(_COLUMNS)


def record_cost(rec: CostRecord) -> None:
    _ensure_header()
    with open(COST_LOG, "a", encoding="utf-8", newline="") as f:
        csv.writer(f).writerow([
            rec.timestamp, rec.model, rec.input_tokens, rec.output_tokens,
            rec.cached_tokens, rec.estimated_jpy, rec.image_count, rec.cache_hit,
        ])


def load_cost_log() -> pd.DataFrame:
    if not COST_LOG.exists():
        return pd.DataFrame(columns=_COLUMNS)
    return pd.read_csv(COST_LOG)


def monthly_summary(yyyymm: str | None = None) -> dict:
    """指定月（YYYY-MM）の集計。Noneなら今月"""
    df = load_cost_log()
    if df.empty:
        return {"month": yyyymm or datetime.now().strftime("%Y-%m"),
                "calls": 0, "cache_hits": 0, "images": 0, "jpy": 0.0}
    if yyyymm is None:
        yyyymm = datetime.now().strftime("%Y-%m")
    df_m = df[df["timestamp"].astype(str).str.startswith(yyyymm)]
    return {
        "month": yyyymm,
        "calls": int(len(df_m)),
        "cache_hits": int(df_m["cache_hit"].astype(str).str.lower().eq("true").sum()),
        "images": int(df_m["image_count"].sum()) if not df_m.empty else 0,
        "jpy": float(df_m["estimated_jpy"].sum()) if not df_m.empty else 0.0,
    }
