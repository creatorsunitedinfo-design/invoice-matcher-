"""税区分判定

証憑の税率内訳・登録番号・取引方向から税区分を決める。
インボイス3要件チェック（旧 invoice_check）もここで一括して扱う。
"""
from __future__ import annotations
import re

from .models import (
    ExtractedTransaction, Direction, TaxCategory,
    Receipt, InvoiceCheck, InvoiceJudgment, TernaryFlag,
)

REGISTRATION_NUMBER_RE = re.compile(r"T\d{13}")


def detect_rates(txn: ExtractedTransaction) -> list[int]:
    rates: set[int] = set()
    for tb in txn.tax_breakdown:
        rates.add(int(tb.rate_percent))
    if not rates and txn.raw_text:
        if re.search(r"10\s*[%％]", txn.raw_text):
            rates.add(10)
        if re.search(r"8\s*[%％]", txn.raw_text):
            rates.add(8)
    return sorted(rates)


def classify_tax(txn: ExtractedTransaction) -> TaxCategory:
    """取引から税区分を決定する"""
    rates = detect_rates(txn)
    is_income = txn.direction == Direction.INCOME

    if 8 in rates:
        return TaxCategory.SALES_8 if is_income else TaxCategory.TAXABLE_8
    if 10 in rates:
        return TaxCategory.SALES_10 if is_income else TaxCategory.TAXABLE_10

    # 税率不明：信頼度が低ければ「区分不明」
    if txn.confidence < 0.4:
        return TaxCategory.UNKNOWN
    # 税率の記載が無いが金額がある → デフォルトは標準税率（要確認）
    if txn.amount:
        return TaxCategory.SALES_10 if is_income else TaxCategory.TAXABLE_10
    return TaxCategory.UNKNOWN


def has_registration_number(txn: ExtractedTransaction) -> bool:
    if txn.registration_number and REGISTRATION_NUMBER_RE.fullmatch(txn.registration_number.strip()):
        return True
    if txn.raw_text and REGISTRATION_NUMBER_RE.search(txn.raw_text):
        return True
    return False


# ---------------------------------------------------------
#  （補助機能）インボイス3要件チェック  ※突合機能用に残置
# ---------------------------------------------------------
def evaluate_invoice(receipt: Receipt) -> InvoiceCheck:
    def _reg() -> TernaryFlag:
        if receipt.registration_number and REGISTRATION_NUMBER_RE.fullmatch(receipt.registration_number.strip()):
            return TernaryFlag.YES
        if receipt.raw_text and REGISTRATION_NUMBER_RE.search(receipt.raw_text):
            return TernaryFlag.YES
        return TernaryFlag.UNKNOWN if receipt.confidence < 0.3 else TernaryFlag.NO

    rates: set[int] = {int(tb.rate_percent) for tb in receipt.tax_breakdown}
    if not rates and receipt.raw_text:
        if re.search(r"10\s*[%％]", receipt.raw_text):
            rates.add(10)
        if re.search(r"8\s*[%％]", receipt.raw_text):
            rates.add(8)
    if rates:
        rate_flag = TernaryFlag.YES
    elif receipt.confidence < 0.3:
        rate_flag = TernaryFlag.UNKNOWN
    else:
        rate_flag = TernaryFlag.NO

    if receipt.tax_breakdown and any(tb.tax_amount is not None for tb in receipt.tax_breakdown):
        tax_flag = TernaryFlag.YES
    elif receipt.confidence < 0.3:
        tax_flag = TernaryFlag.UNKNOWN
    else:
        tax_flag = TernaryFlag.NO

    reg = _reg()
    flags = [reg, rate_flag, tax_flag]
    if all(f == TernaryFlag.YES for f in flags):
        judgment = InvoiceJudgment.OK
    elif any(f == TernaryFlag.YES for f in flags):
        judgment = InvoiceJudgment.PARTIAL
    else:
        judgment = InvoiceJudgment.NG

    return InvoiceCheck(
        registration_number=reg,
        tax_rate_specified=rate_flag,
        tax_amount_specified=tax_flag,
        rates_present=sorted(rates),
        judgment=judgment,
    )
