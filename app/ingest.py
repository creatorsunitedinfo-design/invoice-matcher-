"""証憑取り込み（多種対応）

あらゆる証憑を ExtractedTransaction のリストに統一する。
- 画像 / PDF（領収書・請求書）  → マルチモーダルAPI or fixture
- CSV（銀行明細・カード明細）   → カラム自動検出パーサ
"""
from __future__ import annotations
import base64
import hashlib
import io
import json
import re
from datetime import datetime, date
from pathlib import Path
from typing import Optional

import chardet
import pandas as pd
from PIL import Image

from .config import CACHE_DIR, FIXTURES_DIR, Settings
from .models import ExtractedTransaction, TaxRateBreakdown, DocType, Direction, CostRecord
from .cost_tracker import record_cost


IMAGE_EXTS = {".png", ".jpg", ".jpeg", ".webp", ".gif", ".bmp", ".pdf"}
CSV_EXTS = {".csv"}


# =========================================================
#  画像・PDF系：マルチモーダル抽出
# =========================================================
EXTRACTION_PROMPT = """あなたは日本の税務会計に詳しい証憑読み取りの専門家です。
添付された証憑（領収書・レシート・請求書など）を読み取り、以下をJSON形式で返してください。

抽出項目:
- doc_type: 証憑種別。"領収書" | "請求書" | "不明" のいずれか
- direction: 資金の向き。経費・仕入・支払なら "出金"、売上・入金なら "入金"
- txn_date: 取引日（YYYY-MM-DD。年が不明なら null）
- counterparty: 取引先・店名・発行者名
- amount: 総額（整数・円・税込）
- registration_number: インボイス登録番号（"T"+13桁。なければ null）
- tax_breakdown: 税率内訳の配列。各要素 {"rate_percent": 8|10, "taxable_amount": 整数 or null, "tax_amount": 整数 or null}
- description: 品目・用途など摘要のもと（簡潔に）
- suggested_account: 想定される借方勘定科目を日本の一般的な科目名で1つ提案
  （例：消耗品費 / 会議費 / 接待交際費 / 旅費交通費 / 通信費 / 水道光熱費 / 地代家賃 / 新聞図書費 / 仕入高 / 外注工賃 / 支払手数料 / 租税公課 / 雑費 など。売上なら 売上高）
- raw_text: 読み取れたテキスト（参考・200字以内）
- confidence: 0.0〜1.0の自信度
- notes: 不明・判読困難箇所のメモ（なければ null）

注意:
- 数値は整数（カンマ・円記号を除く）
- 不明な項目は null（推測で埋めない）
- JSON以外の文字（説明文・コードブロック記号）は一切出力しない
"""


def hash_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()[:16]


def preview_png_bytes(path: str | Path) -> Optional[bytes]:
    """画像/PDFをプレビュー用PNGバイト列に変換（表示用）。失敗時はNone。"""
    p = Path(path)
    if not p.exists() or p.suffix.lower() not in IMAGE_EXTS:
        return None
    try:
        data, _ = _image_to_png_bytes(p)
        return data
    except Exception:
        return None


def _image_to_png_bytes(path: Path) -> tuple[bytes, str]:
    suffix = path.suffix.lower()
    if suffix == ".pdf":
        import pypdfium2 as pdfium
        pdf = pdfium.PdfDocument(str(path))
        page = pdf[0]
        pil = page.render(scale=2).to_pil()
        buf = io.BytesIO()
        pil.save(buf, format="PNG")
        return buf.getvalue(), "image/png"
    with Image.open(path) as img:
        img = img.convert("RGB")
        buf = io.BytesIO()
        img.save(buf, format="PNG")
        return buf.getvalue(), "image/png"


