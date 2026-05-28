"""顧問先マスター管理（SQLite）

- 顧問先の登録／更新
- 過去仕訳の取り込み（汎用CSV / Keeper仕訳帳）
- 取引先（店名）→ 借方科目・コード・補助・取引先コード・税コード・税率 を学習し推定
- 科目マスタ（科目コード↔科目名）の蓄積
"""
from __future__ import annotations
import re
import sqlite3
from collections import Counter
from pathlib import Path
from typing import Optional

import pandas as pd

from .config import DB_PATH
from .models import ClientMaster


SCHEMA = """
CREATE TABLE IF NOT EXISTS clients (
    client_id TEXT PRIMARY KEY,
    name TEXT NOT NULL,
    entity_type TEXT DEFAULT '法人',
    note TEXT
);
CREATE TABLE IF NOT EXISTS journals (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    client_id TEXT NOT NULL,
    txn_date TEXT,
    counterparty TEXT NOT NULL,
    amount INTEGER,
    debit_code TEXT,
    debit_account TEXT NOT NULL,
    debit_sub TEXT,
    credit_code TEXT,
    credit_account TEXT,
    credit_sub TEXT,
    tax_code TEXT,
    tax_rate TEXT,
    tax_category TEXT,
    partner_code TEXT,
    FOREIGN KEY (client_id) REFERENCES clients(client_id) ON DELETE CASCADE
);
CREATE INDEX IF NOT EXISTS idx_journals_client_cp ON journals (client_id, counterparty);
CREATE TABLE IF NOT EXISTS accounts (
    client_id TEXT NOT NULL,
    code TEXT NOT NULL,
    name TEXT NOT NULL,
    PRIMARY KEY (client_id, code)
);
"""

_REQUIRED_JOURNAL_COLS = {
    "counterparty", "debit_code", "debit_account", "credit_code",
    "credit_account", "tax_code", "tax_rate",
}


def _init_db() -> None:
    conn = sqlite3.connect(DB_PATH)
    conn.row_factory = sqlite3.Row
    try:
        existing = {r[0] for r in conn.execute(
            "SELECT name FROM sqlite_master WHERE type='table'").fetchall()}
        # journals: 旧スキーマなら作り直す
        if "journals" in existing:
            cols = {r["name"] for r in conn.execute("PRAGMA table_info(journals)").fetchall()}
            if not _REQUIRED_JOURNAL_COLS.issubset(cols):
                conn.execute("DROP TABLE journals")
        if "clients" in existing:
            ccols = {r["name"] for r in conn.execute("PRAGMA table_info(clients)").fetchall()}
            if "entity_type" not in ccols:
                conn.execute("ALTER TABLE clients ADD COLUMN entity_type TEXT DEFAULT '法人'")
        conn.executescript(SCHEMA)
        conn.commit()
    finally:
        conn.close()


def _connect() -> sqlite3.Connection:
    conn = sqlite3.connect(DB_PATH)
    conn.row_factory = sqlite3.Row
    return conn


_init_db()


# ---------------- 顧問先 ----------------
def list_clients() -> list[ClientMaster]:
    with _connect() as c:
        rows = c.execute("SELECT * FROM clients ORDER BY client_id").fetchall()
    return [ClientMaster(client_id=r["client_id"], name=r["name"],
                         entity_type=r["entity_type"] or "法人", note=r["note"]) for r in rows]


def upsert_client(client: ClientMaster) -> None:
    with _connect() as c:
        c.execute(
            "INSERT INTO clients(client_id, name, entity_type, note) VALUES(?,?,?,?) "
            "ON CONFLICT(client_id) DO UPDATE SET name=excluded.name, "
            "entity_type=excluded.entity_type, note=excluded.note",
            (client.client_id, client.name, client.entity_type, client.note),
        )


def delete_client(client_id: str) -> None:
    with _connect() as c:
        c.execute("DELETE FROM clients WHERE client_id=?", (client_id,))
        c.execute("DELETE FROM journals WHERE client_id=?", (client_id,))
        c.execute("DELETE FROM accounts WHERE client_id=?", (client_id,))


def count_journals(client_id: str) -> int:
    with _connect() as c:
        r = c.execute("SELECT COUNT(*) AS n FROM journals WHERE client_id=?", (client_id,)).fetchone()
    return r["n"]


# ---------------- 仕訳レコードの登録（Keeperインポータ等から使用）----------------
def insert_journal_records(client_id: str, records: list[dict]) -> int:
    """records: dictのリスト。キーは journals 列に準拠"""
    n = 0
    with _connect() as c:
        for r in records:
            cp = (r.get("counterparty") or "").strip()
            debit = (r.get("debit_account") or "").strip()
            if not cp or not debit:
                continue
            c.execute(
                "INSERT INTO journals(client_id, txn_date, counterparty, amount, debit_code, "
                "debit_account, debit_sub, credit_code, credit_account, credit_sub, "
                "tax_code, tax_rate, tax_category, partner_code) "
                "VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                (client_id, r.get("txn_date"), cp, r.get("amount"),
                 r.get("debit_code"), debit, r.get("debit_sub"),
                 r.get("credit_code"), r.get("credit_account"), r.get("credit_sub"),
                 r.get("tax_code"), r.get("tax_rate"), r.get("tax_category"),
                 r.get("partner_code")),
            )
            n += 1
        c.commit()
    return n


