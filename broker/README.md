# broker
Event-sourced trade ledger for learning broker-dealer position keeping. Pure Python 3.10+, no dependencies.

Every change is an immutable event in an append-only log. Positions are never stored; they are
derived by replaying events, so any past state can be rebuilt exactly.

## Layout
- `ledger/events.py` - domain events: `TradeBooked`, `TradeCancelled`, `TradeSettled`, `StockSplit`
- `ledger/store.py` - append-only store; idempotent on `event_id`, stamps `seq` + `recorded_at`, optional JSONL file
- `ledger/calendar.py` - business-day calendar, T+1 settlement, NYSE 2026 holidays
- `ledger/projection.py` - folds events into state; positions, splits, fails
- `ledger/ledger.py` - command API with validation, plus queries

## Concepts covered
| Problem | How it's handled |
|---|---|
| Trade date vs settle date | `Basis.TRADE`, `Basis.SETTLE` (contractual), `Basis.SETTLED` (actual) |
| Double entry | Each trade posts security + cash legs to account and counterparty; `trial_balance()` is always empty |
| Duplicate messages | Same `event_id` + same payload is a no-op; different payload raises `DuplicateEventError` |
| Busts / corrections | `cancel_trade`, `correct_trade` (atomic cancel + rebook, linked via `replaces`; `lineage()`) |
| Settlement fails | `fails(as_of)` - live trades past settle date without a settlement |
| Settled trades | Can't be cancelled; book a reversing trade instead |
| Stock splits | Applied at query time by trade date vs ex-date; open and backdated trades adjust correctly |
| Late trades / bitemporality | `known_at=` (timestamp or seq) reproduces what the books said at that time |
| Reconciliation | `reconcile(street, as_of)` returns breaks as `(ours, theirs)` |
| Money precision | `Decimal` only; floats are rejected |

## Run
```
python3 demo.py
python3 -m unittest discover -s tests -v
```

## Next exercises
- Cash dividends: ex/record/pay dates, manufactured dividends on shorts, due bills
- Tax lots and realized P&L (FIFO / specific ID), and how corrections re-order lots
- Partial settlement and CNS netting vs trade-for-trade
- Snapshots so queries don't replay the whole log
- Cash-in-lieu for fractional shares from reverse splits
- Stock loan, locates and recalls
