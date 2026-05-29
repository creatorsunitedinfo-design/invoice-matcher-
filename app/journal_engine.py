"""仕訳生成エンジン（システムの中核）

ExtractedTransaction（証憑から抽出した取引）→ JournalEntry（複式仕訳）に変換する。

借方科目：顧問先の過去仕訳から取引先名→科目を推定（無ければ既定の仮科目）
貸方科目：証憑タイプから相手科目を決定（領収書→現金 / カード→未払金 / 銀行→普通預金 …）
税区分　：tax_classify で判定
摘要　　：取引先＋品目
要確認　：信頼度が低い／科目が推定できない場合にフラグ
"""
from __future__ import annotations
from typing import Optional

from .models import (
    ExtractedTransaction, JournalEntry, DocType, Direction, TaxCategory, ClientMaster,
)
from .tax_classify import classify_tax
from .client_master import suggest_from_counterparty, account_code


# 借方科目が推定できないときの仮科目
DEFAULT_EXPENSE_ACCOUNT = "未確定（要確認）"
DEFAULT_INCOME_ACCOUNT = "売上高"

# 証憑タイプ × 方向 → 相手科目（貸方 or 借方）の既定
#   出金取引：借方=費用、貸方=支払手段
#   入金取引：借方=入金先、貸方=売上等
COUNTER_ACCOUNT_BY_DOCTYPE = {
    DocType.RECEIPT: "現金",        # 領収書（現金払いが基本）
    DocType.CARD:    "未払金",      # カード明細（後日引落）
    DocType.BANK:    "普通預金",    # 銀行明細
    DocType.INVOICE: "未払金",      # 請求書（買掛/未払）
    DocType.UNKNOWN: "現金",
}

# 主要な相手科目の既定コード（宮川様 実データの科目体系に準拠）
DEFAULT_ACCOUNT_CODES = {
    "現金": "1111", "普通預金": "1113", "未払金": "2114",
    "事業主借": "2205", "事業主貸": "1608", "売上高": "4111", "仕入高": "5211",
}

# 税区分 → (税コード, 税率) の既定マッピング（学習データが無い場合のフォールバック）
TAX_CATEGORY_TO_CODE = {
    TaxCategory.TAXABLE_10: ("512", "10"),
    TaxCategory.TAXABLE_8:  ("512", "8*"),
    TaxCategory.SALES_10:   ("130", ""),
    TaxCategory.SALES_8:    ("130", "8*"),
    TaxCategory.NON_TAXABLE: ("810", ""),
    TaxCategory.OUT_OF_SCOPE: ("810", ""),
    TaxCategory.UNKNOWN:    (None, None),
}


def _code_for(client, name: str, suggested_code: str | None = None) -> str | None:
    if suggested_code:
        return suggested_code
    if client and name:
        c = account_code(client.client_id, name)
        if c:
            return c
    return DEFAULT_ACCOUNT_CODES.get(name)


def _counter_account(txn: ExtractedTransaction, client: Optional[ClientMaster]) -> str:
    # 相手科目（支払手段）は証憑タイプから決定。現金出納帳ベースの顧問先では現金が基本。
    # 将来的には顧問先ごとに「既定の支払手段」を設定できるようにする。
    return COUNTER_ACCOUNT_BY_DOCTYPE.get(txn.doc_type, "現金")


