"""Offline bank expiry regression for both products; no real bank calls."""
import os,sqlite3,tempfile
from contextlib import contextmanager
from unittest.mock import patch
from flask import Flask
from miniapp_direct_checkout import register_miniapp_checkout
from web_product_access import ensure_schema

with tempfile.TemporaryDirectory() as temp:
    @contextmanager
    def db():
        c=sqlite3.connect(temp+'/test.db');c.row_factory=sqlite3.Row
        try:yield c;c.commit()
        except Exception:c.rollback();raise
        finally:c.close()
    def one(q,args=()):
        with db() as c:return c.execute(q,args).fetchone()
    with db() as c:
        c.executescript("""CREATE TABLE users(id INTEGER PRIMARY KEY,tg_id INTEGER,is_banned INTEGER);
        INSERT INTO users VALUES(1,101,0);
        CREATE TABLE billing_web_orders(order_id TEXT PRIMARY KEY,browser_nonce TEXT UNIQUE,product_key TEXT,
          amount_kopecks INTEGER,currency_code TEXT,method TEXT,status TEXT,checkout_url TEXT,
          provider_payment_id TEXT,provider_order_ext_id TEXT,created_at TEXT,updated_at TEXT,paid_at TEXT);
        """)
    ensure_schema(db)
    reserves=[];closed=[];orders={}
    def reserve(buyer,target,price):
        iid=100+len(reserves);reserves.append(iid);return 'reserved',{'id':iid}
    def fake_create(oid,sku,amount,base,email):
        ext='sovpali-order-'+oid;pid='bank-'+oid
        url='https://checkout.ozon.ru/payment/'+oid
        orders[ext]={'extId':ext,'id':pid,'status':'STATUS_PENDING',
                     'amount':{'currencyCode':'643','value':str(amount)},
                     'remainingAmount':{'currencyCode':'643','value':str(amount)},'url':url}
        return url,pid,ext
    def fake_post(path,payload):
        assert path=='/v1/getOrderDetails'
        return {'item':dict(orders[payload['extId']])}
    ns={'db':db,'one':one,'TOKEN':'offline','profile':lambda uid:{'user_id':uid},
        'web_contact_live':lambda:True,'web_premium_live':lambda:True,
        'web_premium_active':lambda uid:False,'web_contact_credit_available':lambda uid:False,
        'mp_candidates':lambda uid,n:[(90,{'user_id':2})],'cr_between':lambda *a:None,
        'ip_reserve_intro':reserve,'ip_close':lambda iid:closed.append(iid)}
    app=Flask(__name__);app.secret_key='offline'
    register_miniapp_checkout(app,ns);client=app.test_client()
    def prepare(sku,intent):
        r=client.post('/s/app/api/checkout/prepare',json={'email':'test@example.ru',
            'sku':sku,'intent':intent,'candidate_id':2 if sku=='contact' else None})
        assert r.status_code==200,r.json;return r.json['ticket']
    def launch(t):return client.post('/billing/ozon/launch/'+t,json={})
    def status(t):return client.post('/s/app/api/checkout/status',json={'ticket':t}).json
    with patch.dict(os.environ,{'WEBHOOK_BASE_URL':'https://digital-skill.ru','PUBLIC_URL':'https://digital-skill.ru'}),\
         patch('miniapp_direct_checkout.validate_init_data',return_value=101),\
         patch('miniapp_direct_checkout._sales_ready',return_value=True),\
         patch('miniapp_direct_checkout._create_fiscal',side_effect=fake_create),\
         patch('ozon_web_checkout._ready',return_value=True),\
         patch('ozon_web_checkout._post',side_effect=fake_post),\
         patch('pair_cabinet.history_ids',return_value=[]),patch('pair_cabinet.can_open',return_value=True):
        old=prepare('premium','premium_expired_001')
        first=launch(old);assert first.status_code==200,first.json
        k=list(orders)[0];orders[k]['status']='STATUS_EXPIRED'
        old_state=status(old)
        assert old_state['status']=='expired' and old_state['payment_url'] is None,old_state
        assert status(old)['status']=='expired'
        assert launch(old).status_code==409 and len(orders)==1
        fresh=prepare('premium','premium_new_000002')
        second=launch(fresh);assert second.status_code==200,second.json
        assert second.json['url']!=first.json['url'] and len(orders)==2
        assert launch(fresh).json['url']==second.json['url'] and len(orders)==2
        third=prepare('premium','premium_new_000003')
        assert launch(third).json['url']==second.json['url'] and len(orders)==2
        print('PASS expired Premium ticket stops looping; a fresh ticket opens a new bank URL; repeated launch reuses active order')
        current=list(orders)[1];orders[current]['status']='STATUS_EXPIRED'
        orders[current]['remainingAmount']['value']='60000'
        doubtful=prepare('premium','premium_unclear_004')
        assert launch(doubtful).status_code==503 and len(orders)==2
        assert one("SELECT status FROM billing_web_orders WHERE provider_order_ext_id=?",(current,))['status']=='pending'
        print('PASS uncertain/partial remaining amount cannot create a replacement order')
        orders[current]['status']='STATUS_PAID';orders[current]['remainingAmount']['value']='0'
        assert launch(doubtful).status_code==409 and len(orders)==2
        assert launch(prepare('premium','premium_paid_guard_05')).status_code==409 and len(orders)==2
        print('PASS bank-confirmed payment cannot be replaced by another checkout, even before access is granted')
        oldc=prepare('contact','contact_expired_001');assert launch(oldc).status_code==200
        with db() as c:c.execute('DELETE FROM billing_checkout_ticket_orders WHERE token=?',(oldc,))
        k=list(orders)[2];orders[k]['status']='STATUS_EXPIRED'
        newc=prepare('contact','contact_new_000002');r=launch(newc)
        assert r.status_code==200,r.json
        assert len(orders)==4 and reserves==[100,101] and 100 in closed
        assert status(newc)['payment_url']==r.json['url']
        print('PASS legacy unmapped expired unpaid contact releases its old reservation and gets a fresh bank URL')
        invalid=client.post('/s/app/api/checkout/status',json={'ticket':'a'*32})
        assert invalid.status_code==404 and invalid.json['status']=='ticket_expired'
        print('PASS stale browser ticket returns recoverable status without bank details')
