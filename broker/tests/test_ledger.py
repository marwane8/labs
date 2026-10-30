import tempfile
import unittest
from datetime import date, datetime, timedelta, timezone
from decimal import Decimal
from pathlib import Path

from ledger import (
    Basis,
    BusinessCalendar,
    DuplicateEventError,
    EventStore,
    Ledger,
    LedgerError,
    Side,
)

MON = date(2026, 10, 26)
TUE = date(2026, 10, 27)
WED = date(2026, 10, 28)
THU = date(2026, 10, 29)
FRI = date(2026, 10, 30)
NEXT_MON = date(2026, 11, 2)


class FakeClock:
    def __init__(self):
        self.now = datetime(2026, 10, 26, 16, 0, tzinfo=timezone.utc)

    def __call__(self):
        return self.now

    def advance(self, **kwargs):
        self.now += timedelta(**kwargs)


def buy(ledger, trade_id="T1", qty=100, price="10", trade_date=MON, **kw):
    return ledger.book_trade(
        trade_id, kw.pop("account", "ACME"), kw.pop("counterparty", "STREET"),
        kw.pop("instrument", "AAPL"), kw.pop("side", Side.BUY), qty, price, trade_date, **kw,
    )


class CalendarTest(unittest.TestCase):
    def test_t_plus_one_skips_weekends_and_holidays(self):
        cal = BusinessCalendar([date(2026, 11, 26)])  # Thanksgiving
        self.assertEqual(cal.settle_date(FRI), NEXT_MON)
        self.assertEqual(cal.settle_date(date(2026, 11, 25)), date(2026, 11, 27))


class BookingTest(unittest.TestCase):
    def setUp(self):
        self.ledger = Ledger()

    def test_trade_date_vs_settle_date_positions(self):
        buy(self.ledger)
        self.assertEqual(self.ledger.position("ACME", "AAPL", MON, Basis.TRADE), 100)
        self.assertEqual(self.ledger.position("ACME", "AAPL", MON, Basis.SETTLE), 0)
        self.assertEqual(self.ledger.position("ACME", "AAPL", TUE, Basis.SETTLE), 100)
        self.assertEqual(self.ledger.position("ACME", "USD", MON, Basis.TRADE), -1000)

    def test_double_entry_trial_balance_is_zero(self):
        buy(self.ledger, "T1")
        buy(self.ledger, "T2", qty=40, price="10.37", side=Side.SELL, counterparty="GSCO")
        for basis in Basis:
            self.assertEqual(self.ledger.trial_balance(TUE, basis), {})

    def test_rejects_floats_and_bad_input(self):
        with self.assertRaises(LedgerError):
            buy(self.ledger, price=10.1)
        with self.assertRaises(LedgerError):
            buy(self.ledger, qty=0)
        with self.assertRaises(LedgerError):
            buy(self.ledger, trade_date=date(2026, 10, 31))  # Saturday

    def test_duplicate_message_is_idempotent(self):
        buy(self.ledger)
        buy(self.ledger)  # e.g. a FIX resend
        self.assertEqual(self.ledger.store.head, 1)
        self.assertEqual(self.ledger.position("ACME", "AAPL", MON), 100)

    def test_same_id_different_payload_is_rejected(self):
        buy(self.ledger)
        with self.assertRaises(DuplicateEventError):
            buy(self.ledger, qty=200)


class CorrectionTest(unittest.TestCase):
    def setUp(self):
        self.ledger = Ledger()

    def test_cancel_removes_trade_but_keeps_history(self):
        buy(self.ledger)
        self.ledger.cancel_trade("T1", "busted by exchange")
        self.assertEqual(self.ledger.position("ACME", "AAPL", MON), 0)
        self.assertEqual(self.ledger.store.head, 2)
        with self.assertRaises(LedgerError):
            self.ledger.cancel_trade("T2", "unknown")

    def test_cancel_rebook_is_atomic_and_linked(self):
        buy(self.ledger)
        self.ledger.correct_trade("T1", "T1-R1", "wrong account", account="ACME-2")
        self.ledger.correct_trade("T1-R1", "T1-R2", "wrong price", price="10.05")
        self.assertEqual(self.ledger.position("ACME", "AAPL", MON), 0)
        self.assertEqual(self.ledger.position("ACME-2", "AAPL", MON), 100)
        self.assertEqual(self.ledger.position("ACME-2", "USD", MON), Decimal("-1005.00"))
        self.assertEqual(self.ledger.lineage("T1"), ["T1", "T1-R1", "T1-R2"])

    def test_correcting_trade_date_recomputes_settle_date(self):
        buy(self.ledger)
        rebook = self.ledger.correct_trade("T1", "T1-R1", "wrong date", trade_date=THU)
        self.assertEqual(rebook.settle_date, FRI)

    def test_settled_trade_cannot_be_cancelled(self):
        buy(self.ledger)
        self.ledger.settle_trade("T1", TUE)
        with self.assertRaises(LedgerError):
            self.ledger.cancel_trade("T1", "too late")


