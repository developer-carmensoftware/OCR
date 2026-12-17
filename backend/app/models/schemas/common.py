from pydantic import BaseModel


class FieldMapping(BaseModel):
    dept: str | None = None
    acc: str | None = None
    # Which layout this key came from: `None` (any layout), `settlement_detail` or
    # `settlement_summary`. Display-only; the JV builder never reads it
    # (BUAccountingMappingEntry.source, decision-log #29).
    source: str | None = None


class Page[T](BaseModel):
    """One window of a list endpoint. See `app.utils.pagination.paginate`.

    `total` is the count of *all* matching rows, not `len(data)`.
    """

    total: int
    limit: int
    offset: int
    data: list[T]
