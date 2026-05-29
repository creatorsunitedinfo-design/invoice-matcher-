"""動作確認用のサンプルデータ一式を生成する（仕訳生成システム版）

- data/samples/receipts/*.png        : 領収書画像（PIL描画）
- fixtures/<hash>.json               : 対応するExtractedTransaction形式fixture
- data/samples/card_statement.csv    : カード明細
- data/samples/bank_statement.csv    : 銀行明細（出金/入金列あり）
- data/samples/journal_past.csv      : 過去仕訳（学習用）
"""
from __future__ import annotations
import csv
import io
import json
import sys
from pathlib import Path

from PIL import Image, ImageDraw, ImageFont

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from app.config import FIXTURES_DIR, DATA_DIR
from app.ingest import hash_bytes

SAMPLES_DIR = DATA_DIR / "samples"
RECEIPTS_DIR = SAMPLES_DIR / "receipts"
SAMPLES_DIR.mkdir(parents=True, exist_ok=True)
RECEIPTS_DIR.mkdir(parents=True, exist_ok=True)


RECEIPTS = [
    {"filename": "receipt_001_familymart.png", "vendor": "ファミリーマート　渋谷宮益坂上店",
     "date": "2026-05-05", "total": 1180, "reg": "T1234567890123",
     "rates": [{"rate_percent": 10, "taxable_amount": 800, "tax_amount": 80},
               {"rate_percent": 8, "taxable_amount": 300, "tax_amount": 24}],
     "desc": "事務用品・飲料", "conf": 0.95},
    {"filename": "receipt_002_starbucks.png", "vendor": "スターバックスコーヒー　新宿三丁目店",
     "date": "2026-05-08", "total": 580, "reg": "T9876543210987",
     "rates": [{"rate_percent": 10, "taxable_amount": 528, "tax_amount": 52}],
     "desc": "打合せ用コーヒー", "conf": 0.92},
    {"filename": "receipt_003_taxi.png", "vendor": "日本交通株式会社　タクシー",
     "date": "2026-05-12", "total": 2430, "reg": "T5555555555555",
     "rates": [{"rate_percent": 10, "taxable_amount": 2209, "tax_amount": 221}],
     "desc": "移動交通費", "conf": 0.88},
    {"filename": "receipt_004_book.png", "vendor": "丸善ジュンク堂書店",
     "date": "2026-05-15", "total": 3300, "reg": "T1111222233334",
     "rates": [{"rate_percent": 10, "taxable_amount": 3000, "tax_amount": 300}],
     "desc": "専門書籍", "conf": 0.93},
    {"filename": "receipt_005_lunch_no_invoice.png", "vendor": "町中華 龍王軒",
     "date": "2026-05-18", "total": 1200, "reg": None, "rates": [],
     "desc": "昼食", "conf": 0.75},
    {"filename": "receipt_006_cafe.png", "vendor": "ドトールコーヒー新橋店",
     "date": "2026-05-22", "total": 420, "reg": "T2222333344445",
     "rates": [{"rate_percent": 10, "taxable_amount": 382, "tax_amount": 38}],
     "desc": "打合せ用コーヒー", "conf": 0.90},
]


def jp_font(size: int = 18):
    for c in [r"C:\Windows\Fonts\YuGothM.ttc", r"C:\Windows\Fonts\YuGothR.ttc",
              r"C:\Windows\Fonts\meiryo.ttc", r"C:\Windows\Fonts\msgothic.ttc"]:
        if Path(c).exists():
            try:
                return ImageFont.truetype(c, size)
            except OSError:
                continue
    return ImageFont.load_default()


def draw_receipt(spec, path) -> bytes:
    W, H = 500, 700
    img = Image.new("RGB", (W, H), "white")
    d = ImageDraw.Draw(img)
    tf, bf, sf = jp_font(20), jp_font(16), jp_font(13)
    y = 30
    d.text((20, y), spec["vendor"], font=tf, fill="black"); y += 35
    d.text((20, y), f"発行日: {spec['date']}", font=bf, fill="black"); y += 28
    d.line([(20, y), (W - 20, y)], fill="black"); y += 15
    d.text((20, y), "領　収　書", font=tf, fill="black"); y += 35
    d.text((20, y), f"合計  ¥{spec['total']:,}", font=tf, fill="black"); y += 35
    for r in spec["rates"]:
        d.text((30, y), f"{r['rate_percent']}%対象 ¥{r['taxable_amount']:,} (税 ¥{r['tax_amount']:,})",
               font=bf, fill="black"); y += 26
    y += 10; d.line([(20, y), (W - 20, y)], fill="black"); y += 15
    if spec["reg"]:
        d.text((20, y), f"登録番号: {spec['reg']}", font=bf, fill="black"); y += 28
    else:
        d.text((20, y), "（登録番号の記載なし）", font=bf, fill="gray"); y += 28
    d.text((20, y), f"品目: {spec['desc']}", font=sf, fill="black")
    buf = io.BytesIO(); img.save(buf, format="PNG")
    data = buf.getvalue(); path.write_bytes(data)
    return data


