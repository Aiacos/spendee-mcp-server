"""Shared model primitives and the JSON envelope returned by every tool."""

from __future__ import annotations

from decimal import Decimal
from typing import Annotated, Any

from pydantic import BaseModel, ConfigDict, PlainSerializer

from ..errors import SpendeeError

#: Monetary amount: exact internally (Decimal), plain JSON number on the wire.
Money = Annotated[
    Decimal,
    PlainSerializer(lambda value: float(value), return_type=float, when_used="json"),
]

SOURCE = "spendee"


class BaseSpendeeModel(BaseModel):
    """Base for every domain model.

    ``extra="ignore"`` is deliberate: upstream regularly adds fields, and an
    unknown key must never turn into a tool failure.
    """

    model_config = ConfigDict(
        extra="ignore",
        populate_by_name=True,
        str_strip_whitespace=True,
        ser_json_timedelta="iso8601",
    )

    def to_json_dict(self) -> dict[str, Any]:
        return self.model_dump(mode="json", exclude_none=True)


class ResponseMeta(BaseSpendeeModel):
    source: str = SOURCE
    count: int | None = None
    capabilities: list[str] = []


def ok_response(
    data: Any,
    *,
    capabilities: list[str] | None = None,
    count: int | None = None,
    **meta: Any,
) -> dict[str, Any]:
    """Build the success envelope.

    ``count`` is inferred for list payloads so tools don't have to repeat it.
    """
    if count is None and isinstance(data, list):
        count = len(data)

    meta_block: dict[str, Any] = {"source": SOURCE}
    if count is not None:
        meta_block["count"] = count
    meta_block["capabilities"] = capabilities or []
    meta_block.update({key: value for key, value in meta.items() if value is not None})

    return {"ok": True, "data": data, "meta": meta_block}


def error_response(error: SpendeeError, **meta: Any) -> dict[str, Any]:
    """Build the failure envelope. Never raises, never leaks credentials."""
    payload: dict[str, Any] = {"ok": False, "error": error.to_dict()}
    meta_block = {"source": SOURCE, **{k: v for k, v in meta.items() if v is not None}}
    payload["meta"] = meta_block
    return payload


def serialize_list(items: list[BaseSpendeeModel]) -> list[dict[str, Any]]:
    return [item.to_json_dict() for item in items]


__all__ = [
    "BaseSpendeeModel",
    "Money",
    "ResponseMeta",
    "ok_response",
    "error_response",
    "serialize_list",
    "SOURCE",
]
