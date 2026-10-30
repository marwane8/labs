"""Walk through a week in the life of a trade, tracing every component.
Run: python3 demo.py           (add --quiet to hide the trace)"""

import sys
from datetime import date, datetime, timedelta, timezone

from ledger import Basis, EventStore, Ledger, Side, trace

trace.enabled = "--quiet" not in sys.argv

MON, TUE, WED, THU = (date(2026, 10, d) for d in (26, 27, 28, 29))

clock_now = [datetime(2026, 10, 26, 15, 0, tzinfo=timezone.utc)]
ledger = Ledger(EventStore(clock=lambda: clock_now[0]))


def step(title):
    print(f"\n{'=' * 78}\n>>> {title}  [clock: {clock_now[0]:%a %H:%M} UTC]\n{'=' * 78}")


def show(as_of):
    print(f"\n--- positions as of {as_of} ---")
    for basis in Basis:
        pos = ledger.positions(as_of, basis)
        print(f"RESULT {basis.value:<8}", {f"{a}/{s}": str(q) for (a, s), q in sorted(pos.items())})


step("Monday: book two buys")
ledger.book_trade("T1", "ACME", "STREET", "AAPL", Side.BUY, 100, "230.10", MON)
ledger.book_trade("T2", "ACME", "STREET", "AAPL", Side.BUY, 50, "230.25", MON)

step("Monday: FIX resend of T1 arrives (duplicate message)")
ledger.book_trade("T1", "ACME", "STREET", "AAPL", Side.BUY, 100, "230.10", MON)

step("Monday EOD: publish positions")
show(MON)
eod = clock_now[0]

clock_now[0] += timedelta(hours=18)
step("Tuesday: correct T2's price, T1 settles")
ledger.correct_trade("T2", "T2-R1", "fat-finger price", price="231.25")
ledger.settle_trade("T1", TUE)

step("Tuesday: positions and fails")
show(TUE)
print("RESULT fails:", [t.trade_id for t in ledger.fails(TUE)])
print("RESULT lineage of T2:", ledger.lineage("T2"))

clock_now[0] += timedelta(days=2)
step("Thursday: 2-for-1 split (ex Wednesday) processed, T2-R1 settles late")
ledger.apply_split("AAPL", 2, WED)
ledger.settle_trade("T2-R1", THU)
show(THU)

step("Bitemporal: Monday's cash as published at Monday EOD vs. now")
print("RESULT then:", ledger.position("ACME", "USD", MON, known_at=eod))
print("RESULT now: ", ledger.position("ACME", "USD", MON))

step("Trial balance (double entry: must be empty)")
print("RESULT", ledger.trial_balance(THU))
