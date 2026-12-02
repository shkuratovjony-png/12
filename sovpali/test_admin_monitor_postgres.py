"""Isolated PostgreSQL integration checks. No Telegram network requests."""
import os
from contextlib import contextmanager
from datetime import datetime,timezone
from zoneinfo import ZoneInfo
import psycopg
from psycopg.rows import dict_row
import admin_monitor as a

@contextmanager
def db():
    with psycopg.connect(os.environ["OWNER_TEST_DATABASE"],row_factory=dict_row) as raw:
        class Conn:
            def execute(self,q,p=()):return raw.execute(q.replace("?","%s"),p)
        yield Conn()
with db() as c:
    c.execute("CREATE TABLE users(id BIGINT PRIMARY KEY,first_name TEXT,created_at TEXT)")
    c.execute("CREATE TABLE profiles(user_id BIGINT PRIMARY KEY,name TEXT,gender TEXT,city TEXT,birth_date TEXT,completed_at TEXT)")
    c.execute("CREATE TABLE billing_web_orders(order_id TEXT PRIMARY KEY,product_key TEXT,amount_kopecks INTEGER,currency_code TEXT,status TEXT,created_at TEXT,paid_at TEXT)")
    c.execute("INSERT INTO users VALUES(1,'Старый','2026-11-01T00:00:00')")
a.install(db)
a.install(db)
assert a.claim(db) is None
with db() as c:
    c.execute("INSERT INTO users VALUES(2,'Тест','2026-12-02T01:00:00')")
    c.execute("INSERT INTO profiles VALUES(2,'Алекс','Мужчина','Владивосток','02.12.1990','2026-12-02T01:02:00')")
    c.execute("UPDATE profiles SET city='Артём' WHERE user_id=2")
    c.execute("INSERT INTO billing_web_orders VALUES('premium-test','premium',120000,'643','initiating','2026-12-02T01:03:00+00:00',NULL)")
    c.execute("UPDATE billing_web_orders SET status='pending' WHERE order_id='premium-test'")
    c.execute("UPDATE billing_web_orders SET status='paid',paid_at='2026-12-02T01:04:00+00:00' WHERE order_id='premium-test'")
    c.execute("UPDATE billing_web_orders SET status='paid' WHERE order_id='premium-test'")
    c.execute("INSERT INTO billing_web_orders VALUES('test-only','test100',10000,'643','paid','2026-12-02T01:05:00+00:00','2026-12-02T01:05:00+00:00')")
try:
    with db() as c:
        c.execute("INSERT INTO users VALUES(3,'Rollback','2026-12-02T01:00:00')")
        raise RuntimeError("rollback")
except RuntimeError:pass
first=a.claim(db)
assert first["kind"]=="user"
a.defer(db,first)
seen=[]
for i in range(3):
    row=a.claim(db)
    assert row
    text=a.text_for(db,row,ZoneInfo("Asia/Vladivostok"))
    assert text
    seen.append(row["kind"])
    if row["kind"]=="profile":assert "Артём" in text and "02.12.1990" not in text
    if row["kind"]=="paid":assert "1 200 ₽" in text
    a.delivered(db,row["seq"])
assert seen==["profile","order","paid"],seen
with db() as c:
    c.execute("UPDATE sovpali_owner_outbox SET next_at=clock_timestamp() WHERE seq=?",(first["seq"],))
retry=a.claim(db)
assert retry["seq"]==first["seq"] and retry["attempts"]==2
a.delivered(db,retry["seq"])
a.install(db)
assert a.claim(db) is None
tz=ZoneInfo("Asia/Vladivostok")
total=a.stats(db,tz)
today=a.stats(db,tz,True,datetime(2026,12,2,3,tzinfo=timezone.utc))
assert total=={"users":2,"profiles":1,"orders":1,"pending":0,"paid":1,"revenue":120000,"failed":0},total
assert today==dict(total,users=1),today
assert "1 200 ₽" in a.report(today,True)
def update(chat,sender,kind="private"):
    return {"message":{"chat":{"id":chat,"type":kind},"from":{"id":sender},"text":"/stats"}}
assert a.owner_message(update(100,100),100)
assert a.owner_message(update(101,101),100) is None
assert a.owner_message(update(100,101),100) is None
assert a.owner_message(update(100,100,"group"),100) is None
assert a.owner_message(update(101,101),0)
print("OWNER_OUTBOX_POSTGRES_TEST_OK")
print("OWNER_ACCESS_AND_STATS_TEST_OK")
