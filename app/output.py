"""仕訳のCSV出力

汎用の仕訳形式で出力する。Keeper財務インポート形式は仕様書受領後に
`write_keeper_csv()` を追加して対応する。
"""
from __future__ import annotations
import csv
from pathlib import Path

from .models import JournalEntry


JOURNAL_HEADER = [
    "計上日", "借方科目", "借方補助", "貸方科目", "貸方補助",
    "金額", "税区分", "取引先", "取引先コード", "摘要",
    "登録番号", "要確認", "確認理由", "元証憑", "メモ",
]


def write_journal_csv(entries: list[JournalEntry], out_path: str | Path) -> Path:
    p = Path(out_path)
    p.parent.mkdir(parents=True, exist_ok=True)
    with open(p, "w", encoding="utf-8-sig", newline="") as f:
        w = csv.writer(f)
        w.writerow(JOURNAL_HEADER)
        for e in entries:
            w.writerow([
                e.txn_date.isoformat() if e.txn_date else "",
                e.debit_account,
                e.debit_sub or "",
                e.credit_account,
                e.credit_sub or "",
                e.amount,
                e.tax_category.value,
                e.counterparty or "",
                e.partner_code or "",
                e.description,
                e.registration_number or "",
                "要確認" if e.needs_review else "",
                e.review_reason,
                e.source_ref,
                e.note,
            ])
    return p


# === Keeper財務インポート形式（仕様書受領後に実装）===
def write_keeper_csv(entries: list[JournalEntry], out_path: str | Path) -> Path:
    """Keeper財務のCSVインポート仕様に合わせて出力する。
    現状は仕様書未受領のため汎用形式と同一。仕様確定後にカラムマッピングを差し替える。
    """
    return write_journal_csv(entries, out_path)
