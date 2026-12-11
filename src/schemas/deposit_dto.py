from datetime import datetime
from decimal import Decimal

from pydantic import BaseModel, ConfigDict, Field

from src.domain.models import DepositStatus, DepositType


class OriginDetailsDTO(BaseModel):
    model_config = ConfigDict(extra="forbid")

    depositor_id_type: str | None = Field(None, max_length=32, example="DNI")
    depositor_id_number: str | None = Field(None, max_length=64, example="74883321")
    depositor_full_name: str | None = Field(None, max_length=128, example="Carlos Gomez")
    branch_id: str | None = Field(None, max_length=64, example="BR-MIRAFLORES-01")
    teller_id: str | None = Field(None, max_length=64, example="USER-TL-509")


class AmlDeclarationDTO(BaseModel):
    model_config = ConfigDict(extra="forbid")

    aml_form_id: str = Field(..., max_length=64, example="AML-2026-00492")
    funds_source: str = Field(..., max_length=64, example="SALARY")


class DepositCreateRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    target_account_id: str = Field(
        ...,
        min_length=5,
        max_length=64,
        pattern=r"^[A-Za-z0-9_-]+$",
        example="ACC-USD-88992211",
    )
    amount: Decimal = Field(..., gt=0, decimal_places=2, example=1500.50)
    currency: str = Field("USD", pattern="^USD$", description="Moneda obligatoria: USD")
    deposit_type: DepositType = Field(DepositType.DEP_CASH_USD, example=DepositType.DEP_CASH_USD)
    origin_details: OriginDetailsDTO | None = None
    aml_declaration: AmlDeclarationDTO | None = None
    notes: str | None = Field(None, max_length=255)


class DepositResponseDTO(BaseModel):
    deposit_id: str
    status: DepositStatus
    target_account_id: str
    amount: Decimal
    currency: str
    fee_applied: Decimal = Decimal("0.00")
    net_credited_amount: Decimal
    account_service_tx_id: str | None = None
    created_at: datetime
    completed_at: datetime | None = None
    receipt_url: str | None = None
    error_reason: str | None = None


class DepositHistoryItemDTO(BaseModel):
    deposit_id: str
    amount: Decimal
    currency: str
    status: DepositStatus
    created_at: datetime


class DepositPaginationDTO(BaseModel):
    total: int
    limit: int
    offset: int


class DepositHistoryResponseDTO(BaseModel):
    items: list[DepositHistoryItemDTO]
    pagination: DepositPaginationDTO
