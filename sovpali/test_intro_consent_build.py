"""Business lifecycle regression, offline synthetic SQLite or isolated PostgreSQL."""
from contextlib import contextmanager
from datetime import datetime,timedelta,timezone
from pathlib import Path
from tempfile import TemporaryDirectory
import os,sqlite3
import intro_consent as svc
from web_product_access import ensure_schema,bind_order,grant_premium,redeem_intro_credit

BASE=datetime(2026,12,2,8,0,tzinfo=timezone.utc)
sock=os.getenv('SOVPALI_CONSENT_TEST_SOCKET')
pg=bool(sock)
if pg:
    assert sock.startswith('/tmp/sovpali-audit.') and Path(sock).is_dir()
    import psycopg
    from psycopg.rows import dict_row
    import uuid
    schema='consent_'+uuid.uuid4().hex
    with psycopg.connect(dbname='sovpali_consent_tests',user='admin',host=sock,port=55448) as c:
        c.execute('CREATE SCHEMA '+schema)

with TemporaryDirectory() as temp:
    @contextmanager
    def db():
        if pg:
            raw=psycopg.connect(dbname='sovpali_consent_tests',user='admin',host=sock,port=55448,row_factory=dict_row,options='-c search_path='+schema)
            class Conn:
                def execute(self,q,args=()):return raw.execute(q.replace('?','%s'),args)
                def executescript(self,sql):
                    for stmt in sql.split(';'):
                        if stmt.strip():raw.execute(stmt)
            c=Conn()
        else:
            raw=sqlite3.connect(temp+'/test.db',timeout=20);raw.row_factory=sqlite3.Row;c=raw
        try:
            yield c
            raw.commit()
        except Exception:
            raw.rollback();raise
        finally:raw.close()
    ns={'db':db,'USE_POSTGRES':pg}
    def exec(q,args=()):
        with db() as c:return c.execute(q,args)
    def one(q,args=()):
        with db() as c:return c.execute(q,args).fetchone()
    pk='BIGSERIAL PRIMARY KEY' if pg else 'INTEGER PRIMARY KEY AUTOINCREMENT'
    with db() as c:
        c.executescript(f"""CREATE TABLE users(id INT PRIMARY KEY,is_banned INT DEFAULT 0);
         CREATE TABLE profiles(user_id INT PRIMARY KEY);
         CREATE TABLE communication_requests(id {pk},pair_low INT,pair_high INT,requester_user_id INT,target_user_id INT,
         score INT,status TEXT,created_at TEXT,responded_at TEXT,UNIQUE(pair_low,pair_high));
         CREATE TABLE communication_request_deliveries(request_id BIGINT PRIMARY KEY,sent_at TEXT);
         CREATE TABLE intro_orders(id INT PRIMARY KEY,pair_low INT,pair_high INT,buyer_user_id INT,target_user_id INT,
         status TEXT,reservation_expires_at TEXT,response_expires_at TEXT,responded_at TEXT,closed_at TEXT,credit_reissued INT,created_at TEXT);
         CREATE TABLE intro_participant_locks(order_id INT,expires_at TEXT);
         CREATE TABLE match_offers(recipient_user_id INT,subject_user_id INT,status TEXT);
         CREATE TABLE billing_web_orders(order_id TEXT PRIMARY KEY,product_key TEXT,amount_kopecks INT,currency_code TEXT,status TEXT);
        """)
        for i in range(1,30):
            c.execute("INSERT INTO users(id) VALUES(?)",(i,));c.execute("INSERT INTO profiles VALUES(?)",(i,))
    ensure_schema(db);svc.ensure_schema(db)
    def reserve(i,b,t):
        lo,hi=sorted((b,t))
        exec("INSERT INTO intro_orders VALUES(?,?,?,?,?,'reserved',?,NULL,NULL,NULL,0,?)",(i,lo,hi,b,t,svc.stamp(BASE+timedelta(hours=1)),svc.stamp(BASE)))
        exec("INSERT INTO intro_participant_locks VALUES(?,?)",(i,svc.stamp(BASE+timedelta(hours=1))))
    def bank(order,b,t=None,i=None,sku='contact'):
        exec("INSERT INTO billing_web_orders VALUES(?,?,?,'643','paid')",(order,sku,10000 if sku=='contact' else 120000))
        bind_order(db,order,b,sku,t,i)
    def open_request(i,b,t,expected_kind):
        state,rid=svc.prepare(ns,b,t,90,BASE)
        assert state=='send',(state,rid)
        assert not svc.contact_allowed(ns,b,t)
        assert svc.delivery(ns,rid,True,BASE+timedelta(minutes=1))
        assert svc.prepare(ns,b,t,90,BASE+timedelta(minutes=2))==('pending',rid)
        assert svc.pair_state(ns,t,b,BASE+timedelta(minutes=2))==('incoming',rid)
        assert one('SELECT right_kind FROM intro_consent_authorizations WHERE request_id=?',(rid,))['right_kind']==expected_kind
        return rid
    reserve(1,1,2);bank('paid-a',1,2,1)
    rid=open_request(1,1,2,'paid')
    assert svc.decide(ns,rid,2,'accept',BASE+timedelta(minutes=2))==('accepted',1)
    assert svc.contact_allowed(ns,1,2,rid) and not svc.contact_allowed(ns,2,1,rid)
    ns['user']=lambda uid:{'username':None,'tg_id':1000+uid,'is_banned':0}
    assert svc.contact_url(ns,1,2,rid)=='tg://user?id=1002'
    assert svc.contact_url(ns,2,1,rid) is None
    assert svc.decide(ns,rid,2,'accept',BASE+timedelta(minutes=3))[0]=='already_resolved'
    assert svc.close(ns,rid,2,BASE+timedelta(minutes=3))
    assert not svc.contact_allowed(ns,1,2,rid)
    assert svc.close(ns,rid,1,BASE+timedelta(minutes=4))
    assert one('SELECT COUNT(*) n FROM intro_participant_locks WHERE order_id=1')['n']==0
    print('PASS paid right, one delivery/decision, initiator-only contact and ending')
    reserve(2,3,4);bank('paid-b',3,4,2);rid=open_request(2,3,4,'paid')
    assert svc.decide(ns,rid,4,'decline',BASE+timedelta(minutes=2))==('declined',3)
    assert not svc.contact_allowed(ns,3,4)
    reserve(3,3,5)
    assert redeem_intro_credit(db,3,'web-credit-3',BASE)=='paid-b'
    rid=open_request(3,3,5,'credit')
    svc.cleanup(ns,BASE+timedelta(hours=25))
    row=one("SELECT redeemed_for_order FROM web_intro_credits WHERE source_order_id='paid-b'")
    assert row['redeemed_for_order'] is None
    assert one("SELECT status FROM intro_orders WHERE id=3")['status']=='expired'
    reserve(4,3,6);assert redeem_intro_credit(db,3,'web-credit-4',BASE)=='paid-b'
    rid=open_request(4,3,6,'credit')
    assert svc.decide(ns,rid,6,'accept',BASE+timedelta(minutes=2))==('accepted',3)
    assert one("SELECT redeemed_for_order FROM web_intro_credits WHERE source_order_id='paid-b'")['redeemed_for_order']=='web-credit-4'
    print('PASS decline, one reusable paid credit, silence expiry, then consent consumes it')
    reserve(5,7,8);bank('premium-a',7,sku='premium');assert grant_premium(db,'premium-a',BASE)
    rid=open_request(5,7,8,'premium')
    assert svc.decide(ns,rid,8,'accept',BASE+timedelta(minutes=2))==('accepted',7)
    assert svc.contact_allowed(ns,7,8,rid)
    for i,t in ((15,15),(16,16)):
        reserve(i,7,t);r=open_request(i,7,t,'premium')
        assert svc.decide(ns,r,t,'decline',BASE+timedelta(minutes=2))==('declined',7)
    reserve(17,7,17)
    assert svc.prepare(ns,7,17,90,BASE)==('daily_cap',None)
    print('PASS Premium limited to three authorized introductions per day')
    reserve(6,9,10)
    exec("INSERT INTO web_intro_credits(source_order_id,buyer_user_id,credited_at) VALUES('friend-invite-9-1',9,?)",(svc.stamp(BASE),))
    assert redeem_intro_credit(db,9,'web-credit-6',BASE)=='friend-invite-9-1'
    rid=open_request(6,9,10,'friend')
    assert svc.decide(ns,rid,10,'accept',BASE+timedelta(minutes=2))==('accepted',9)
    assert svc.contact_allowed(ns,9,10,rid)
    print('PASS verified Premium and earned friend voucher use same consent')
    reserve(7,11,12);bank('paid-c',11,12,7)
    state,rid=svc.prepare(ns,11,12,90,BASE);assert state=='send'
    assert not svc.delivery(ns,rid,False,BASE+timedelta(minutes=1))
    assert svc.prepare(ns,11,12,90,BASE+timedelta(minutes=2))==('processing',rid)
    svc.cleanup(ns,BASE+timedelta(hours=25))
    assert one("SELECT status FROM intro_orders WHERE id=7")['status']=='expired'
    assert one("SELECT source_order_id FROM web_intro_credits WHERE buyer_user_id=11")['source_order_id']=='paid-c'
    print('PASS interrupted delivery remains uncertain, no second send, paid credit restored at expiry')
    if pg:
        reserve(8,13,14);bank('paid-d',13,14,8);rid=open_request(8,13,14,'paid')
        from concurrent.futures import ThreadPoolExecutor
        with ThreadPoolExecutor(max_workers=2) as pool:
            results=list(pool.map(lambda _:svc.decide(ns,rid,14,'accept',BASE+timedelta(minutes=2)),range(2)))
        assert sorted(r[0] for r in results)==['accepted','already_resolved']
        print('PASS PostgreSQL simultaneous normal confirmation, one accepted transition')
        # Distinct purchases for the same member in separate DB transactions.
        # Remove only the in-process test lock to model two workers.
        import web_product_access as products
        from contextlib import nullcontext
        bank('premium-concurrent-1',20,sku='premium')
        bank('premium-concurrent-2',20,sku='premium')
        old_lock=products._LOCK
        try:
            products._LOCK=nullcontext()
            with ThreadPoolExecutor(max_workers=2) as pool:
                results=list(pool.map(lambda o:grant_premium(db,o,BASE),('premium-concurrent-1','premium-concurrent-2')))
            assert all(results)
        finally:products._LOCK=old_lock
        assert svc.utc(products.premium_expires(db,20))==BASE+timedelta(days=60)
        assert grant_premium(db,'premium-concurrent-1',BASE)
        assert svc.utc(products.premium_expires(db,20))==BASE+timedelta(days=60)
        print('PASS PostgreSQL concurrent Premium purchases extend exactly 60 days, repeated grant unchanged')

if pg:
    with psycopg.connect(dbname='sovpali_consent_tests',user='admin',host=sock,port=55448) as c:
        c.execute('DROP SCHEMA '+schema+' CASCADE')
