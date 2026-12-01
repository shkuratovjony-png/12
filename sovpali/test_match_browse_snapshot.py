"""Offline deterministic shortlist regression with ordinary test records."""
import sqlite3
from contextlib import contextmanager
from datetime import datetime,timezone
from match_browse_snapshot import shortlist
from natal_compat import wrap
c=sqlite3.connect(':memory:');c.row_factory=sqlite3.Row
c.executescript("""
CREATE TABLE users(id INTEGER PRIMARY KEY,tg_id INTEGER,username TEXT,is_banned INTEGER);
CREATE TABLE profiles(user_id INTEGER PRIMARY KEY,gender TEXT,goal TEXT,birth_date TEXT,birth_place TEXT);
CREATE TABLE match_pair_directions(pair_low INTEGER,pair_high INTEGER,recipient_user_id INTEGER);
CREATE TABLE intro_orders(id INTEGER PRIMARY KEY,pair_low INTEGER,pair_high INTEGER,buyer_user_id INTEGER,target_user_id INTEGER,status TEXT,reservation_expires_at TEXT,response_expires_at TEXT);
CREATE TABLE communication_requests(id INTEGER PRIMARY KEY,pair_low INTEGER,pair_high INTEGER,requester_user_id INTEGER,target_user_id INTEGER,status TEXT,created_at TEXT);
CREATE TABLE match_offers(id INTEGER PRIMARY KEY,pair_low INTEGER,pair_high INTEGER,recipient_user_id INTEGER,status TEXT,offered_at TEXT);
CREATE TABLE pair_direction_locks(pair_low INTEGER,pair_high INTEGER,owner_user_id INTEGER,expires_at TEXT);
CREATE TABLE natal_profile_data(user_id INTEGER PRIMARY KEY,birth_time TEXT,lifestyle TEXT,relationship_style TEXT,family_plan TEXT);
""")
base='2026-12-01T08:00:00'
for uid in range(1,12):
 c.execute('INSERT INTO users VALUES(?,?,?,?)',(uid,uid,'synthetic',int(uid==10)))
 c.execute('INSERT INTO profiles VALUES(?,?,?,?,?)',(uid,'Мужчина' if uid in (1,11) else 'Женщина','Общая' if uid!=9 else 'Другая','01.01.1990','Москва'))
# Regular persisted states: reverse assigned, own-direction assigned, pending
# elsewhere, active unexpired lock, older expired lock, old historical offer.
c.execute('INSERT INTO match_pair_directions VALUES(1,2,2)')
c.execute('INSERT INTO match_pair_directions VALUES(1,3,1)')
c.execute("INSERT INTO intro_orders VALUES(1,4,11,11,4,'awaiting_response',NULL,'2026-12-02T09:00:00')")
c.execute("INSERT INTO communication_requests VALUES(1,5,11,11,5,'pending',?)",(base,))
c.execute("INSERT INTO pair_direction_locks VALUES(1,6,6,'2026-12-02T00:00:00')")
c.execute("INSERT INTO pair_direction_locks VALUES(1,7,7,'2026-11-30T00:00:00')")
c.execute("INSERT INTO match_offers VALUES(1,1,8,1,'closed',?)",(base,))
c.execute("INSERT INTO natal_profile_data VALUES(1,NULL,'calm',NULL,NULL)")
c.execute("INSERT INTO natal_profile_data VALUES(7,NULL,'calm',NULL,NULL)")
c.commit()
@contextmanager
def db():yield c
class Engine:
 def now(self):return datetime(2026,12,1,8,tzinfo=timezone.utc)
 def naive_iso(self,d):return d.astimezone(timezone.utc).replace(tzinfo=None).isoformat(timespec='seconds')
 def init_db(self):pass
ns={'db':db,'USE_POSTGRES':False,'MATCH_PUSH_ENGINE':Engine(),'sm_iso':lambda:base,
    'XM_ACTIVE':('offered','interested','accepted'),
    'eligible':lambda a,b:a['gender']!=b['gender'],'score':lambda a,b:80,
    'reasons':lambda *_:[]}
calls=[]
def one(sql,params):
 calls.append(sql)
 return c.execute(sql,params).fetchone()
ns['one']=one
calc,*_=wrap(ns);ns['score']=calc
viewer=c.execute('SELECT * FROM profiles WHERE user_id=1').fetchone()
assert [x[1]['user_id'] for x in shortlist(ns,1,viewer,set(),9)]==[7,3,8,9], "rank, direction, busy, expired lock, bans, goals"
assert calls==[], "natal extras must be preloaded, not fetched per candidate"
assert [x[1]['user_id'] for x in shortlist(ns,1,viewer,{7},9)]==[3,8,9]
assert calc(viewer,c.execute('SELECT * FROM profiles WHERE user_id=7').fetchone())==82 and len(calls)==2,"context must reset after shortlist"
print('PASS batch shortlist: normal direction states, pending targets, expiration, same-goal priority, bans, deterministic rank, scoped natal preload')
