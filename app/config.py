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


# Google Gemini モデル（Google AI Studio の無料枠で利用可能）
GEMINI_MODELS = ["gemini-2.0-flash", "gemini-2.5-flash", "gemini-1.5-flash"]
GEMINI_KEY_URL = "https://aistudio.google.com/apikey"


@dataclass
class Settings:
    extraction_mode: str   # "fixture" or "api"
    api_key: str           # Gemini APIキー（各ユーザーが自分のキーを入力）
    model: str             # Geminiモデル名
    date_tolerance_days: int
    amount_tolerance_yen: int
    jpy_per_usd: float

    @classmethod
    def load(cls) -> "Settings":
        return cls(
            extraction_mode=os.getenv("EXTRACTION_MODE", "fixture").lower(),
            api_key=os.getenv("GEMINI_API_KEY", "").strip(),
            model=os.getenv("GEMINI_MODEL", "gemini-2.0-flash").strip(),
            date_tolerance_days=int(os.getenv("DATE_TOLERANCE_DAYS", "3")),
            amount_tolerance_yen=int(os.getenv("AMOUNT_TOLERANCE_YEN", "0")),
            jpy_per_usd=float(os.getenv("JPY_PER_USD", "150")),
        )

    @property
    def is_api_mode(self) -> bool:
        return self.extraction_mode == "api"

    # --- 後方互換（旧Claude経路コードが参照しても落ちないように）---
    @property
    def anthropic_api_key(self) -> str:
        return self.api_key

    @property
    def anthropic_model(self) -> str:
        return self.model

    @property
    def pricing(self) -> dict:
        return {"input": 0.0, "output": 0.0, "cached_input": 0.0}
