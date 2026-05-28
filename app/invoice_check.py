"""インボイス3要件チェック

判定基準（要件定義書 4-2 準拠）:
  1. 登録番号: T + 13桁の数字
  2. 税率明記: 8% または 10% が記載されている
  3. 税額明記: 税率ごとの税額が記載されている
"""
from __future__ import annotations
import re

from .models import Receipt, InvoiceCheck, InvoiceJudgment, TernaryFlag

REGISTRATION_NUMBER_RE = re.compile(r"T\d{13}")


def _check_registration(receipt: Receipt) -> TernaryFlag:
    if receipt.registration_number:
        if REGISTRATION_NUMBER_RE.fullmatch(receipt.registration_number.strip()):
            return TernaryFlag.YES
    # raw_textから救済検出
    if receipt.raw_text and REGISTRATION_NUMBER_RE.search(receipt.raw_text):
        return TernaryFlag.YES
    if receipt.confidence < 0.3:
        return TernaryFlag.UNKNOWN
    return TernaryFlag.NO


def _check_rate(receipt: Receipt) -> tuple[TernaryFlag, list[int]]:
    rates_found: set[int] = set()
    for tb in receipt.tax_breakdown:
        rates_found.add(int(tb.rate_percent))
    # raw_text 補助
    if not rates_found and receipt.raw_text:
        if re.search(r"10\s*[%％]", receipt.raw_text):
            rates_found.add(10)
        if re.search(r"8\s*[%％]", receipt.raw_text):
            rates_found.add(8)
    if rates_found:
        return TernaryFlag.YES, sorted(rates_found)
    if receipt.confidence < 0.3:
        return TernaryFlag.UNKNOWN, []
    return TernaryFlag.NO, []


def _check_tax_amount(receipt: Receipt) -> TernaryFlag:
    if receipt.tax_breakdown and any(tb.tax_amount is not None for tb in receipt.tax_breakdown):
        return TernaryFlag.YES
    if receipt.confidence < 0.3:
        return TernaryFlag.UNKNOWN
    return TernaryFlag.NO


def evaluate_invoice(receipt: Receipt) -> InvoiceCheck:
    reg = _check_registration(receipt)
    rate, rates = _check_rate(receipt)
    tax = _check_tax_amount(receipt)

    flags = [reg, rate, tax]
    if all(f == TernaryFlag.YES for f in flags):
        judgment = InvoiceJudgment.OK
    elif any(f == TernaryFlag.YES for f in flags):
        judgment = InvoiceJudgment.PARTIAL
    else:
        judgment = InvoiceJudgment.NG

    return InvoiceCheck(
        registration_number=reg,
        tax_rate_specified=rate,
        tax_amount_specified=tax,
        rates_present=rates,
        judgment=judgment,
    )
