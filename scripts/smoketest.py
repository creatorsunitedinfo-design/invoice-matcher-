"""E2E動作確認（fixtureモード・API課金なし）：証憑 → 仕訳生成 → CSV出力"""
from __future__ import annotations
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
sys.stdout.reconfigure(encoding="utf-8")

from app.config import Settings, OUTPUT_DIR
from app.ingest import ingest_file
from app.journal_engine import generate_journals
from app.client_master import upsert_client, import_journals_csv, list_clients, delete_client
from app.models import ClientMaster
from app.output import write_journal_csv


def main():
    s = Settings.load()
    s.extraction_mode = "fixture"
    print(f"[mode] {s.extraction_mode}")

    # 顧問先登録 + 過去仕訳取り込み
    delete_client("A-001")
    upsert_client(ClientMaster(client_id="A-001", name="サンプル顧問先", entity_type="法人"))
    n = import_journals_csv("A-001", ROOT / "data" / "samples" / "journal_past.csv")
    print(f"[clients] {[c.client_id for c in list_clients()]} / 過去仕訳 {n}件")
    client = next(c for c in list_clients() if c.client_id == "A-001")

    # 全証憑を取り込み
    txns = []
    # 領収書画像
    for img in sorted((ROOT / "data" / "samples" / "receipts").glob("*.png")):
        txns.extend(ingest_file(img, s))
    # カード明細・銀行明細
    for csv_name in ["card_statement.csv", "bank_statement.csv"]:
        txns.extend(ingest_file(ROOT / "data" / "samples" / csv_name, s))

    print(f"\n[抽出取引] {len(txns)}件")
    for t in txns:
        print(f"  - [{t.doc_type.value}/{t.direction.value}] {t.txn_date} "
              f"{(t.counterparty or '')[:22]:22s} ¥{t.amount}")

    # 仕訳生成
    journals = generate_journals(txns, client)
    print(f"\n[仕訳生成] {len(journals)}件")
    for j in journals:
        flag = "⚠要確認" if j.needs_review else "  OK  "
        print(f"  {flag} {j.txn_date} 借:{j.debit_account:12s} 貸:{j.credit_account:8s} "
              f"¥{j.amount:>8,} [{j.tax_category.value}] {j.description[:20]}")

    review = sum(1 for j in journals if j.needs_review)
    print(f"\n  要確認 {review}/{len(journals)}件")

    out = OUTPUT_DIR / "smoketest_journal.csv"
    write_journal_csv(journals, out)
    print(f"\n[output] {out}")
    print("DONE")


if __name__ == "__main__":
    main()
