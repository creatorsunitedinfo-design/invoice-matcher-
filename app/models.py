"""データモデル定義（Pydantic）

中核は「証憑(ExtractedTransaction) → 仕訳(JournalEntry)」。
突合系(StatementLine/Receipt/MatchResult)は補助機能として残置。
"""
from __future__ import annotations
from datetime import date
from enum import Enum
from typing import Optional, Literal
from pydantic import BaseModel, Field


# =========================================================
#  共通：税率内訳
# =========================================================
class TaxRateBreakdown(BaseModel):
    """税率別の課税額"""
    rate_percent: Literal[8, 10] = Field(description="税率（8 or 10）")
    taxable_amount: Optional[int] = Field(default=None, description="課税対象額（円）")
    tax_amount: Optional[int] = Field(default=None, description="税額（円）")


# =========================================================
#  証憑の種類
# =========================================================
class DocType(str, Enum):
    RECEIPT = "領収書"
    INVOICE = "請求書"
    BANK = "銀行明細"
    CARD = "カード明細"
    UNKNOWN = "不明"


class Direction(str, Enum):
    """資金の方向：出金（経費・支払）か入金（売上・入金）か"""
    EXPENSE = "出金"
    INCOME = "入金"
    UNKNOWN = "不明"


# =========================================================
#  税区分
# =========================================================
class TaxCategory(str, Enum):
    TAXABLE_10 = "課税仕入10%"
    TAXABLE_8 = "課税仕入8%(軽減)"
    SALES_10 = "課税売上10%"
    SALES_8 = "課税売上8%(軽減)"
    NON_TAXABLE = "非課税"
    OUT_OF_SCOPE = "不課税・対象外"
    UNKNOWN = "区分不明"


# =========================================================
#  証憑から抽出した1取引
# =========================================================
class ExtractedTransaction(BaseModel):
    """証憑（画像・PDF・CSV1行）から抽出した1取引データ"""
    source_file: str = Field(description="元ファイル名")
    source_hash: str = Field(default="", description="証憑のハッシュ（キャッシュ／重複判定用）")
    doc_type: DocType = Field(default=DocType.UNKNOWN, description="証憑種別")
    direction: Direction = Field(default=Direction.EXPENSE, description="出金/入金")

    txn_date: Optional[date] = Field(default=None, description="取引日")
    counterparty: Optional[str] = Field(default=None, description="取引先・店名")
    amount: Optional[int] = Field(default=None, description="総額（税込・円）")

    registration_number: Optional[str] = Field(default=None, description="インボイス登録番号(T+13桁)")
    tax_breakdown: list[TaxRateBreakdown] = Field(default_factory=list, description="税率内訳")

    description: Optional[str] = Field(default=None, description="摘要のもと（品目・用途など）")
    suggested_account: Optional[str] = Field(default=None, description="AIが提案する借方勘定科目")
    raw_text: Optional[str] = Field(default=None, description="抽出生テキスト（デバッグ用）")
    confidence: float = Field(default=1.0, ge=0, le=1, description="抽出信頼度")
    notes: Optional[str] = Field(default=None, description="不明箇所などの注記")


# =========================================================
#  生成された仕訳
# =========================================================
class JournalEntry(BaseModel):
    """複式の1仕訳（Keeper財務 仕訳帳フォーマット準拠）"""
    txn_date: Optional[date] = Field(default=None, description="計上日")
    debit_code: Optional[str] = Field(default=None, description="借方科目コード")
    debit_account: str = Field(default="", description="借方科目")
    debit_sub: Optional[str] = Field(default=None, description="借方補助科目")
    credit_code: Optional[str] = Field(default=None, description="貸方科目コード")
    credit_account: str = Field(default="", description="貸方科目")
    credit_sub: Optional[str] = Field(default=None, description="貸方補助科目")
    amount: int = Field(default=0, description="金額（税込・円）")
    consumption_tax: Optional[int] = Field(default=None, description="消費税額")
    tax_code: Optional[str] = Field(default=None, description="税コード（Keeper）")
    tax_rate: Optional[str] = Field(default=None, description="税率（10 / 8* など）")
    tax_category: TaxCategory = Field(default=TaxCategory.UNKNOWN, description="税区分")
    counterparty: Optional[str] = Field(default=None, description="取引先")
    partner_code: Optional[str] = Field(default=None, description="取引先コード")
    description: str = Field(default="", description="摘要")
    registration_number: Optional[str] = Field(default=None, description="登録番号（インボイス）")
    source_ref: str = Field(default="", description="元証憑ファイル名")
    source_image_path: Optional[str] = Field(default=None, description="元証憑画像の保存パス（プレビュー用）")
    confidence: float = Field(default=0.0, description="自動生成の自信度")
    needs_review: bool = Field(default=True, description="要確認フラグ")
    review_reason: str = Field(default="", description="要確認の理由")
    note: str = Field(default="", description="手動メモ")