def _parsed_to_txn(parsed: dict, source_file: str, source_hash: str) -> ExtractedTransaction:
    tb = []
    for item in (parsed.get("tax_breakdown") or []):
        try:
            tb.append(TaxRateBreakdown(**item))
        except Exception:
            continue
    issue = parsed.get("txn_date")
    if isinstance(issue, str) and issue:
        try:
            issue = datetime.strptime(issue, "%Y-%m-%d").date()
        except ValueError:
            issue = None
    else:
        issue = None

    dt_raw = parsed.get("doc_type") or "不明"
    try:
        doc_type = DocType(dt_raw)
    except ValueError:
        doc_type = DocType.UNKNOWN
    dir_raw = parsed.get("direction") or "出金"
    direction = Direction.INCOME if dir_raw == "入金" else Direction.EXPENSE

    return ExtractedTransaction(
        source_file=source_file,
        source_hash=source_hash,
        doc_type=doc_type,
        direction=direction,
        txn_date=issue,
        counterparty=parsed.get("counterparty"),
        amount=parsed.get("amount"),
        registration_number=parsed.get("registration_number"),
        tax_breakdown=tb,
        description=parsed.get("description"),
        suggested_account=parsed.get("suggested_account"),
        raw_text=parsed.get("raw_text"),
        confidence=float(parsed.get("confidence") or 0.0),
        notes=parsed.get("notes"),
    )


def _load_fixture(h: str, source_file: str) -> Optional[ExtractedTransaction]:
    fpath = FIXTURES_DIR / f"{h}.json"
    if not fpath.exists():
        return None
    data = json.loads(fpath.read_text(encoding="utf-8"))
    # 旧Receipt形式fixtureの後方互換
    parsed = {
        "doc_type": data.get("doc_type", "領収書"),
        "direction": data.get("direction", "出金"),
        "txn_date": data.get("txn_date") or data.get("issue_date"),
        "counterparty": data.get("counterparty") or data.get("vendor_name"),
        "amount": data.get("amount") if data.get("amount") is not None else data.get("total_amount"),
        "registration_number": data.get("registration_number"),
        "tax_breakdown": data.get("tax_breakdown", []),
        "description": data.get("description"),
        "suggested_account": data.get("suggested_account"),
        "raw_text": data.get("raw_text"),
        "confidence": data.get("confidence", 1.0),
        "notes": data.get("notes") or data.get("extraction_notes"),
    }
    return _parsed_to_txn(parsed, source_file, h)


def _save_cache(h: str, txn: ExtractedTransaction) -> None:
    (CACHE_DIR / f"{h}.json").write_text(
        txn.model_dump_json(indent=2, exclude={"raw_text"}), encoding="utf-8"
    )


def _load_cache(h: str, source_file: str) -> Optional[ExtractedTransaction]:
    cpath = CACHE_DIR / f"{h}.json"
    if not cpath.exists():
        return None
    data = json.loads(cpath.read_text(encoding="utf-8"))
    data["source_file"] = source_file
    data["source_hash"] = h
    return ExtractedTransaction(**data)


_RETRYABLE = ("503", "UNAVAILABLE", "overload", "429", "RESOURCE_EXHAUSTED", "500", "INTERNAL")


def _extract_via_api(image_bytes: bytes, mime: str, settings: Settings) -> tuple[dict, dict]:
    """Google Gemini（無料枠）で証憑を構造化抽出する。混雑(503等)は自動リトライ。"""
    import time
    from google import genai
    from google.genai import types

    client = genai.Client(api_key=settings.api_key)

    resp = None
    last_err = None
    max_attempts = 4
    for attempt in range(max_attempts):
        try:
            resp = client.models.generate_content(
                model=settings.model,
                contents=[
                    types.Part.from_bytes(data=image_bytes, mime_type=mime),
                    EXTRACTION_PROMPT,
                ],
                config=types.GenerateContentConfig(response_mime_type="application/json"),
            )
            break
        except Exception as e:
            last_err = e
            msg = str(e)
            if any(k in msg for k in _RETRYABLE) and attempt < max_attempts - 1:
                time.sleep(2 ** attempt + 1)  # 2s, 3s, 5s と待ってから再試行
                continue
            raise
    if resp is None:
        raise last_err if last_err else RuntimeError("Gemini呼び出しに失敗しました")

    text = (resp.text or "").strip()
    if text.startswith("```"):
        text = text.strip("`")
        if text.startswith("json"):
            text = text[4:]
        text = text.strip()
    parsed = json.loads(text)
    um = getattr(resp, "usage_metadata", None)
    usage = {
        "input_tokens": getattr(um, "prompt_token_count", 0) or 0,
        "output_tokens": getattr(um, "candidates_token_count", 0) or 0,
        "cached_tokens": 0,
    }
    return parsed, usage


