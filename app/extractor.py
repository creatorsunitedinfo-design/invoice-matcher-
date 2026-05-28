"""領収書抽出モジュール

- fixture モード：画像ハッシュをキーに `fixtures/{hash}.json` を返す（API不要）
- api モード：Claude マルチモーダルAPIで構造化抽出 → `cache/{hash}.json` に保存
"""
from __future__ import annotations
import base64
import hashlib
import io
import json
from datetime import datetime
from pathlib import Path
from typing import Optional

from PIL import Image

from .config import CACHE_DIR, FIXTURES_DIR, Settings
from .models import Receipt, TaxRateBreakdown, CostRecord
from .cost_tracker import record_cost


EXTRACTION_PROMPT = """あなたは日本の領収書・レシートから情報を抽出する専門家です。
添付された画像を読み取り、以下の項目をJSON形式で返してください。

抽出項目:
- issue_date: 発行日（YYYY-MM-DD形式。年が省略されている場合は null）
- vendor_name: 店名・発行者名
- total_amount: 合計金額（整数・円単位、税込）
- registration_number: インボイス登録番号（"T"+13桁の数字。記載なしは null）
- tax_breakdown: 税率内訳の配列。各要素は {"rate_percent": 8|10, "taxable_amount": 整数 or null, "tax_amount": 整数 or null}
- raw_text: 領収書から読み取れたテキスト（参考、200字以内）
- confidence: 0.0〜1.0の自信度
- extraction_notes: 不明箇所・判読困難箇所のメモ（なければ null）

注意:
- 数値は必ず整数（カンマ・円記号は除く）
- 不明な項目は null（推測で埋めない）
- JSON以外の文字（説明文・コードブロック記号）は一切出力しない
"""


def hash_image_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()[:16]


def _load_image_as_png_bytes(path: Path) -> tuple[bytes, str]:
    """画像／PDFを読み込んでPNGバイト列に統一する。PDFは1ページ目のみ"""
    suffix = path.suffix.lower()
    if suffix == ".pdf":
        try:
            import pypdfium2 as pdfium
        except ImportError as e:
            raise RuntimeError("PDF処理には pypdfium2 が必要です") from e
        pdf = pdfium.PdfDocument(str(path))
        page = pdf[0]
        pil = page.render(scale=2).to_pil()
        buf = io.BytesIO()
        pil.save(buf, format="PNG")
        return buf.getvalue(), "image/png"
    elif suffix in (".png", ".jpg", ".jpeg", ".webp", ".gif", ".bmp"):
        with Image.open(path) as img:
            img = img.convert("RGB")
            buf = io.BytesIO()
            img.save(buf, format="PNG")
            return buf.getvalue(), "image/png"
    else:
        raise ValueError(f"未対応のファイル形式: {suffix}")


def _load_fixture(image_hash: str, source_name: str) -> Optional[Receipt]:
    fpath = FIXTURES_DIR / f"{image_hash}.json"
    if not fpath.exists():
        return None
    data = json.loads(fpath.read_text(encoding="utf-8"))
    data.setdefault("source_file", source_name)
    data.setdefault("image_hash", image_hash)
    return Receipt(**data)


def _save_cache(image_hash: str, receipt: Receipt) -> None:
    cpath = CACHE_DIR / f"{image_hash}.json"
    cpath.write_text(
        receipt.model_dump_json(indent=2, exclude={"raw_text"}),
        encoding="utf-8",
    )


def _load_cache(image_hash: str, source_name: str) -> Optional[Receipt]:
    cpath = CACHE_DIR / f"{image_hash}.json"
    if not cpath.exists():
        return None
    data = json.loads(cpath.read_text(encoding="utf-8"))
    data["source_file"] = source_name
    data["image_hash"] = image_hash
    return Receipt(**data)


