"""Domain events. Events are immutable facts; state is always derived from them."""

from __future__ import annotations

from dataclasses import asdict, dataclass, fields
from datetime import date, datetime
from decimal import Decimal
from enum import Enum


class Side(str, Enum):
    BUY = "BUY"
    SELL = "SELL"


@dataclass(frozen=True)
class Event:
    """Base event. `event_id` is the idempotency key; `seq` and `recorded_at`
    (knowledge time) are assigned by the store when the event is appended."""

    event_id: str
    seq: int = 0
    recorded_at: datetime | None = None


@dataclass(frozen=True)
class TradeBooked(Event):
    trade_id: str = ""
    account: str = ""
    counterparty: str = ""
    instrument: str = ""
    side: Side = Side.BUY
    quantity: Decimal = Decimal(0)
    price: Decimal = Decimal(0)
    currency: str = "USD"
    trade_date: date | None = None
    settle_date: date | None = None
    replaces: str | None = None  # trade_id this booking corrects, if any


@dataclass(frozen=True)
class TradeCancelled(Event):
    trade_id: str = ""
    reason: str = ""


@dataclass(frozen=True)
class TradeSettled(Event):
    trade_id: str = ""
    settled_on: date | None = None


@dataclass(frozen=True)
class StockSplit(Event):
    """`ratio` new shares per old share: 2 for a 2-for-1, 0.1 for a 1-for-10."""

    instrument: str = ""
    ratio: Decimal = Decimal(1)
    ex_date: date | None = None


EVENT_TYPES: dict[str, type[Event]] = {
    cls.__name__: cls for cls in (TradeBooked, TradeCancelled, TradeSettled, StockSplit)
}


def to_dict(event: Event) -> dict:
    out = {"type": type(event).__name__}
    for key, value in asdict(event).items():
        if isinstance(value, (Decimal, date, datetime)):
            value = value.isoformat() if not isinstance(value, Decimal) else str(value)
        elif isinstance(value, Enum):
            value = value.value
        out[key] = value
    return out


def from_dict(data: dict) -> Event:
    data = dict(data)
    cls = EVENT_TYPES[data.pop("type")]
    kwargs = {}
    for f in fields(cls):
        if f.name not in data:
            continue
        value = data[f.name]
        if value is not None:
            if f.type in ("Decimal",):
                value = Decimal(value)
            elif f.type in ("date | None",):
                value = date.fromisoformat(value)
            elif f.type in ("datetime | None",):
                value = datetime.fromisoformat(value)
            elif f.type in ("Side",):
                value = Side(value)
        kwargs[f.name] = value
    return cls(**kwargs)