def ingest_image(path: Path, settings: Settings) -> ExtractedTransaction:
    image_bytes, mime = _image_to_png_bytes(path)
    h = hash_bytes(image_bytes)
    source_file = path.name

    if settings.extraction_mode == "fixture":
        txn = _load_fixture(h, source_file)
        if txn is None:
            txn = ExtractedTransaction(
                source_file=source_file, source_hash=h,
                doc_type=DocType.UNKNOWN, confidence=0.0,
                notes=f"fixture未登録。`fixtures/{h}.json` を作成してください。",
            )
        return txn

    cached = _load_cache(h, source_file)
    if cached is not None:
        record_cost(CostRecord(timestamp=datetime.now().isoformat(timespec="seconds"),
                               model=settings.model, cache_hit=True))
        return cached

    parsed, usage = _extract_via_api(image_bytes, mime, settings)
    txn = _parsed_to_txn(parsed, source_file, h)

    # Geminiの無料枠を想定しコストは0円で記録（トークン数は参考に保持）
    record_cost(CostRecord(
        timestamp=datetime.now().isoformat(timespec="seconds"),
        model=settings.model,
        input_tokens=usage["input_tokens"], output_tokens=usage["output_tokens"],
        cached_tokens=0, estimated_jpy=0.0,
        image_count=1, cache_hit=False,
    ))
    _save_cache(h, txn)
    return txn


# =========================================================
#  CSV系：銀行明細・カード明細
# =========================================================
DATE_KEYS = ["利用日", "ご利用日", "ご利用年月日", "取引日", "日付", "決済日", "売上日", "お取引日", "date"]
VENDOR_KEYS = ["利用店名", "ご利用店名", "ご利用先", "利用先", "店名", "加盟店名", "摘要", "お取引内容", "内容", "description"]
AMOUNT_KEYS = ["利用金額", "ご利用金額", "金額", "請求額", "支払金額", "amount"]
WITHDRAW_KEYS = ["お支払金額", "支払金額", "出金", "出金金額", "引出", "お引出し", "withdrawal"]
DEPOSIT_KEYS = ["お預り金額", "預入", "入金", "入金金額", "お預入れ", "deposit"]


def _detect_encoding(path: Path) -> str:
    raw = path.read_bytes()[:65536]
    det = chardet.detect(raw)
    enc = det.get("encoding") or "utf-8"
    if enc.lower() in ("ascii", "windows-1252"):
        try:
            raw.decode("cp932"); enc = "cp932"
        except UnicodeDecodeError:
            pass
    return enc


def _find_col(df: pd.DataFrame, candidates: list[str]) -> Optional[str]:
    norm = {str(c).strip().lower().replace(" ", "").replace("　", ""): c for c in df.columns}
    for key in candidates:
        k = key.strip().lower().replace(" ", "").replace("　", "")
        if k in norm:
            return norm[k]
    for cn, co in norm.items():
        for key in candidates:
            k = key.strip().lower().replace(" ", "").replace("　", "")
            if k and k in cn:
                return co
    return None