# =========================================================
#  顧問先マスター・過去仕訳
# =========================================================
class ClientMaster(BaseModel):
    client_id: str = Field(description="顧問先ID（例：A-001）")
    name: str = Field(description="顧問先名称")
    entity_type: Literal["個人", "法人"] = Field(default="法人", description="個人事業主か法人か")
    note: Optional[str] = None


class JournalEntryRecord(BaseModel):
    """過去仕訳データ（顧問先別の学習用）"""
    client_id: str
    txn_date: Optional[date] = None
    counterparty: str = Field(description="取引先・店名")
    amount: Optional[int] = None
    debit_account: str = Field(description="借方科目")
    debit_sub: Optional[str] = None
    credit_account: Optional[str] = None
    credit_sub: Optional[str] = None
    tax_category: Optional[str] = None
    partner_code: Optional[str] = None


# =========================================================
#  コスト記録
# =========================================================
class CostRecord(BaseModel):
    timestamp: str
    model: str
    input_tokens: int = 0
    output_tokens: int = 0
    cached_tokens: int = 0
    estimated_jpy: float = 0.0
    image_count: int = 1
    cache_hit: bool = False


# =========================================================
#  （補助機能）突合系モデル ※脇に残置
# =========================================================
class Receipt(BaseModel):
    source_file: str
    image_hash: str
    issue_date: Optional[date] = None
    vendor_name: Optional[str] = None
    total_amount: Optional[int] = None
    registration_number: Optional[str] = None
    tax_breakdown: list[TaxRateBreakdown] = Field(default_factory=list)
    raw_text: Optional[str] = None
    confidence: float = 1.0
    extraction_notes: Optional[str] = None


class StatementLine(BaseModel):
    line_no: int
    use_date: date
    vendor_name: str
    amount: int
    raw: dict = Field(default_factory=dict)


class InvoiceJudgment(str, Enum):
    OK = "○"
    PARTIAL = "△"
    NG = "✗"


class TernaryFlag(str, Enum):
    YES = "有"
    NO = "無"
    UNKNOWN = "不明"


class MatchStatus(str, Enum):
    MATCHED = "○"
    NOT_FOUND = "✗"
    AMBIGUOUS = "△"


class InvoiceCheck(BaseModel):
    registration_number: TernaryFlag = TernaryFlag.UNKNOWN
    tax_rate_specified: TernaryFlag = TernaryFlag.UNKNOWN
    tax_amount_specified: TernaryFlag = TernaryFlag.UNKNOWN
    rates_present: list[int] = Field(default_factory=list)
    judgment: InvoiceJudgment = InvoiceJudgment.NG

    @property
    def is_compliant(self) -> bool:
        return self.judgment == InvoiceJudgment.OK


class MatchResult(BaseModel):
    statement: StatementLine
    matched_receipt: Optional[Receipt] = None
    candidates: list[Receipt] = Field(default_factory=list)
    match_status: MatchStatus = MatchStatus.NOT_FOUND
    invoice_check: Optional[InvoiceCheck] = None
    suggested_account: Optional[str] = None
    suggested_sub_account: Optional[str] = None
    suggested_partner_code: Optional[str] = None
    note: str = ""
