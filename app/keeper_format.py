"""Keeper財務 仕訳帳フォーマットの入出力

実データ（宮川智之様 仕訳帳2024）に準拠。
仕訳帳CSVは Shift-JIS(cp932)、和暦（R06=令和6年）、25列構成。

列構成（0始まり）:
 0:日付 1:決算 2:証憑
 3:借方コード 4:借方科目 5:借方補助コード 6:借方補助名 7:部門コード 8:部門名 9:税コード 10:税率
 11:貸方コード 12:貸方科目 13:貸方補助コード 14:貸方補助名 15:部門コード 16:部門名 17:税コード 18:税率
 19:金額 20:消費税 21:摘要 22:取引先 23:メモ 24:事務所メモ
"""
from __future__ import annotations
import csv
from datetime import date
from pathlib import Path
from typing import Optional

from .models import JournalEntry, TaxCategory
from .client_master import insert_journal_records, upsert_accounts


KEEPER_HEADER = [
    "日付", "決算", "証憑",
    "コード", "科目名", "コード", "補助名", "コード", "部門名", "税コード", "税率",
    "コード", "科目名", "コード", "補助名", "コード", "部門名", "税コード", "税率",
    "金額", "消費税", "摘要", "取引先", "メモ", "事務所メモ",
]

# 元号→西暦オフセット
_ERA = {"R": 2018, "H": 1988, "S": 1925}  # 令和/平成/昭和


def wareki_to_date(s: str) -> Optional[date]:
    """'R06/01/01' → date(2024,1,1)"""
    s = (s or "").strip()
    if not s:
        return None
    try:
        if s[0] in _ERA:
            era = s[0]
            y, m, d = s[1:].split("/")
            year = _ERA[era] + int(y)
            return date(year, int(m), int(d))
        # 西暦表記も許容
        for sep in ("/", "-", "."):
            if sep in s:
                y, m, d = s.split(sep)
                return date(int(y), int(m), int(d))
    except (ValueError, IndexError):
        return None
    return None


def date_to_wareki(d: Optional[date]) -> str:
    """date(2024,1,1) → 'R06/01/01'（令和のみ対応）"""
    if d is None:
        return ""
    if d.year >= 2019:
        return f"R{d.year - 2018:02d}/{d.month:02d}/{d.day:02d}"
    return d.isoformat()


def _i(v: str) -> Optional[int]:
    v = (v or "").strip().replace(",", "")
    if not v:
        return None
    try:
        return int(float(v))
    except ValueError:
        return None


def import_keeper_journal(client_id: str, csv_path: str | Path) -> int:
    """Keeper仕訳帳CSVを学習データとして取り込む。取り込み件数を返す。"""
    p = Path(csv_path)
    rows = None
    for enc in ("cp932", "utf-8-sig", "utf-8"):
        try:
            with open(p, encoding=enc, errors="strict", newline="") as f:
                rows = list(csv.reader(f))
            break
        except (UnicodeDecodeError, UnicodeError):
            continue
    if rows is None:
        with open(p, encoding="cp932", errors="replace", newline="") as f:
            rows = list(csv.reader(f))

    # ヘッダ行（"日付" で始まる行）を探す
    header_idx = None
    for i, r in enumerate(rows[:10]):
        if r and r[0].strip() == "日付":
            header_idx = i
            break
    if header_idx is None:
        raise ValueError("仕訳帳のヘッダ行（日付…）が見つかりません")

    data = rows[header_idx + 1:]
    records = []
    account_pairs = []
    for r in data:
        if len(r) < 23:
            continue
        if not r[0].strip() or r[0].strip() in ("合計", "総合計"):
            continue
        debit_code, debit_acc, debit_sub = r[3].strip(), r[4].strip(), r[6].strip()
        credit_code, credit_acc, credit_sub = r[11].strip(), r[12].strip(), r[14].strip()
        tax_code, tax_rate = r[9].strip(), r[10].strip()
        amount = _i(r[19])
        counterparty = r[22].strip()
        if not debit_acc or not counterparty:
            continue
        d = wareki_to_date(r[0])
        records.append({
            "txn_date": d.isoformat() if d else r[0].strip(),
            "counterparty": counterparty,
            "amount": amount,
            "debit_code": debit_code or None,
            "debit_account": debit_acc,
            "debit_sub": debit_sub or None,
            "credit_code": credit_code or None,
            "credit_account": credit_acc or None,
            "credit_sub": credit_sub or None,
            "tax_code": tax_code or None,
            "tax_rate": tax_rate or None,
            "tax_category": None,
            "partner_code": None,
        })
        if debit_code and debit_acc:
            account_pairs.append((debit_code, debit_acc))
        if credit_code and credit_acc:
            account_pairs.append((credit_code, credit_acc))

    upsert_accounts(client_id, account_pairs)
    return insert_journal_records(client_id, records)


def write_keeper_journal(entries: list[JournalEntry], out_path: str | Path) -> Path:
    """生成した仕訳をKeeper仕訳帳フォーマット（cp932・和暦・25列）で出力"""
    p = Path(out_path)
    p.parent.mkdir(parents=True, exist_ok=True)
    with open(p, "w", encoding="cp932", errors="replace", newline="") as f:
        w = csv.writer(f)
        w.writerow(KEEPER_HEADER)
        for e in entries:
            w.writerow([
                date_to_wareki(e.txn_date), "", "",
                e.debit_code or "", e.debit_account, "", e.debit_sub or "", "", "",
                e.tax_code or "", e.tax_rate or "",
                e.credit_code or "", e.credit_account, "", e.credit_sub or "", "", "",
                "810", "",
                e.amount, e.consumption_tax if e.consumption_tax is not None else "",
                e.description, e.counterparty or "",
                ("要確認: " + e.review_reason) if e.needs_review else "", e.note,
            ])
    return p
