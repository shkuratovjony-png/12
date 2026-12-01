"""Offline regression of bounded matching rotation and candidate keyset paging.

Default is disposable local SQLite. Optional PostgreSQL uses only an explicitly
named audit database on a local Unix socket. No app import, Telegram or payment.
"""
import asyncio
import os
import sqlite3
import uuid
from contextlib import contextmanager
from datetime import datetime,timezone
from pathlib import Path
from tempfile import TemporaryDirectory
from match_push_engine import MatchPushEngine
from match_localtime import infer_zone,local_now


class Fixture:
    def __init__(self,path):
        pg=os.environ.get("SOVPALI_MATCHING_TEST_PG_SOCKET")
        self.pg=bool(pg)
        if self.pg:
            # This optional backend cannot select an arbitrary server/database.
            if not pg.startswith("/tmp/sovpali-audit.") or not Path(pg).is_dir():
                raise RuntimeError("Local isolated audit socket required")
            import psycopg
            from psycopg import sql
            from psycopg.rows import dict_row
            self.connection=psycopg.connect(host=pg,port=55448,user="admin",
                dbname="sovpali_matching_remediation",row_factory=dict_row)
            self.pg_schema="match_rotation_"+uuid.uuid4().hex
            self.connection.execute(sql.SQL("CREATE SCHEMA {}").format(sql.Identifier(self.pg_schema)))
            self.connection.execute(sql.SQL("SET search_path TO {}").format(sql.Identifier(self.pg_schema)))
        else:
            self.connection=sqlite3.connect(path)
            self.connection.row_factory=sqlite3.Row
        self.executescript("""
          CREATE TABLE users(id BIGINT PRIMARY KEY,tg_id BIGINT NOT NULL,is_banned INT NOT NULL);
          CREATE TABLE profiles(user_id BIGINT PRIMARY KEY,name TEXT,gender TEXT,city TEXT,
             goal TEXT,priority TEXT,birth_date TEXT,photo_file_id TEXT,completed_at TEXT);
          CREATE TABLE match_offers(recipient_user_id BIGINT,pair_low BIGINT,pair_high BIGINT,
             offered_at TEXT,status TEXT);
          CREATE TABLE audit_events(id BIGINT PRIMARY KEY,user_id BIGINT,event_type TEXT,payload TEXT);
          CREATE TABLE lifecycle_prefs(user_id BIGINT,promo_enabled INT);
          CREATE TABLE lifecycle_sends(user_id BIGINT,created_at TEXT);
          CREATE TABLE intro_orders(id BIGINT PRIMARY KEY,target_user_id BIGINT,status TEXT,
             reservation_expires_at TEXT,response_expires_at TEXT);
          CREATE TABLE communication_requests(target_user_id BIGINT,status TEXT,created_at TEXT);
          CREATE TABLE pair_read_followups(viewer_user_id BIGINT,status TEXT,sent_at TEXT);
          """)
        self.connection.commit()
        self.ns=dict(db=self.db,one=self.one,many=self.many,execute=self.write,
          profile=lambda uid:self.one("SELECT * FROM profiles WHERE user_id=?",(uid,)),
          user=lambda uid:self.one("SELECT * FROM users WHERE id=?",(uid,)),
          eligible=lambda a,b:a["gender"]!=b["gender"],score=lambda a,b:92,
          sm_int=lambda k,d:d,USE_POSTGRES=self.pg)

    def execute(self,sql,args=()):
        return self.connection.execute(sql.replace("?","%s") if self.pg else sql,args)

    def executescript(self,sql):
        for stmt in sql.split(';'):
            if stmt.strip():self.execute(stmt)

    @contextmanager
    def db(self):
        try:
            yield self
            self.connection.commit()
        except Exception:
            self.connection.rollback()
            raise

    def one(self,sql,args=()):
        with self.db(): return self.execute(sql,args).fetchone()

    def many(self,sql,args=()):
        with self.db(): return self.execute(sql,args).fetchall()

    def write(self,sql,args=()):
        with self.db():self.execute(sql,args)

    def close(self):
        if self.pg:
            from psycopg import sql
            self.connection.execute(sql.SQL("DROP SCHEMA {} CASCADE").format(sql.Identifier(self.pg_schema)))
            self.connection.commit()
        self.connection.close()

    def seed(self,n):
        # Only disposable test fixtures. Reuse the schema, not its state.
        with self.db():
            self.execute("DELETE FROM profiles")
            self.execute("DELETE FROM users")
            self.execute("DELETE FROM match_pair_directions")
            self.execute("DELETE FROM match_push_views")
            self.execute("DELETE FROM match_pushes")
            self.execute("UPDATE match_scan_progress SET last_user_id=0 WHERE name='recipient'")
            cur=self.connection.cursor()
            try:
                a="INSERT INTO users VALUES(?,?,?)"; b="INSERT INTO profiles VALUES(?,?,?,?,?,?,?,?,?)"
                if self.pg:a=a.replace('?','%s');b=b.replace('?','%s')
                cur.executemany(a,((i,100000+i,int(i==n)) for i in range(1,n+1)))
                cur.executemany(b,((i,"Synthetic","Мужчина","Москва","Серьёзные отношения","Семья",
                    "01.01.1990",None,"2026-11-01") for i in range(1,n+1)))
            finally:
                cur.close()


