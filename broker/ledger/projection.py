"""Projections: derived state folded from events. Nothing here is stored; it can
always be rebuilt from the log, at any point in valid time and knowledge time."""

from __future__ import annotations

from collections import defaultdict
from dataclasses import dataclass, field
from datetime import date
from decimal import Decimal
from enum import Enum
from typing import Iterable

from .events import Event, Side, StockSplit, TradeBooked, TradeCancelled, TradeSettled
from .trace import span, trace


class Basis(str, Enum):
    TRADE = "trade"  # economic exposure from trade date (risk, P&L)
    SETTLE = "settle"  # contractual: assumes everything settles on settle date
    SETTLED = "settled"  # actual: only what has really settled (custody, 15c3-3)


@dataclass(frozen=True)
class Posting:
    account: str
    asset: str  # instrument or currency
    quantity: Decimal
    trade_id: str
    trade_date: date
    effective: date


@dataclass
class State:
    trades: dict[str, TradeBooked] = field(default_factory=dict)
    cancelled: dict[str, TradeCancelled] = field(default_factory=dict)
    settled: dict[str, TradeSettled] = field(default_factory=dict)
    splits: list[StockSplit] = field(default_factory=list)
    replaced_by: dict[str, str] = field(default_factory=dict)

    def is_live(self, trade_id: str) -> bool:
        return trade_id in self.trades and trade_id not in self.cancelled

    def live_trades(self) -> Iterable[TradeBooked]:
        return (t for t in self.trades.values() if t.trade_id not in self.cancelled)


def project(events: Iterable[Event]) -> State:
    state = State()
    for e in events:
        match e:
            case TradeBooked():
                state.trades[e.trade_id] = e
                if e.replaces:
                    state.replaced_by[e.replaces] = e.trade_id
                note = f"replaces {e.replaces}" if e.replaces else "new trade"
                trace("Projection", f"seq {e.seq} TradeBooked {e.trade_id} ({note})")
            case TradeCancelled():
                state.cancelled[e.trade_id] = e
                trace("Projection", f"seq {e.seq} TradeCancelled {e.trade_id} -> no longer live")
            case TradeSettled():
                state.settled[e.trade_id] = e
                trace("Projection", f"seq {e.seq} TradeSettled {e.trade_id} on {e.settled_on}")
            case StockSplit():
                state.splits.append(e)
                trace("Projection", f"seq {e.seq} StockSplit {e.instrument} x{e.ratio} ex {e.ex_date}")
    live = sum(1 for _ in state.live_trades())
    trace("Projection", f"State: {len(state.trades)} trades ({live} live), "
                        f"{len(state.settled)} settled, {len(state.splits)} splits")
    return state


def postings(trade: TradeBooked, effective: date) -> list[Posting]:
    """Double-entry: every leg has an equal and opposite leg at the counterparty."""
    sign = Decimal(1) if trade.side is Side.BUY else Decimal(-1)
    qty = sign * trade.quantity
    cash = -qty * trade.price
    legs = [
        (trade.account, trade.instrument, qty),
        (trade.counterparty, trade.instrument, -qty),
        (trade.account, trade.currency, cash),
        (trade.counterparty, trade.currency, -cash),
    ]
    return [Posting(a, asset, q, trade.trade_id, trade.trade_date, effective) for a, asset, q in legs]


def split_factor(state: State, instrument: str, trade_date: date, as_of: date) -> Decimal:
    """Splits apply to a trade if it was executed before the ex-date and we are
    looking at a date on/after it. Keyed on trade date, so open trades are
    adjusted too and a pre-ex trade settles in post-split shares."""
    factor = Decimal(1)
    for s in state.splits:
        if s.instrument == instrument and trade_date < s.ex_date <= as_of:
            factor *= s.ratio
    return factor


def effective_date(state: State, trade: TradeBooked, basis: Basis) -> date | None:
    if basis is Basis.TRADE:
        return trade.trade_date
    if basis is Basis.SETTLE:
        return trade.settle_date
    settlement = state.settled.get(trade.trade_id)
    return settlement.settled_on if settlement else None


def positions(state: State, as_of: date, basis: Basis) -> dict[tuple[str, str], Decimal]:
    totals: dict[tuple[str, str], Decimal] = defaultdict(Decimal)
    with span("Projection", f"positions(as_of={as_of}, basis={basis.value})"):
        for trade in state.live_trades():
            effective = effective_date(state, trade, basis)
            if effective is None:
                trace("Projection", f"{trade.trade_id}: not settled yet -> skip")
                continue
            if effective > as_of:
                trace("Projection", f"{trade.trade_id}: effective {effective} > as_of -> skip")
                continue
            factor = split_factor(state, trade.instrument, trade.trade_date, as_of)
            legs = []
            for p in postings(trade, effective):
                qty = p.quantity
                if p.asset == trade.instrument:
                    qty *= factor
                totals[(p.account, p.asset)] += qty
                legs.append(f"{p.account}/{p.asset} {qty:+}")
            split_note = f", split x{factor}" if factor != 1 else ""
            trace("Projection", f"{trade.trade_id}: effective {effective}{split_note} -> {', '.join(legs)}")
    return {k: v for k, v in totals.items() if v != 0}


def fails(state: State, as_of: date) -> list[TradeBooked]:
    """Live trades past contractual settle date that have not settled."""
    result = sorted(
        (
            t
            for t in state.live_trades()
            if t.settle_date <= as_of
            and (t.trade_id not in state.settled or state.settled[t.trade_id].settled_on > as_of)
        ),
        key=lambda t: (t.settle_date, t.trade_id),
    )
    for t in result:
        trace("Projection", f"FAIL {t.trade_id}: due {t.settle_date}, not settled by {as_of}")
    return result
