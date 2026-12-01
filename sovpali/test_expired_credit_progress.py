"""The bounded expired-intro queue progresses past previously issued credits.

This is an entirely local SQLite ledger fixture: no Telegram or payment provider.
"""
import sqlite3
import tempfile
from contextlib import contextmanager
from pathlib import Path

from web_intro_fulfillment import grant_expired_credits
from web_product_access import bind_order, credit_intro, ensure_schema, redeem_intro_credit


with tempfile.TemporaryDirectory() as temp:
    path = Path(temp) / "credits.sqlite"

    @contextmanager
    def db():
        c = sqlite3.connect(path)
        c.row_factory = sqlite3.Row
        try:
            yield c
            c.commit()
        except BaseException:
            c.rollback()
            raise
        finally:
            c.close()

    with db() as c:
        c.executescript("""
            CREATE TABLE billing_web_orders (
                order_id TEXT PRIMARY KEY, product_key TEXT, amount_kopecks INTEGER,
                currency_code TEXT, status TEXT);
            CREATE TABLE intro_orders (
                id INTEGER PRIMARY KEY, buyer_user_id INTEGER, target_user_id INTEGER,
                status TEXT, credit_reissued INTEGER);
        """)
    ensure_schema(db)

    def expired_order(i, *, product="contact", amount=10000, currency="643",
                      bank_state="paid", intro_state="expired", reissued=1,
                      binding_state="delivered"):
        oid = f"synthetic-order-{i:04d}"
        with db() as c:
            c.execute("INSERT INTO billing_web_orders VALUES (?,?,?,?,?)",
                      (oid, product, amount, currency, bank_state))
            c.execute("INSERT INTO intro_orders VALUES (?,?,?,?,?)",
                      (i, i, i + 1000, intro_state, reissued))
        bind_order(db, oid, i, "contact", target_id=i + 1000, linked_intro_id=i)
        with db() as c:
            c.execute("UPDATE web_purchase_bindings SET binding_status=? WHERE billing_order_id=?",
                      (binding_state, oid))
        return oid

    # Already-processed rows exceed the batch capacity. Their vouchers may
    # remain available or already have been consumed by a successful repeat.
    old = [expired_order(i) for i in range(1, 41)]
    for oid in old:
        assert credit_intro(db, oid)
    with db() as c:
        c.execute("INSERT INTO intro_orders VALUES (5001,1,9001,'accepted',0)")
        c.execute("INSERT INTO intro_orders VALUES (5002,2,9002,'expired',0)")
    assert redeem_intro_credit(db, 1, "web-credit-5001") == old[0]
    # Set a previously redeemed voucher whose repeat expired; the existing
    # reconciler is responsible for restoring it, not the new selection.
    with db() as c:
        c.execute("UPDATE web_intro_credits SET redeemed_for_order='web-credit-5002',"
                  "redeemed_at='2026-12-01T00:00:00+00:00' WHERE source_order_id=?", (old[1],))

    # Fresh work spans more than two full batches. Order by intro id makes
    # progress deterministic, without treating historic grants as queue work.
    fresh = [expired_order(i) for i in range(41, 108)]
    not_eligible = [
        expired_order(108, product="premium"),
        expired_order(109, amount=120000),
        expired_order(110, currency="840"),
        expired_order(111, bank_state="pending"),
        expired_order(112, intro_state="accepted"),
        expired_order(113, reissued=0),
        expired_order(114, binding_state="retry"),
    ]

    def credits():
        with db() as c:
            return {r["source_order_id"]: dict(r) for r in c.execute(
                "SELECT * FROM web_intro_credits").fetchall()}

    initial = credits()
    ns = {"db": db}
    processed = []
    for expected, cumulative in ((30, 30), (30, 60), (7, 67), (0, 67)):
        processed.append(grant_expired_credits(ns))
        assert processed[-1] == expected, processed
        actual = credits()
        assert set(actual) == set(old + fresh[:cumulative]), actual.keys()
        assert not any(oid in actual for oid in not_eligible)

    final = credits()
    # The already-consumed entitlement stays consumed, and the expired free
    # repeat restores only its original voucher. Other historic rows unchanged.
    assert final[old[0]] == initial[old[0]]
    assert final[old[1]]["redeemed_for_order"] is None
    assert final[old[1]]["redeemed_at"] is None
    assert final[old[1]]["credited_at"] == initial[old[1]]["credited_at"]
    assert all(final[oid] == initial[oid] for oid in old[2:])
    assert all(final[oid]["buyer_user_id"] == i and final[oid]["redeemed_for_order"] is None
               for i, oid in enumerate(fresh, start=41))

print("[test] expired-credit progress: 40 credited, 67 fresh; batches 30/30/7/0; "
      "ineligible rows ignored; consumed/rolling credits preserved PASS", flush=True)