with TemporaryDirectory() as tmp:
    fixture=Fixture(str(Path(tmp)/"local.sqlite"))
    engine=MatchPushEngine(fixture.ns)
    engine.init_db()
    # Bounded pages, inclusive coverage, deterministic wrap and durable resume.
    for n in (100,1000,10000):
        fixture.seed(n)
        checked=[]
        def task(uid):
            checked.append(uid)
            return None   # no sends: verify exactly the set visited
        engine=MatchPushEngine(fixture.ns);engine.desired_slot=task
        first,_=asyncio.run(engine.run_maintenance_batch(None,7))
        assert first==7 and checked==list(range(1,8))
        # A new engine instance has no local cursor; the database retains it.
        engine=MatchPushEngine(fixture.ns);engine.desired_slot=task
        while len(checked)<n-1:
            processed,sent=asyncio.run(engine.run_maintenance_batch(None,300))
            assert 0<processed<=300 and not sent
        assert checked==list(range(1,n)),(n,len(checked))
        first_page=engine.maintenance_page(2)
        assert first_page[0]==0 and [x["user_id"] for x in first_page[1]]==[1,2]
        print(f"[test] rotation n={n} visited={n-1} excluded_ban=1 resume+wrap PASS")

    fixture.seed(100)
    one=MatchPushEngine(fixture.ns);other=MatchPushEngine(fixture.ns)
    assert one.maintenance_page(4)[0]==0 and other.maintenance_page(4)[0]==0
    assert one._scan_checkpoint(0,1) and not other._scan_checkpoint(0,2)
    assert other.maintenance_page(4)[0]==1
    checked=[]
    def transient(uid):
        checked.append(uid)
        if uid==2:raise RuntimeError("Synthetic temporary issue")
        return None
    other.desired_slot=transient
    assert asyncio.run(other.run_maintenance_batch(None,4))==(4,0)
    assert checked==[2,3,4,5] and other.maintenance_page(4)[0]==5
    print("[test] stale checkpoint rejected, individual failure does not stall page PASS")

    fixture.seed(1000)
    # Many newer unsuitable profiles; old compatible profiles must not be hidden.
    fixture.write("UPDATE profiles SET gender='Женщина' WHERE user_id IN (2,3)")
    fixture.write("UPDATE profiles SET birth_date='04.01.1990' WHERE user_id=3")
    engine=MatchPushEngine(fixture.ns)
    assert [c["user_id"] for _,c in engine.candidates(1,limit=4)]==[3,2]
    # Test continuation across pages containing post-query exclusions (busy).
    fixture.write("UPDATE profiles SET gender='Женщина' WHERE user_id BETWEEN 50 AND 100")
    fixture.write("UPDATE profiles SET gender='Женщина' WHERE user_id=1000") # banned
    fixture.write("UPDATE profiles SET gender='Женщина',goal='Пока присматриваюсь' WHERE user_id=999")
    engine.target_in_active_request=lambda uid:50<=uid<=100
    assert [c["user_id"] for _,c in engine.candidates(1,limit=4)]==[3,2]
    assert not engine.candidates(1,only_candidate=1000)
    assert not engine.candidates(1,only_candidate=999)
    fixture.write("INSERT INTO match_pair_directions VALUES(1,3,1,3,'sent','2026-11-01','2026-11-01')")
    assert [c["user_id"] for _,c in engine.candidates(1,limit=4)]==[2]
    assert not engine.candidates(3,only_candidate=1)
    print("[test] candidate keyset: old eligible, paged busy rows, stable ties, ban, goal, reverse directions PASS")

    # Registration scans past first page without selecting an ineligible person.
    fixture.seed(600)
    fixture.write("UPDATE profiles SET gender='Женщина' WHERE user_id=2")
    engine=MatchPushEngine(fixture.ns)
    seen=[]
    async def fake_suggest(bot,uid,only_candidate=None):
        seen.append((uid,only_candidate))
        return uid==599
    engine.suggest=fake_suggest
    asyncio.run(engine.new_profile(None,2))
    assert (599,2) in seen and seen[-1]==(2,None) and (600,2) not in seen
    print("[test] registration continues past oldest page; banned recipient excluded PASS")
    fixture.close()

for city,zone,hours in (
    ("Уфа","Asia/Yekaterinburg",5),("Пермь","Asia/Yekaterinburg",5),
    ("Ижевск","Europe/Samara",4),("Астрахань","Europe/Astrakhan",4),
    ("Саратов","Europe/Saratov",4),("Оренбург","Asia/Yekaterinburg",5),
    ("Волгоград","Europe/Volgograd",3),("Томск","Asia/Tomsk",7),
    ("Ульяновск","Europe/Ulyanovsk",4),("Владивосток","Asia/Vladivostok",10),
):
    assert infer_zone(city)==(zone,True),(city,infer_zone(city))
    assert local_now(city,now_utc=datetime(2026,11,3,tzinfo=timezone.utc))[0].hour==hours
print("[test] city timezone mapping 10 cities PASS")