def generate_journal(
    txn: ExtractedTransaction,
    client: Optional[ClientMaster] = None,
) -> list[JournalEntry]:
    reasons: list[str] = []

    # --- 金額 ---
    amount = txn.amount or 0
    if not amount:
        reasons.append("金額が読み取れていません")

    # --- 税区分 ---
    tax_cat = classify_tax(txn)
    if tax_cat == TaxCategory.UNKNOWN:
        reasons.append("税区分が判定できません")

    # --- 過去仕訳からの推定 ---
    suggestion = {}
    if client and txn.counterparty:
        suggestion = suggest_from_counterparty(client.client_id, txn.counterparty)

    is_income = txn.direction == Direction.INCOME
    counter = _counter_account(txn, client)

    # 相手科目（支払手段）は証憑タイプから決定する。過去仕訳の相手科目は
    # 取引ごとに変わりうるため学習しない（科目・税コードのみ学習）。
    # 科目の決定優先度： ①過去仕訳の学習 ＞ ②AI（Gemini）の提案 ＞ ③既定の仮科目
    learned_account = suggestion.get("debit_account")
    ai_account = (txn.suggested_account or "").strip() or None
    account_source = "learned" if learned_account else ("ai" if ai_account else "default")

    if is_income:
        # 入金：借方=入金手段、貸方=売上等
        debit_account = counter
        credit_account = learned_account or ai_account or DEFAULT_INCOME_ACCOUNT
        debit_sub = None
        credit_sub = suggestion.get("debit_sub")
        if account_source == "ai":
            reasons.append("売上科目はAIの提案です（要確認）")
        elif account_source == "default":
            reasons.append("売上科目を推定できませんでした（既定: 売上高）")
    else:
        # 出金：借方=費用科目、貸方=支払手段（証憑タイプ）
        debit_account = learned_account or ai_account or DEFAULT_EXPENSE_ACCOUNT
        credit_account = counter
        debit_sub = suggestion.get("debit_sub")
        credit_sub = None
        if account_source == "ai":
            reasons.append("借方科目はAIの提案です（要確認）")
        elif account_source == "default":
            reasons.append("借方科目を推定できませんでした")

    # 過去仕訳に税区分があれば優先
    if suggestion.get("tax_category"):
        try:
            tax_cat = TaxCategory(suggestion["tax_category"])
        except ValueError:
            pass

    # --- 科目コード ---
    # 学習した科目コードは「費用/売上カテゴリ側」に、相手科目側はコード表から引く
    learned_code = suggestion.get("debit_code")
    if is_income:
        debit_code = _code_for(client, debit_account)              # 相手（入金手段）
        credit_code = _code_for(client, credit_account, learned_code)  # 売上カテゴリ
    else:
        debit_code = _code_for(client, debit_account, learned_code)   # 費用カテゴリ
        credit_code = _code_for(client, credit_account)              # 相手（支払手段）

    # --- 税コード・税率（学習優先、無ければ税区分から既定）---
    tax_code = suggestion.get("tax_code")
    tax_rate = suggestion.get("tax_rate")
    if not tax_code:
        tc, tr = TAX_CATEGORY_TO_CODE.get(tax_cat, (None, None))
        tax_code, tax_rate = tc, tr

    # --- 摘要 ---
    parts = [p for p in [txn.counterparty, txn.description] if p]
    description = " / ".join(dict.fromkeys(parts))  # 重複除去

    # --- 信頼度・要確認判定 ---
    confidence = txn.confidence
    if suggestion.get("hit_count"):
        confidence = min(1.0, confidence + 0.1)  # 過去仕訳ヒットで微増
    needs_review = bool(reasons) or txn.confidence < 0.6 or not suggestion.get("debit_account")

    def _build(amt: int, tcat: TaxCategory, tcode, trate, extra_reason: str = "") -> JournalEntry:
        rs = reasons + ([extra_reason] if extra_reason else [])
        return JournalEntry(
            txn_date=txn.txn_date,
            debit_code=debit_code, debit_account=debit_account, debit_sub=debit_sub,
            credit_code=credit_code, credit_account=credit_account, credit_sub=credit_sub,
            amount=amt, tax_code=tcode, tax_rate=trate, tax_category=tcat,
            counterparty=txn.counterparty, partner_code=suggestion.get("partner_code"),
            description=description, registration_number=txn.registration_number,
            source_ref=txn.source_file, confidence=round(confidence, 2),
            needs_review=needs_review or bool(extra_reason), review_reason="／".join(rs),
        )

    # --- 税率別の自動分割（1証憑に8%と10%が混在する場合は行を分ける）---
    splits = [tb for tb in txn.tax_breakdown
              if ((tb.taxable_amount or 0) + (tb.tax_amount or 0)) > 0]
    distinct_rates = {int(tb.rate_percent) for tb in splits}
    if len(distinct_rates) >= 2:
        entries: list[JournalEntry] = []
        for tb in splits:
            portion = (tb.taxable_amount or 0) + (tb.tax_amount or 0)
            r = int(tb.rate_percent)
            if is_income:
                tcat = TaxCategory.SALES_8 if r == 8 else TaxCategory.SALES_10
            else:
                tcat = TaxCategory.TAXABLE_8 if r == 8 else TaxCategory.TAXABLE_10
            tcode, trate = TAX_CATEGORY_TO_CODE.get(tcat, (None, None))
            entries.append(_build(portion, tcat, tcode, trate, f"税率{r}%分に自動分割（要確認）"))
        return entries

    return [_build(amount, tax_cat, tax_code, tax_rate)]


def generate_journal_single(
    txn: ExtractedTransaction,
    client: Optional[ClientMaster] = None,
) -> JournalEntry:
    """互換用：先頭の1仕訳のみ返す"""
    return generate_journal(txn, client)[0]


def generate_journals(
    txns: list[ExtractedTransaction],
    client: Optional[ClientMaster] = None,
) -> list[JournalEntry]:
    out: list[JournalEntry] = []
    for t in txns:
        out.extend(generate_journal(t, client))
    return out
