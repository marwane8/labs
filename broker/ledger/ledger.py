"""Command side: validates intent and appends events. Queries rebuild projections."""

from __future__ import annotations

from collections import defaultdict
from dataclasses import replace
from datetime import date, datetime
from decimal import Decimal

from .calendar import US_2026, BusinessCalendar
from .events import Side, StockSplit, TradeBooked, TradeCancelled, TradeSettled
from .projection import Basis, State, fails, positions, project
from .store import EventStore
from .trace import span, trace


class LedgerError(Exception):
    pass


def _decimal(value: Decimal | int | str, name: str) -> Decimal:
    if isinstance(value, float):
        raise LedgerError(f"{name} must not be a float; pass Decimal, int or str")
    return Decimal(value)


class Ledger:
    def __init__(self, store: EventStore | None = None, calendar: BusinessCalendar = US_2026):
        self.store = store or EventStore()
        self.calendar = calendar

    def state(self, known_at: datetime | int | None = None) -> State:
        events = list(self.store.events(known_at))
        known = "everything" if known_at is None else f"known_at={known_at}"
        with span("Ledger", f"replay {len(events)}/{self.store.head} events ({known})"):
            return project(events)

    # Commands

    def book_trade(
        self,
        trade_id: str,
        account: str,
        counterparty: str,
        instrument: str,
        side: Side | str,
        quantity: Decimal | int | str,
        price: Decimal | int | str,
        trade_date: date,
        settle_date: date | None = None,
        currency: str = "USD",
    ) -> TradeBooked:
        with span("Ledger", f"book_trade {trade_id}: {account} {Side(side).value} {quantity} "
                            f"{instrument} @ {price} vs {counterparty} on {trade_date}"):
            event = self._trade_event(
                trade_id, account, counterparty, instrument, side, quantity, price,
                trade_date, settle_date, currency,
            )
            if self.store.get(event.event_id) is None and trade_id in self.state().trades:
                raise LedgerError(f"trade {trade_id} already booked")
            return self._append(event)

    def cancel_trade(self, trade_id: str, reason: str) -> TradeCancelled:
        with span("Ledger", f"cancel_trade {trade_id}: {reason}"):
            event = TradeCancelled(event_id=f"cancel:{trade_id}", trade_id=trade_id, reason=reason)
            if self.store.get(event.event_id) is None:
                self._require_cancellable(self.state(), trade_id)
            return self._append(event)

    def correct_trade(self, trade_id: str, new_trade_id: str, reason: str, **changes) -> TradeBooked:
        """Cancel/rebook as one atomic append. The original stays in the log,
        linked to its replacement, so the audit trail is never lost."""
        with span("Ledger", f"correct_trade {trade_id} -> {new_trade_id}: {reason} {changes}"):
            state = self.state()
            cancel = TradeCancelled(event_id=f"cancel:{trade_id}", trade_id=trade_id, reason=reason)
            if self.store.get(cancel.event_id) is None:
                self._require_cancellable(state, trade_id)
            if new_trade_id in state.trades and self.store.get(f"book:{new_trade_id}") is None:
                raise LedgerError(f"trade {new_trade_id} already booked")
            original = state.trades[trade_id]
            fields = dict(
                account=original.account,
                counterparty=original.counterparty,
                instrument=original.instrument,
                side=original.side,
                quantity=original.quantity,
                price=original.price,
                trade_date=original.trade_date,
                settle_date=original.settle_date if "trade_date" not in changes else None,
                currency=original.currency,
            )
            fields.update(changes)
            trace("Ledger", f"copy {trade_id}'s fields, override {sorted(changes)}")
            rebook = replace(self._trade_event(new_trade_id, **fields), replaces=trade_id)
            with span("Ledger", "-> EventStore.append(cancel, rebook)"):
                self.store.append(cancel, rebook)
            return self.store.get(rebook.event_id)

    def settle_trade(self, trade_id: str, settled_on: date) -> TradeSettled:
        with span("Ledger", f"settle_trade {trade_id} on {settled_on}"):
            event = TradeSettled(event_id=f"settle:{trade_id}", trade_id=trade_id, settled_on=settled_on)
            if self.store.get(event.event_id) is None:
                state = self.state()
                if not state.is_live(trade_id):
                    raise LedgerError(f"trade {trade_id} is not live")
                if settled_on < state.trades[trade_id].trade_date:
                    raise LedgerError("cannot settle before trade date")
                late = (settled_on - state.trades[trade_id].settle_date).days
                if late > 0:
                    trace("Ledger", f"{trade_id} settling {late} day(s) after contractual date")
            return self._append(event)

    def apply_split(self, instrument: str, ratio: Decimal | int | str, ex_date: date) -> StockSplit:
        with span("Ledger", f"apply_split {instrument} x{ratio} ex {ex_date}"):
            ratio = _decimal(ratio, "ratio")
            if ratio <= 0:
                raise LedgerError("split ratio must be positive")
            if not self.calendar.is_business_day(ex_date):
                raise LedgerError(f"ex-date {ex_date} is not a business day")
            event = StockSplit(
                event_id=f"split:{instrument}:{ex_date.isoformat()}",
                instrument=instrument,
                ratio=ratio,
                ex_date=ex_date,
            )
            trace("Ledger", "no positions rewritten; the split is applied at query time")
            return self._append(event)

    # Queries

    def positions(
        self, as_of: date, basis: Basis = Basis.TRADE, known_at: datetime | int | None = None
    ) -> dict[tuple[str, str], Decimal]:
        return positions(self.state(known_at), as_of, basis)

    def position(
        self,
        account: str,
        asset: str,
        as_of: date,
        basis: Basis = Basis.TRADE,
        known_at: datetime | int | None = None,
    ) -> Decimal:
        with span("Ledger", f"position {account}/{asset} as_of={as_of} basis={basis.value}"):
            qty = self.positions(as_of, basis, known_at).get((account, asset), Decimal(0))
            trace("Ledger", f"= {qty}")
            return qty

    def fails(self, as_of: date, known_at: datetime | int | None = None) -> list[TradeBooked]:
        with span("Ledger", f"fails as_of={as_of}"):
            return fails(self.state(known_at), as_of)

    def lineage(self, trade_id: str) -> list[str]:
        """Follow corrections forward: the original trade id to its current version."""
        with span("Ledger", f"lineage {trade_id}"):
            state = self.state()
            chain = [trade_id]
            while chain[-1] in state.replaced_by:
                trace("Ledger", f"{chain[-1]} replaced by {state.replaced_by[chain[-1]]}")
                chain.append(state.replaced_by[chain[-1]])
            return chain

    def trial_balance(self, as_of: date, basis: Basis = Basis.TRADE) -> dict[str, Decimal]:
        """Sum per asset across all accounts. Double-entry means every value is 0."""
        with span("Ledger", f"trial_balance as_of={as_of} basis={basis.value}"):
            totals: dict[str, Decimal] = defaultdict(Decimal)
            for (_, asset), qty in self.positions(as_of, basis).items():
                totals[asset] += qty
            for asset, qty in sorted(totals.items()):
                trace("Ledger", f"sum {asset} across accounts = {qty}")
            return {asset: qty for asset, qty in totals.items() if qty != 0}

    def reconcile(
        self, street: dict[tuple[str, str], Decimal], as_of: date, basis: Basis = Basis.SETTLED
    ) -> dict[tuple[str, str], tuple[Decimal, Decimal]]:
        """Breaks between our books and an external statement: key -> (ours, theirs)."""
        ours = self.positions(as_of, basis)
        keys = set(ours) | set(street)
        return {
            k: (ours.get(k, Decimal(0)), Decimal(street.get(k, 0)))
            for k in sorted(keys)
            if ours.get(k, Decimal(0)) != Decimal(street.get(k, 0))
        }

    # Internals

    def _trade_event(
        self, trade_id, account, counterparty, instrument, side, quantity, price,
        trade_date, settle_date, currency,
    ) -> TradeBooked:
        quantity = _decimal(quantity, "quantity")
        price = _decimal(price, "price")
        if quantity <= 0:
            raise LedgerError("quantity must be positive")
        if price <= 0:
            raise LedgerError("price must be positive")
        if account == counterparty:
            raise LedgerError("account and counterparty must differ")
        if not self.calendar.is_business_day(trade_date):
            raise LedgerError(f"trade date {trade_date} is not a business day")
        settle_date = settle_date or self.calendar.settle_date(trade_date)
        if settle_date < trade_date:
            raise LedgerError("settle date before trade date")
        trace("Ledger", f"validated {trade_id}: qty/price positive Decimals, business day")
        return TradeBooked(
            event_id=f"book:{trade_id}",
            trade_id=trade_id,
            account=account,
            counterparty=counterparty,
            instrument=instrument,
            side=Side(side),
            quantity=quantity,
            price=price,
            currency=currency,
            trade_date=trade_date,
            settle_date=settle_date,
        )

    def _require_cancellable(self, state: State, trade_id: str) -> None:
        if trade_id not in state.trades:
            raise LedgerError(f"unknown trade {trade_id}")
        if trade_id in state.cancelled:
            raise LedgerError(f"trade {trade_id} already cancelled")
        if trade_id in state.settled:
            raise LedgerError(
                f"trade {trade_id} has settled; book a reversing trade instead of cancelling"
            )
        trace("Ledger", f"{trade_id} is live and unsettled -> cancellable")

    def _append(self, event):
        with span("Ledger", f"-> EventStore.append({event.event_id})"):
            self.store.append(event)
        return self.store.get(event.event_id)
