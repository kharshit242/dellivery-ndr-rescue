from __future__ import annotations

import math
from datetime import datetime
from typing import Any

from pydantic import BaseModel, ConfigDict, Field, field_validator


class NDRPayload(BaseModel):
    """Strict ingestion schema for TMS poller and webhook NDR payloads (AUD-04)."""

    model_config = ConfigDict(extra="allow", hide_input_in_errors=True)

    awb: str
    ndr_id: str | None = None
    brand: str = "Dellivery Brand"
    reason_code: str = "CUSTOMER_NOT_REACHABLE"
    courier_remark: str | None = None
    attempt_no: int = 1
    attempted_at: datetime | None = None
    payment_mode: str = "COD"
    cod_amount: int = 0
    customer: dict[str, Any] = Field(default_factory=dict)
    address: dict[str, Any] = Field(default_factory=dict)
    items: list[Any] = Field(default_factory=list)

    @field_validator("awb", mode="before")
    @classmethod
    def _validate_awb(cls, value: Any) -> str:
        if value is None or isinstance(value, (bool, dict, list)):
            raise ValueError("'awb' must be a non-empty string")
        awb = str(value).strip()
        if not awb:
            raise ValueError("'awb' cannot be empty")
        return awb

    @field_validator("brand", mode="before")
    @classmethod
    def _default_brand(cls, value: Any) -> str:
        return str(value) if value else "Dellivery Brand"

    @field_validator("reason_code", mode="before")
    @classmethod
    def _default_reason_code(cls, value: Any) -> str:
        return str(value) if value else "CUSTOMER_NOT_REACHABLE"

    @field_validator("payment_mode", mode="before")
    @classmethod
    def _default_payment_mode(cls, value: Any) -> str:
        return str(value) if value else "COD"

    @field_validator("courier_remark", mode="before")
    @classmethod
    def _coerce_remark(cls, value: Any) -> str | None:
        return str(value) if value is not None else None

    @field_validator("attempt_no", mode="before")
    @classmethod
    def _validate_attempt_no(cls, value: Any) -> int:
        if value is None:
            return 1
        if isinstance(value, bool):
            raise ValueError("'attempt_no' must be an integer >= 1")
        try:
            parsed = int(value)
        except (TypeError, ValueError, OverflowError) as exc:
            raise ValueError("'attempt_no' must be an integer >= 1") from exc
        if parsed < 1:
            raise ValueError("'attempt_no' must be >= 1")
        return parsed

    @field_validator("cod_amount", mode="before")
    @classmethod
    def _validate_cod_amount(cls, value: Any) -> int:
        if value is None:
            return 0
        if isinstance(value, bool):
            raise ValueError("'cod_amount' must be a finite non-negative number")
        try:
            numeric = float(value)
        except (TypeError, ValueError, OverflowError) as exc:
            raise ValueError("'cod_amount' must be a finite non-negative number") from exc
        if not math.isfinite(numeric) or numeric < 0:
            raise ValueError("'cod_amount' must be a finite non-negative number")
        return int(numeric)

    @field_validator("attempted_at", mode="before")
    @classmethod
    def _validate_attempted_at(cls, value: Any) -> datetime | None:
        if value is None:
            return None
        if isinstance(value, datetime):
            return value
        if not isinstance(value, str):
            raise ValueError("'attempted_at' must be an ISO-8601 string")
        try:
            return datetime.fromisoformat(value.replace("Z", "+00:00"))
        except ValueError as exc:
            raise ValueError("Invalid ISO-8601 'attempted_at'") from exc

    @field_validator("customer", mode="before")
    @classmethod
    def _validate_customer(cls, value: Any) -> dict[str, Any]:
        if value is None:
            return {}
        if not isinstance(value, dict):
            raise ValueError("'customer' must be an object")
        return value

    @field_validator("address", mode="before")
    @classmethod
    def _validate_address(cls, value: Any) -> dict[str, Any]:
        if value is None:
            return {}
        if not isinstance(value, dict):
            raise ValueError("'address' must be an object")
        return value

    @field_validator("items", mode="before")
    @classmethod
    def _validate_items(cls, value: Any) -> list[Any]:
        if value is None:
            return []
        if not isinstance(value, list):
            raise ValueError("'items' must be a list")
        return value


def parse_ndr_payload(ndr: dict[str, Any]) -> dict[str, Any]:
    """Validates raw TMS NDR dict and normalizes it into Shipment field values."""
    if not isinstance(ndr, dict):
        raise ValueError("NDR payload must be an object")
    model = NDRPayload.model_validate(ndr)
    customer = model.customer
    address = model.address
    return {
        "awb": model.awb,
        "ndr_id": str(model.ndr_id or f"NDR-{model.awb}"),
        "brand": model.brand,
        "reason_code": model.reason_code,
        "courier_remark": model.courier_remark,
        "attempt_no": model.attempt_no,
        "attempted_at": model.attempted_at,
        "payment_mode": model.payment_mode,
        "cod_amount": model.cod_amount,
        "customer_name": str(customer.get("name") or "Customer"),
        "customer_phone": str(customer.get("phone") or ""),
        "preferred_language": str(customer["preferred_language"]) if customer.get("preferred_language") else None,
        "address_line1": str(address.get("line1") or ""),
        "address_city": str(address.get("city") or ""),
        "address_pincode": str(address.get("pincode") or ""),
        "items_json": model.items,
    }