class SettlementTest(unittest.TestCase):
    def setUp(self):
        self.ledger = Ledger()
        buy(self.ledger, "T1")
        buy(self.ledger, "T2", qty=50)

    def test_fails_are_trades_past_settle_date_not_settled(self):
        self.ledger.settle_trade("T1", TUE)
        self.assertEqual(self.ledger.fails(MON), [])
        self.assertEqual([t.trade_id for t in self.ledger.fails(TUE)], ["T2"])
        self.ledger.settle_trade("T2", THU)  # settles two days late
        self.assertEqual([t.trade_id for t in self.ledger.fails(WED)], ["T2"])
        self.assertEqual(self.ledger.fails(THU), [])

    def test_settled_basis_only_counts_actual_settlement(self):
        self.ledger.settle_trade("T1", TUE)
        self.assertEqual(self.ledger.position("ACME", "AAPL", TUE, Basis.SETTLE), 150)
        self.assertEqual(self.ledger.position("ACME", "AAPL", TUE, Basis.SETTLED), 100)

    def test_reconcile_reports_breaks(self):
        self.ledger.settle_trade("T1", TUE)
        street = {("ACME", "AAPL"): Decimal(150), ("ACME", "USD"): Decimal(-1000),
                  ("STREET", "AAPL"): Decimal(-100), ("STREET", "USD"): Decimal(1000)}
        breaks = self.ledger.reconcile(street, TUE)
        self.assertEqual(breaks, {("ACME", "AAPL"): (Decimal(100), Decimal(150))})


class SplitTest(unittest.TestCase):
    def setUp(self):
        self.ledger = Ledger()

    def test_split_adjusts_positions_from_ex_date(self):
        buy(self.ledger)
        self.ledger.apply_split("AAPL", 2, WED)
        self.assertEqual(self.ledger.position("ACME", "AAPL", TUE), 100)
        self.assertEqual(self.ledger.position("ACME", "AAPL", WED), 200)
        self.assertEqual(self.ledger.position("ACME", "USD", WED), -1000)  # cash untouched

    def test_trades_after_ex_date_are_already_post_split(self):
        self.ledger.apply_split("AAPL", 2, WED)
        buy(self.ledger, "T1", trade_date=THU, price="5")
        self.assertEqual(self.ledger.position("ACME", "AAPL", THU), 100)

    def test_open_trade_spanning_ex_date_settles_post_split(self):
        buy(self.ledger, trade_date=TUE)  # settles WED, which is the ex-date
        self.ledger.apply_split("AAPL", 2, WED)
        self.assertEqual(self.ledger.position("ACME", "AAPL", WED, Basis.SETTLE), 200)
        self.assertEqual(self.ledger.trial_balance(WED, Basis.SETTLE), {})

    def test_backdated_pre_split_trade_gets_adjusted(self):
        self.ledger.apply_split("AAPL", 2, WED)
        buy(self.ledger, "LATE", trade_date=MON)  # reported after the split was processed
        self.assertEqual(self.ledger.position("ACME", "AAPL", THU), 200)

    def test_reverse_split_leaves_fractional_shares(self):
        buy(self.ledger, qty=15)
        self.ledger.apply_split("AAPL", "0.1", WED)
        self.assertEqual(self.ledger.position("ACME", "AAPL", WED), Decimal("1.5"))


class BitemporalTest(unittest.TestCase):
    def test_reproduce_what_we_knew_before_a_late_trade(self):
        clock = FakeClock()
        ledger = Ledger(EventStore(clock=clock))
        buy(ledger, "T1")
        eod_report_time = clock.now + timedelta(hours=2)

        clock.advance(days=1)  # Tuesday morning: Monday's late trade shows up
        buy(ledger, "LATE", qty=25)

        self.assertEqual(ledger.position("ACME", "AAPL", MON), 125)
        self.assertEqual(ledger.position("ACME", "AAPL", MON, known_at=eod_report_time), 100)
        self.assertEqual(ledger.position("ACME", "AAPL", MON, known_at=1), 100)


class PersistenceTest(unittest.TestCase):
    def test_replay_from_jsonl_rebuilds_identical_state(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "events.jsonl"
            ledger = Ledger(EventStore(path))
            buy(ledger, "T1", price="10.125")
            ledger.correct_trade("T1", "T1-R1", "qty", quantity=90)
            ledger.settle_trade("T1-R1", TUE)
            ledger.apply_split("AAPL", 3, WED)

            replayed = Ledger(EventStore(path))
            for basis in Basis:
                self.assertEqual(replayed.positions(THU, basis), ledger.positions(THU, basis))
            self.assertEqual(replayed.position("ACME", "AAPL", THU, Basis.SETTLED), 270)
            self.assertEqual(replayed.position("ACME", "USD", THU), Decimal("-911.250"))


if __name__ == "__main__":
    unittest.main()