def _extract_via_api(image_bytes: bytes, mime: str, settings: Settings) -> tuple[dict, dict]:
    """Claude API を呼んで JSON を取得。(parsed_json, usage_info) を返す"""
    from anthropic import Anthropic

    client = Anthropic(api_key=settings.anthropic_api_key)
    b64 = base64.standard_b64encode(image_bytes).decode("ascii")

    resp = client.messages.create(
        model=settings.anthropic_model,
        max_tokens=1024,
        messages=[{
            "role": "user",
            "content": [
                {
                    "type": "image",
                    "source": {"type": "base64", "media_type": mime, "data": b64},
                },
                {"type": "text", "text": EXTRACTION_PROMPT},
            ],
        }],
    )
    text = resp.content[0].text.strip()
    # Claudeが万一コードブロックで返した場合の救済
    if text.startswith("```"):
        text = text.strip("`")
        if text.startswith("json"):
            text = text[4:]
        text = text.strip()
    parsed = json.loads(text)
    usage = {
        "input_tokens": resp.usage.input_tokens,
        "output_tokens": resp.usage.output_tokens,
        "cached_tokens": getattr(resp.usage, "cache_read_input_tokens", 0) or 0,
    }
    return parsed, usage


def _json_to_receipt(parsed: dict, source_name: str, image_hash: str) -> Receipt:
    tb_raw = parsed.get("tax_breakdown") or []
    tb = []
    for item in tb_raw:
        try:
            tb.append(TaxRateBreakdown(**item))
        except Exception:
            continue
    issue_date = parsed.get("issue_date")
    if isinstance(issue_date, str) and issue_date:
        try:
            issue_date = datetime.strptime(issue_date, "%Y-%m-%d").date()
        except ValueError:
            issue_date = None
    else:
        issue_date = None
    return Receipt(
        source_file=source_name,
        image_hash=image_hash,
        issue_date=issue_date,
        vendor_name=parsed.get("vendor_name"),
        total_amount=parsed.get("total_amount"),
        registration_number=parsed.get("registration_number"),
        tax_breakdown=tb,
        raw_text=parsed.get("raw_text"),
        confidence=float(parsed.get("confidence") or 0.0),
        extraction_notes=parsed.get("extraction_notes"),
    )


def extract_receipt(path: str | Path, settings: Settings) -> Receipt:
    """1ファイルからReceiptを抽出する（fixture or API + キャッシュ）"""
    p = Path(path)
    image_bytes, mime = _load_image_as_png_bytes(p)
    image_hash = hash_image_bytes(image_bytes)
    source_name = p.name

    # 1) fixture モード
    if settings.extraction_mode == "fixture":
        receipt = _load_fixture(image_hash, source_name)
        if receipt is None:
            # フィクスチャ未登録の画像 → 「未登録」状態のReceiptを返す
            receipt = Receipt(
                source_file=source_name,
                image_hash=image_hash,
                confidence=0.0,
                extraction_notes="fixtureモードでは未登録の画像です。"
                                 f"`fixtures/{image_hash}.json` を作成してください。",
            )
        return receipt

    # 2) API モード：キャッシュ確認
    cached = _load_cache(image_hash, source_name)
    if cached is not None:
        # キャッシュヒット時もコスト記録（0円）
        record_cost(CostRecord(
            timestamp=datetime.now().isoformat(timespec="seconds"),
            model=settings.anthropic_model,
            cache_hit=True,
        ))
        return cached

    # 3) API 呼出
    parsed, usage = _extract_via_api(image_bytes, mime, settings)
    receipt = _json_to_receipt(parsed, source_name, image_hash)

    pricing = settings.pricing
    in_tok = usage["input_tokens"]
    out_tok = usage["output_tokens"]
    cached_tok = usage.get("cached_tokens", 0)
    cost_usd = (
        (in_tok - cached_tok) * pricing["input"] / 1_000_000
        + cached_tok * pricing["cached_input"] / 1_000_000
        + out_tok * pricing["output"] / 1_000_000
    )
    cost_jpy = cost_usd * settings.jpy_per_usd

    record_cost(CostRecord(
        timestamp=datetime.now().isoformat(timespec="seconds"),
        model=settings.anthropic_model,
        input_tokens=in_tok,
        output_tokens=out_tok,
        cached_tokens=cached_tok,
        estimated_jpy=round(cost_jpy, 4),
        image_count=1,
        cache_hit=False,
    ))

    _save_cache(image_hash, receipt)
    return receipt


def export_fixture_from_cache(image_hash: str) -> Path:
    """キャッシュ済みJSONをfixturesにコピーして、開発用テストデータに昇格させる"""
    src = CACHE_DIR / f"{image_hash}.json"
    dst = FIXTURES_DIR / f"{image_hash}.json"
    dst.write_text(src.read_text(encoding="utf-8"), encoding="utf-8")
    return dst
