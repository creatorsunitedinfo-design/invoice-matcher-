"""クレジットカード明細パーサー

カード会社ごとにCSVフォーマットが異なるため、汎用的にヘッダ名から
日付・店名・金額カラムを推定する方式を採る。
"""
from __future__ import annotations
import re
from datetime import datetime, date
from pathlib import Path
import chardet
import pandas as pd

from .models import StatementLine


DATE_KEYS = ["利用日", "ご利用日", "ご利用年月日", "取引日", "日付", "決済日", "売上日", "date", "use_date"]
VENDOR_KEYS = ["利用店名", "ご利用店名", "ご利用先", "利用先", "店名", "加盟店名", "摘要", "description", "vendor"]
AMOUNT_KEYS = ["利用金額", "ご利用金額", "金額", "請求額", "支払金額", "amount", "price"]


def _detect_encoding(path: Path) -> str:
    raw = path.read_bytes()
    sample = raw[:65536]
    det = chardet.detect(sample)
    enc = det.get("encoding") or "utf-8"
    # 日本のカード明細は cp932 / shift_jis が多い
    if enc.lower() in ("ascii", "windows-1252"):
        try:
            sample.decode("cp932")
            enc = "cp932"
        except UnicodeDecodeError:
            pass
    return enc


def _find_column(df: pd.DataFrame, candidates: list[str]) -> str | None:
    norm = {c.strip().lower().replace(" ", "").replace("　", ""): c for c in df.columns}
    for key in candidates:
        k = key.strip().lower().replace(" ", "").replace("　", "")
        if k in norm:
            return norm[k]
    # 部分一致フォールバック
    for col_norm, col_orig in norm.items():
        for key in candidates:
            k = key.strip().lower().replace(" ", "").replace("　", "")
            if k in col_norm:
                return col_orig
    return None


def _parse_date(value) -> date | None:
    if pd.isna(value):
        return None
    s = str(value).strip()
    if not s:
        return None
    # 和暦混在は今回はサポート外。よくあるパターンを順に試す
    patterns = ["%Y/%m/%d", "%Y-%m-%d", "%Y.%m.%d", "%Y%m%d", "%y/%m/%d", "%m/%d/%Y"]
    for p in patterns:
        try:
            return datetime.strptime(s, p).date()
        except ValueError:
            continue
    # 8桁数字
    m = re.fullmatch(r"(\d{4})(\d{2})(\d{2})", s)
    if m:
        try:
            return date(int(m[1]), int(m[2]), int(m[3]))
        except ValueError:
            return None
    return None


def _parse_amount(value) -> int | None:
    if pd.isna(value):
        return None
    s = str(value).strip().replace(",", "").replace("¥", "").replace("円", "")
    s = s.replace("　", "").replace(" ", "")
    if not s:
        return None
    # マイナス（返金）も整数として扱う
    try:
        return int(float(s))
    except ValueError:
        return None


def parse_statement_csv(path: str | Path) -> list[StatementLine]:
    """カード明細CSVを読み込み、StatementLineのリストを返す"""
    p = Path(path)
    enc = _detect_encoding(p)

    # ヘッダ行の位置を自動検出（先頭にカード会社の説明行が入る場合あり）
    raw_lines = p.read_text(encoding=enc, errors="replace").splitlines()
    header_idx = 0
    for i, line in enumerate(raw_lines[:20]):
        if any(k in line for k in DATE_KEYS) and any(k in line for k in AMOUNT_KEYS):
            header_idx = i
            break

    df = pd.read_csv(p, encoding=enc, skiprows=header_idx, dtype=str, keep_default_na=False)
    df.columns = [str(c).strip() for c in df.columns]

    col_date = _find_column(df, DATE_KEYS)
    col_vendor = _find_column(df, VENDOR_KEYS)
    col_amount = _find_column(df, AMOUNT_KEYS)
    if not col_date or not col_vendor or not col_amount:
        raise ValueError(
            f"明細カラムを特定できませんでした。検出: 日付={col_date}, 店名={col_vendor}, 金額={col_amount} / "
            f"ヘッダ: {list(df.columns)}"
        )

    lines: list[StatementLine] = []
    line_no = 0
    for _, row in df.iterrows():
        d = _parse_date(row[col_date])
        a = _parse_amount(row[col_amount])
        v = str(row[col_vendor]).strip()
        if d is None or a is None or not v:
            continue
        if a == 0:
            continue
        line_no += 1
        lines.append(StatementLine(
            line_no=line_no,
            use_date=d,
            vendor_name=v,
            amount=a,
            raw={k: str(row[k]) for k in df.columns},
        ))
    return lines
