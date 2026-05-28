"""明細×領収書 突合ロジック

マッチング条件:
  - 金額が一致（±許容差）
  - 日付差が許容範囲内（カード計上日 vs 領収書発行日のズレを吸収）
  - 候補が複数ある場合は AMBIGUOUS としてリスト表示し、手動選択を促す
"""
from __future__ import annotations
from datetime import date

from .models import StatementLine, Receipt, MatchResult, MatchStatus
from .invoice_check import evaluate_invoice


def _score(stmt: StatementLine, receipt: Receipt,
           date_tol: int, amount_tol: int) -> float | None:
    if receipt.total_amount is None:
        return None
    if abs(receipt.total_amount - stmt.amount) > amount_tol:
        return None
    if receipt.issue_date is None:
        # 日付不明なら金額一致のみで仮マッチ（スコア低め）
        return 1.0
    diff_days = abs((receipt.issue_date - stmt.use_date).days)
    if diff_days > date_tol:
        return None
    # 金額完全一致 + 日付近接 → 高スコア
    amount_match = 1.0 - abs(receipt.total_amount - stmt.amount) / max(stmt.amount, 1)
    date_match = 1.0 - diff_days / max(date_tol + 1, 1)
    return 0.6 * amount_match + 0.4 * date_match


def match_statements(
    statements: list[StatementLine],
    receipts: list[Receipt],
    date_tolerance_days: int = 3,
    amount_tolerance_yen: int = 0,
) -> list[MatchResult]:
    """各明細行に対し、最も合う領収書を割り当てる（greedy）"""
    used_hashes: set[str] = set()
    results: list[MatchResult] = []

    # スコア計算
    for stmt in statements:
        scored: list[tuple[float, Receipt]] = []
        for r in receipts:
            if r.image_hash in used_hashes:
                continue
            s = _score(stmt, r, date_tolerance_days, amount_tolerance_yen)
            if s is not None:
                scored.append((s, r))
        scored.sort(key=lambda x: x[0], reverse=True)

        if not scored:
            results.append(MatchResult(statement=stmt, match_status=MatchStatus.NOT_FOUND))
            continue

        # トップが他候補と僅差なら AMBIGUOUS
        top_score, top_receipt = scored[0]
        ambiguous = len(scored) > 1 and (scored[0][0] - scored[1][0]) < 0.05

        if ambiguous:
            candidates = [r for _, r in scored[:5]]
            results.append(MatchResult(
                statement=stmt,
                matched_receipt=top_receipt,
                candidates=candidates,
                match_status=MatchStatus.AMBIGUOUS,
                invoice_check=evaluate_invoice(top_receipt),
            ))
        else:
            used_hashes.add(top_receipt.image_hash)
            results.append(MatchResult(
                statement=stmt,
                matched_receipt=top_receipt,
                match_status=MatchStatus.MATCHED,
                invoice_check=evaluate_invoice(top_receipt),
            ))
    return results
