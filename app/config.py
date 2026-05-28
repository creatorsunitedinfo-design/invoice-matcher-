"""設定管理：環境変数 + .env + Streamlitセッション設定"""
from __future__ import annotations
import os
from dataclasses import dataclass
from pathlib import Path
from dotenv import load_dotenv

ROOT = Path(__file__).resolve().parent.parent
load_dotenv(ROOT / ".env")

DATA_DIR = ROOT / "data"
CACHE_DIR = ROOT / "cache"
FIXTURES_DIR = ROOT / "fixtures"
UPLOAD_DIR = DATA_DIR / "uploads"
OUTPUT_DIR = DATA_DIR / "output"
LOG_DIR = ROOT / "logs"

for d in (DATA_DIR, CACHE_DIR, FIXTURES_DIR, UPLOAD_DIR, OUTPUT_DIR, LOG_DIR):
    d.mkdir(parents=True, exist_ok=True)

DB_PATH = DATA_DIR / "clients.db"


# Claude モデル価格（USD per 1M tokens, 2026年初時点の概算）
# 為替変動・価格改定で揺れるので、JPY_PER_USD と合わせて画面で再計算する
MODEL_PRICING_USD = {
    "claude-haiku-4-5-20251001":   {"input": 1.00, "output": 5.00, "cached_input": 0.10},
    "claude-sonnet-4-6":           {"input": 3.00, "output": 15.00, "cached_input": 0.30},
    "claude-opus-4-7":             {"input": 15.00, "output": 75.00, "cached_input": 1.50},
}


@dataclass
class Settings:
    extraction_mode: str   # "fixture" or "api"
    anthropic_api_key: str
    anthropic_model: str
    date_tolerance_days: int
    amount_tolerance_yen: int
    jpy_per_usd: float

    @classmethod
    def load(cls) -> "Settings":
        return cls(
            extraction_mode=os.getenv("EXTRACTION_MODE", "fixture").lower(),
            anthropic_api_key=os.getenv("ANTHROPIC_API_KEY", "").strip(),
            anthropic_model=os.getenv("ANTHROPIC_MODEL", "claude-haiku-4-5-20251001").strip(),
            date_tolerance_days=int(os.getenv("DATE_TOLERANCE_DAYS", "3")),
            amount_tolerance_yen=int(os.getenv("AMOUNT_TOLERANCE_YEN", "0")),
            jpy_per_usd=float(os.getenv("JPY_PER_USD", "150")),
        )

    @property
    def is_api_mode(self) -> bool:
        return self.extraction_mode == "api"

    @property
    def pricing(self) -> dict:
        return MODEL_PRICING_USD.get(self.anthropic_model, MODEL_PRICING_USD["claude-haiku-4-5-20251001"])