def _parse_date(value) -> Optional[date]:
    if value is None or (isinstance(value, float) and pd.isna(value)):
        return None
    s = str(value).strip()
    if not s:
        return None
    for p in ("%Y/%m/%d", "%Y-%m-%d", "%Y.%m.%d", "%Y%m%d", "%y/%m/%d", "%m/%d/%Y"):
        try:
            return datetime.strptime(s, p).date()
        except ValueError:
            continue
    m = re.fullmatch(r"(\d{4})(\d{2})(\d{2})", s)
    if m:
        try:
            return date(int(m[1]), int(m[2]), int(m[3]))
        except ValueError:
            return None
    return None


def _parse_amount(value) -> Optional[int]:
    if value is None or (isinstance(value, float) and pd.isna(value)):
        return None
    s = re.sub(r"[¥,円\s　]", "", str(value).strip())
    if not s or s == "-":
        return None
    try:
        return int(float(s))
    except ValueError:
        return None


def ingest_csv(path: Path) -> list[ExtractedTransaction]:
    enc = _detect_encoding(path)
    raw_lines = path.read_text(encoding=enc, errors="replace").splitlines()
    header_idx = 0
    for i, line in enumerate(raw_lines[:25]):
        if any(k in line for k in DATE_KEYS) and (
            any(k in line for k in AMOUNT_KEYS)
            or any(k in line for k in WITHDRAW_KEYS)
            or any(k in line for k in DEPOSIT_KEYS)
        ):
            header_idx = i
            break

    df = pd.read_csv(path, encoding=enc, skiprows=header_idx, dtype=str, keep_default_na=False)
    df.columns = [str(c).strip() for c in df.columns]

    col_date = _find_col(df, DATE_KEYS)
    col_vendor = _find_col(df, VENDOR_KEYS)
    col_amount = _find_col(df, AMOUNT_KEYS)
    col_withdraw = _find_col(df, WITHDRAW_KEYS)
    col_deposit = _find_col(df, DEPOSIT_KEYS)

    # 銀行明細（出金/入金列あり）か、カード明細（単一金額列）かを判定
    is_bank = bool(col_withdraw or col_deposit)
    doc_type = DocType.BANK if is_bank else DocType.CARD

    if not col_date or not col_vendor:
        raise ValueError(f"CSVのカラム特定に失敗（日付={col_date}, 摘要={col_vendor}）。ヘッダ: {list(df.columns)}")

    source_hash = hash_bytes(path.read_bytes())
    txns: list[ExtractedTransaction] = []
    for _, row in df.iterrows():
        d = _parse_date(row[col_date])
        v = str(row[col_vendor]).strip()
        if d is None or not v:
            continue

        if is_bank:
            w = _parse_amount(row[col_withdraw]) if col_withdraw else None
            dep = _parse_amount(row[col_deposit]) if col_deposit else None
            if w:
                amount, direction = w, Direction.EXPENSE
            elif dep:
                amount, direction = dep, Direction.INCOME
            else:
                continue
        else:
            amount = _parse_amount(row[col_amount]) if col_amount else None
            if not amount or amount == 0:
                continue
            direction = Direction.EXPENSE if amount > 0 else Direction.INCOME
            amount = abs(amount)

        txns.append(ExtractedTransaction(
            source_file=path.name,
            source_hash=source_hash,
            doc_type=doc_type,
            direction=direction,
            txn_date=d,
            counterparty=v,
            amount=amount,
            description=v,
            confidence=1.0,  # CSVは構造化済みなので高信頼
        ))
    return txns


# =========================================================
#  統一エントリ
# =========================================================
def ingest_file(path: str | Path, settings: Settings) -> list[ExtractedTransaction]:
    p = Path(path)
    suffix = p.suffix.lower()
    if suffix in CSV_EXTS:
        return ingest_csv(p)
    if suffix in IMAGE_EXTS:
        return [ingest_image(p, settings)]
    raise ValueError(f"未対応のファイル形式: {suffix}")