def upsert_accounts(client_id: str, code_name_pairs: list[tuple[str, str]]) -> None:
    with _connect() as c:
        for code, name in code_name_pairs:
            if not code or not name:
                continue
            c.execute(
                "INSERT INTO accounts(client_id, code, name) VALUES(?,?,?) "
                "ON CONFLICT(client_id, code) DO UPDATE SET name=excluded.name",
                (client_id, code, name),
            )
        c.commit()


def account_code(client_id: str, name: str) -> Optional[str]:
    """科目名→科目コードを引く（学習済みマスタから）"""
    if not name:
        return None
    with _connect() as c:
        r = c.execute("SELECT code FROM accounts WHERE client_id=? AND name=?",
                      (client_id, name)).fetchone()
    return r["code"] if r else None


# ---------------- 汎用CSVの取り込み ----------------
_KEY_MAP = {
    "txn_date":       ["日付", "計上日", "取引日", "date"],
    "counterparty":   ["相手先", "取引先", "取引先名", "摘要", "店名", "vendor", "partner"],
    "amount":         ["金額", "借方金額", "貸方金額", "amount"],
    "debit_account":  ["借方科目", "勘定科目", "借方勘定科目", "debit"],
    "debit_sub":      ["借方補助", "補助科目", "借方補助科目"],
    "credit_account": ["貸方科目", "貸方勘定科目", "credit"],
    "credit_sub":     ["貸方補助", "貸方補助科目"],
    "tax_category":   ["税区分", "消費税区分", "tax"],
    "partner_code":   ["取引先コード", "得意先コード", "partner_code"],
}


def _detect(df: pd.DataFrame, keys: list[str]) -> Optional[str]:
    norm = {str(c).strip().lower().replace(" ", "").replace("　", ""): c for c in df.columns}
    for k in keys:
        kn = k.strip().lower().replace(" ", "").replace("　", "")
        if kn in norm:
            return norm[kn]
    for cn, co in norm.items():
        for k in keys:
            kn = k.strip().lower().replace(" ", "").replace("　", "")
            if kn and kn in cn:
                return co
    return None


def import_journals_csv(client_id: str, csv_path: str | Path) -> int:
    p = Path(csv_path)
    for enc in ("utf-8-sig", "utf-8", "cp932"):
        try:
            df = pd.read_csv(p, encoding=enc, dtype=str, keep_default_na=False)
            break
        except UnicodeDecodeError:
            continue
    else:
        raise ValueError(f"CSVの文字コードを判定できませんでした: {p.name}")

    df.columns = [str(c).strip() for c in df.columns]
    cols = {key: _detect(df, cands) for key, cands in _KEY_MAP.items()}
    if not cols["counterparty"] or not cols["debit_account"]:
        raise ValueError(f"必須カラムが見つかりません（取引先 / 借方科目）: ヘッダ={list(df.columns)}")

    def cell(row, key):
        col = cols.get(key)
        if not col:
            return None
        v = str(row[col]).strip()
        return v or None

    records = []
    for _, row in df.iterrows():
        amt = None
        amt_raw = cell(row, "amount")
        if amt_raw:
            amt_raw = re.sub(r"[¥,円\s]", "", amt_raw)
            try:
                amt = int(float(amt_raw))
            except ValueError:
                amt = None
        records.append({
            "txn_date": cell(row, "txn_date"),
            "counterparty": cell(row, "counterparty"),
            "amount": amt,
            "debit_account": cell(row, "debit_account"),
            "debit_sub": cell(row, "debit_sub"),
            "credit_account": cell(row, "credit_account"),
            "credit_sub": cell(row, "credit_sub"),
            "tax_category": cell(row, "tax_category"),
            "partner_code": cell(row, "partner_code"),
        })
    return insert_journal_records(client_id, records)


# ---------------- 学習・推定 ----------------
def _most_common(rows, field) -> Optional[str]:
    c = Counter(r[field] for r in rows if r[field])
    top = c.most_common(1)
    return top[0][0] if top else None


def suggest_from_counterparty(client_id: str, counterparty: str) -> dict:
    """取引先名から借方科目・コード・補助・取引先コード・税コード・税率を推定"""
    if not counterparty:
        return {}
    key = counterparty.strip()
    with _connect() as c:
        rows = c.execute("SELECT * FROM journals WHERE client_id=? AND counterparty=?",
                         (client_id, key)).fetchall()
        if not rows:
            prefix = key[:4]
            rows = c.execute("SELECT * FROM journals WHERE client_id=? AND counterparty LIKE ?",
                             (client_id, f"%{prefix}%")).fetchall()
    if not rows:
        return {}
    # まず最頻の借方科目を確定し、その科目に紐づく行だけで補助・コード・税を集計する
    # （同じ取引先が複数科目で登場する場合の取り違えを防ぐ）
    top_account = _most_common(rows, "debit_account")
    acc_rows = [r for r in rows if r["debit_account"] == top_account] or rows
    return {
        "debit_account": top_account,
        "debit_code": _most_common(acc_rows, "debit_code"),
        "debit_sub": _most_common(acc_rows, "debit_sub"),
        "credit_account": _most_common(acc_rows, "credit_account"),
        "credit_code": _most_common(acc_rows, "credit_code"),
        "tax_code": _most_common(acc_rows, "tax_code"),
        "tax_rate": _most_common(acc_rows, "tax_rate"),
        "tax_category": _most_common(acc_rows, "tax_category"),
        "partner_code": _most_common(acc_rows, "partner_code"),
        "hit_count": len(acc_rows),
        "total_seen": len(rows),
    }