# AIが提案しそうな借方科目（fixtureモードでもAI提案を再現するため）
SUGGESTED_ACCOUNT = {
    "receipt_001_familymart.png": "消耗品費",
    "receipt_002_starbucks.png": "会議費",
    "receipt_003_taxi.png": "旅費交通費",
    "receipt_004_book.png": "新聞図書費",
    "receipt_005_lunch_no_invoice.png": "接待交際費",
    "receipt_006_cafe.png": "会議費",
}


def gen_fixtures():
    index = []
    # 既存の旧形式fixtureを掃除
    for old in FIXTURES_DIR.glob("*.json"):
        old.unlink()
    for spec in RECEIPTS:
        img_path = RECEIPTS_DIR / spec["filename"]
        png = draw_receipt(spec, img_path)
        h = hash_bytes(png)
        fixture = {
            "source_file": spec["filename"], "source_hash": h,
            "doc_type": "領収書", "direction": "出金",
            "txn_date": spec["date"], "counterparty": spec["vendor"],
            "amount": spec["total"], "registration_number": spec["reg"],
            "tax_breakdown": spec["rates"], "description": spec["desc"],
            "suggested_account": SUGGESTED_ACCOUNT.get(spec["filename"]),
            "confidence": spec["conf"], "notes": None,
        }
        (FIXTURES_DIR / f"{h}.json").write_text(
            json.dumps(fixture, ensure_ascii=False, indent=2), encoding="utf-8")
        index.append({"file": spec["filename"], "hash": h, "vendor": spec["vendor"]})
        print(f"  fixture: {spec['filename']:40s} hash={h}")
    (FIXTURES_DIR / "_index.json").write_text(
        json.dumps(index, ensure_ascii=False, indent=2), encoding="utf-8")


def gen_card_csv():
    path = SAMPLES_DIR / "card_statement.csv"
    rows = [
        ["ご利用日", "ご利用店名", "ご利用金額", "支払方法"],
        ["2026/05/05", "ファミリーマート　渋谷宮益坂上店", "1180", "1回払い"],
        ["2026/05/08", "スターバックスコーヒー", "580", "1回払い"],
        ["2026/05/10", "Amazon.co.jp", "4980", "1回払い"],
        ["2026/05/12", "日本交通　タクシー", "2430", "1回払い"],
        ["2026/05/20", "ETC利用料金", "1850", "1回払い"],
    ]
    with open(path, "w", encoding="cp932", newline="", errors="replace") as f:
        csv.writer(f).writerows(rows)
    print(f"  card csv : {path.name}（{len(rows)-1}行）")


def gen_bank_csv():
    path = SAMPLES_DIR / "bank_statement.csv"
    rows = [
        ["お取引日", "お取引内容", "お支払金額", "お預り金額", "残高"],
        ["2026/05/06", "デンキダイ トウキョウデンリョク", "8500", "", "1250000"],
        ["2026/05/10", "フリコミ カ）ヤマガショウジ", "", "330000", "1580000"],
        ["2026/05/15", "ヤチン オフィス", "120000", "", "1460000"],
        ["2026/05/25", "キユウヨ", "280000", "", "1180000"],
    ]
    with open(path, "w", encoding="cp932", newline="", errors="replace") as f:
        csv.writer(f).writerows(rows)
    print(f"  bank csv : {path.name}（{len(rows)-1}行）")


def gen_past_journal_csv():
    path = SAMPLES_DIR / "journal_past.csv"
    rows = [
        ["日付", "取引先", "金額", "借方科目", "借方補助", "貸方科目", "税区分", "取引先コード"],
        ["2026/04/05", "ファミリーマート", "1000", "消耗品費", "事務用品", "未払金", "課税仕入10%", "V001"],
        ["2026/04/08", "スターバックス", "500", "会議費", "", "未払金", "課税仕入10%", "V002"],
        ["2026/04/12", "日本交通", "2000", "旅費交通費", "タクシー", "未払金", "課税仕入10%", "V003"],
        ["2026/04/15", "丸善ジュンク堂", "2500", "新聞図書費", "", "未払金", "課税仕入10%", "V004"],
        ["2026/04/06", "東京電力", "8000", "水道光熱費", "電気", "普通預金", "課税仕入10%", "V010"],
        ["2026/04/15", "オフィス賃料", "120000", "地代家賃", "", "普通預金", "課税仕入10%", "V011"],
        ["2026/04/10", "山賀商事", "300000", "普通預金", "", "売上高", "課税売上10%", "C001"],
    ]
    with open(path, "w", encoding="utf-8", newline="") as f:
        csv.writer(f).writerows(rows)
    print(f"  journal  : {path.name}（{len(rows)-1}行）")


if __name__ == "__main__":
    sys.stdout.reconfigure(encoding="utf-8")
    print("=== サンプル領収書 + fixture ===")
    gen_fixtures()
    print("\n=== サンプルCSV ===")
    gen_card_csv()
    gen_bank_csv()
    gen_past_journal_csv()
    print("\n[OK] 完了")
