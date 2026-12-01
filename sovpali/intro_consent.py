"""Authoritative, transaction-bound introduction entitlement and consent.

The old pair/request tables remain for UI compatibility and financial history.
Every new introduction has a durable authorization tied to both exact IDs.
No external send or payment is performed here.
"""
from datetime import datetime, timedelta, timezone

ACTIVE = ('reserved','payment_pending','paid','awaiting_response','accepted')


def utc(value=None):
    if value is None:return datetime.now(timezone.utc)
    if isinstance(value,str):value=datetime.fromisoformat(value.replace('Z','+00:00'))
    return value.replace(tzinfo=timezone.utc) if value.tzinfo is None else value.astimezone(timezone.utc)


def stamp(value=None):
    # Existing intro timestamps are stored in UTC without tz suffix.
    return utc(value).replace(tzinfo=None).isoformat(timespec='seconds')


def _past(value,now):
    try:return not value or utc(value)<=now
    except (ValueError,TypeError):return True


def ensure_schema(db):
    with db() as c:
        c.executescript("""CREATE TABLE IF NOT EXISTS intro_consent_authorizations(
            request_id BIGINT PRIMARY KEY, intro_id BIGINT NOT NULL UNIQUE,
            buyer_user_id BIGINT NOT NULL, target_user_id BIGINT NOT NULL,
            right_kind TEXT NOT NULL CHECK(right_kind IN ('paid','credit','friend','premium')),
            right_source TEXT NOT NULL, authorized_at TEXT NOT NULL,
            deadline TEXT NOT NULL, delivery_state TEXT NOT NULL DEFAULT 'sending',
            status TEXT NOT NULL DEFAULT 'pending',
            delivered_at TEXT, decided_at TEXT, closed_at TEXT);
            CREATE INDEX IF NOT EXISTS idx_intro_consent_due
              ON intro_consent_authorizations(status,deadline);
            CREATE INDEX IF NOT EXISTS idx_intro_consent_pair
              ON intro_consent_authorizations(buyer_user_id,target_user_id);
            CREATE INDEX IF NOT EXISTS idx_intro_consent_premium_day
              ON intro_consent_authorizations(buyer_user_id,right_kind,authorized_at);
        """)


def _lock(ns,c,table,column,value):
    assert table in ('intro_orders','communication_requests','intro_consent_authorizations')
    assert column in ('id','request_id','intro_id')
    suffix=' FOR UPDATE' if ns.get('USE_POSTGRES') else ''
    return c.execute(f'SELECT * FROM {table} WHERE {column}=?'+suffix,(value,)).fetchone()


def _accounts(c,buyer,target):
    rows=c.execute("""SELECT u.id,u.is_banned,p.user_id FROM users u
         JOIN profiles p ON p.user_id=u.id WHERE u.id IN (?,?)""",(buyer,target)).fetchall()
    return buyer!=target and len(rows)==2 and all(not int(r['is_banned'] or 0) for r in rows)


def _paid(c,source,buyer,sku='contact',intro=None,target=None):
    q="""SELECT b.billing_order_id FROM web_purchase_bindings b
         JOIN billing_web_orders o ON o.order_id=b.billing_order_id
         WHERE b.billing_order_id=? AND b.buyer_user_id=? AND b.sku=?
           AND o.status='paid' AND o.product_key=? AND o.currency_code='643'
           AND o.amount_kopecks=?"""
    args=[source,buyer,sku,sku,10000 if sku=='contact' else 120000]
    if intro is not None:
        q+=" AND b.linked_intro_id=? AND b.target_user_id=?";args.extend((intro,target))
    return bool(c.execute(q,tuple(args)).fetchone())


def _premium_grant(c,buyer,at,source=None):
    q="""SELECT g.billing_order_id,g.details FROM web_product_grants g
         JOIN web_purchase_bindings b ON b.billing_order_id=g.billing_order_id
         JOIN billing_web_orders o ON o.order_id=g.billing_order_id
         WHERE g.buyer_user_id=? AND g.sku='premium' AND b.buyer_user_id=?
           AND b.sku='premium' AND o.product_key='premium' AND o.status='paid'
           AND o.amount_kopecks=120000 AND o.currency_code='643'"""
    args=[buyer,buyer]
    if source is not None:q+=" AND g.billing_order_id=?";args.append(source)
    q+=" ORDER BY g.details DESC,g.billing_order_id"
    for row in c.execute(q,tuple(args)).fetchall():
        if not _past(row['details'],at):return str(row['billing_order_id'])
    return None


def _credit(c,buyer,intro,source=None):
    q="""SELECT source_order_id FROM web_intro_credits
         WHERE buyer_user_id=? AND redeemed_for_order=?"""
    args=[buyer,'web-credit-'+str(intro)]
    if source is not None:q+=" AND source_order_id=?";args.append(source)
    r=c.execute(q,tuple(args)).fetchone()
    if not r:return None
    source=str(r['source_order_id'])
    # Gift credits are minted only by the server's invitation reward ledger.
    if source.startswith('friend-invite-'+str(buyer)+'-'):
        return ('friend',source)
    if _paid(c,source,buyer):return ('credit',source)
    return None


def _right_for(c,row,at):
    buyer,target,intro=(int(row[k]) for k in ('buyer_user_id','target_user_id','id'))
    # A paid introduction has one immutable bank binding. Do not re-use an
    # order for which a replacement voucher has already been issued.
    paid=c.execute("""SELECT b.billing_order_id FROM web_purchase_bindings b
        JOIN billing_web_orders o ON o.order_id=b.billing_order_id
        WHERE b.linked_intro_id=? AND b.buyer_user_id=? AND b.target_user_id=?
          AND b.sku='contact' AND o.product_key='contact' AND o.status='paid'
          AND o.amount_kopecks=10000 AND o.currency_code='643'
          AND NOT EXISTS(SELECT 1 FROM web_intro_credits v WHERE v.source_order_id=b.billing_order_id)
        ORDER BY b.billing_order_id LIMIT 2""",(intro,buyer,target)).fetchall()
    if len(paid)==1:return ('paid',str(paid[0]['billing_order_id']))
    if len(paid)>1:return None
    right=_credit(c,buyer,intro)
    if right:return right
    # Premium is checked at the moment the request is authorized, not at the
    # later moment when the recipient replies. Refund/revocation of the
    # underlying grant will still prevent an unconsumed authorization.
    membership=c.execute("SELECT active_until FROM web_premium_memberships WHERE user_id=?",(buyer,)).fetchone()
    if membership and not _past(membership['active_until'],at):
        grant=_premium_grant(c,buyer,at)
        if grant:return ('premium',grant)
    return None


def _valid_right(c,link):
    buyer,target,intro=(int(link[k]) for k in ('buyer_user_id','target_user_id','intro_id'))
    kind,source=link['right_kind'],str(link['right_source'])
    if kind=='paid':
        return _paid(c,source,buyer,intro=intro,target=target) and not c.execute(
            "SELECT 1 FROM web_intro_credits WHERE source_order_id=?",(source,)).fetchone()
    if kind in ('credit','friend'):return _credit(c,buyer,intro,source)==(kind,source)
    if kind=='premium':
        try:return _premium_grant(c,buyer,utc(link['authorized_at']),source)==source
        except (ValueError,TypeError):return False
    return False


def _same(link,req,intro):
    return bool(link and req and intro and
        int(link['request_id'])==int(req['id']) and int(link['intro_id'])==int(intro['id']) and
        int(link['buyer_user_id'])==int(req['requester_user_id'])==int(intro['buyer_user_id']) and
        int(link['target_user_id'])==int(req['target_user_id'])==int(intro['target_user_id']))


def _premium_day(ns,buyer,at):
    engine=ns.get('MATCH_PUSH_ENGINE')
    if engine is not None:
        _,_,start,end=engine.local_bounds(buyer,at=at)
        return start,end
    start=at.replace(hour=0,minute=0,second=0,microsecond=0)
    return stamp(start),stamp(start+timedelta(days=1))


def _premium_slot(ns,c,buyer,start,end):
    # Serialize actual entitlement consumption per member at the DB layer.
    if ns.get('USE_POSTGRES'):
        c.execute("SELECT id FROM users WHERE id=? FOR UPDATE",(buyer,)).fetchone()
    current=c.execute("""SELECT COUNT(*) n FROM intro_consent_authorizations
      WHERE buyer_user_id=? AND right_kind='premium' AND authorized_at>=? AND authorized_at<?""",
      (buyer,start,end)).fetchone()
    legacy=c.execute("""SELECT COUNT(*) n FROM intro_orders i
      WHERE buyer_user_id=? AND status IN ('paid','awaiting_response','accepted','declined','expired')
        AND created_at>=? AND created_at<?
        AND NOT EXISTS(SELECT 1 FROM intro_consent_authorizations a WHERE a.intro_id=i.id)""",
      (buyer,start,end)).fetchone()
    return int(current['n'])+int(legacy['n'])<3


def prepare(ns,buyer,target,score,now=None):
    """Claim one exact request before any Telegram delivery; DB unique IDs."""
    buyer,target=int(buyer),int(target); at=utc(now); t=stamp(at); deadline=stamp(at+timedelta(hours=24))
    if buyer==target:return ('unavailable',None)
    try:day=_premium_day(ns,buyer,at)
    except Exception:day=None
    lock=' FOR UPDATE' if ns.get('USE_POSTGRES') else ''
    with ns['db']() as c:
        if not _accounts(c,buyer,target):return ('unavailable',None)
        lo,hi=sorted((buyer,target))
        intro=c.execute("""SELECT * FROM intro_orders WHERE pair_low=? AND pair_high=?
           AND buyer_user_id=? AND target_user_id=? AND status IN ('reserved','payment_pending','paid','awaiting_response','accepted')
           ORDER BY id DESC LIMIT 1"""+lock,(lo,hi,buyer,target)).fetchone()
        if not intro:return ('unavailable',None)
        iid=int(intro['id'])
        existing=c.execute("SELECT * FROM communication_requests WHERE pair_low=? AND pair_high=?"+lock,(lo,hi)).fetchone()
        if existing:
            rid=int(existing['id'])
            old=c.execute("SELECT * FROM intro_consent_authorizations WHERE request_id=?",(rid,)).fetchone()
            if existing['status'] in ('pending','accepted'):
                if not _same(old,existing,intro) or not _valid_right(c,old):return ('review',rid)
                if old['status']=='accepted' and old['delivery_state']=='delivered' and old['decided_at'] and intro['status']=='accepted' and existing['status']=='accepted':
                    return ('accepted',rid)
                if old['status']=='pending' and existing['status']=='pending' and intro['status']=='awaiting_response' and old['delivery_state']=='delivered' and not _past(old['deadline'],at):
                    return ('pending',rid)
                # Sending/unknown is not a confirmed external failure. Never
                # blindly send a second Telegram card after interruption.
                return ('processing',rid)
            # Preserve the immutable authorization history when a terminal
            # pair's old UI row must be replaced for a new legitimate request.
            if old and old['status'] not in ('declined','expired','closed'):return ('review',rid)
            replace_id=rid
        else:
            replace_id=None
        bound=c.execute("SELECT 1 FROM intro_consent_authorizations WHERE intro_id=?",(iid,)).fetchone()
        if bound:return ('review',None)
        if intro['status'] in ('paid','awaiting_response'):
            if _past(intro['response_expires_at'],at):return ('expired',None)
        elif intro['status'] not in ('reserved','payment_pending') or _past(intro['reservation_expires_at'],at):
            return ('expired',None)
        right=_right_for(c,intro,at)
        if not right:return ('unavailable',None)
        if right[0]=='premium' and (day is None or not _premium_slot(ns,c,buyer,*day)):return ('daily_cap',None)
        if replace_id is not None:
            c.execute("DELETE FROM communication_requests WHERE id=? AND status NOT IN ('pending','accepted')",(replace_id,))
        row=c.execute("""INSERT INTO communication_requests(pair_low,pair_high,requester_user_id,target_user_id,
             score,status,created_at) VALUES(?,?,?,?,?,'pending',?) RETURNING id""",(lo,hi,buyer,target,score,t)).fetchone()
        rid=int(row['id'])
        c.execute("""INSERT INTO intro_consent_authorizations(request_id,intro_id,buyer_user_id,target_user_id,
             right_kind,right_source,authorized_at,deadline,delivery_state,status)
             VALUES(?,?,?,?,?,?,?,?,'sending','pending')""",(rid,iid,buyer,target,*right,t,deadline))
        c.execute("""UPDATE intro_orders SET status='awaiting_response',reservation_expires_at=NULL,
             response_expires_at=? WHERE id=?""",(deadline,iid))
        c.execute("UPDATE intro_participant_locks SET expires_at=? WHERE order_id=?",(deadline,iid))
        return ('send',rid)


def delivery(ns,rid,confirmed,now=None):
    at=utc(now); t=stamp(at); deadline=stamp(at+timedelta(hours=24))
    with ns['db']() as c:
        link=c.execute("SELECT * FROM intro_consent_authorizations WHERE request_id=?",(rid,)).fetchone()
        if not link:return False
        intro=_lock(ns,c,'intro_orders','id',link['intro_id'])
        req=_lock(ns,c,'communication_requests','id',rid)
        link=_lock(ns,c,'intro_consent_authorizations','request_id',rid)
        if not _same(link,req,intro) or link['status']!='pending' or req['status']!='pending' or intro['status']!='awaiting_response':
            return False
        if link['delivery_state']=='delivered':return True
        if not confirmed or _past(link['deadline'],at):
            c.execute("UPDATE intro_consent_authorizations SET delivery_state='unknown' WHERE request_id=? AND status='pending'",(rid,))
            return False
        c.execute("""INSERT INTO communication_request_deliveries(request_id,sent_at) VALUES(?,?)
             ON CONFLICT(request_id) DO NOTHING""",(rid,t))
        c.execute("""UPDATE intro_consent_authorizations SET delivery_state='delivered',delivered_at=?,deadline=?
            WHERE request_id=? AND status='pending'""",(t,deadline,rid))
        c.execute("UPDATE intro_orders SET response_expires_at=? WHERE id=? AND status='awaiting_response'",(deadline,link['intro_id']))
        c.execute("UPDATE intro_participant_locks SET expires_at=? WHERE order_id=?",(deadline,link['intro_id']))
        return True


def _finish(c,link,status,t):
    rid,iid,buyer=(int(link[k]) for k in ('request_id','intro_id','buyer_user_id'))
    c.execute("UPDATE intro_consent_authorizations SET status=?,decided_at=? WHERE request_id=?",(status,t,rid))
    c.execute("UPDATE communication_requests SET status=?,responded_at=? WHERE id=?",(status,t,rid))
    if status=='accepted':
        c.execute("UPDATE intro_orders SET status='accepted',responded_at=?,response_expires_at=NULL WHERE id=?",(t,iid))
        c.execute("UPDATE intro_participant_locks SET expires_at=NULL WHERE order_id=?",(iid,))
        return
    c.execute("""UPDATE intro_orders SET status=?,responded_at=?,closed_at=?,credit_reissued=?
        WHERE id=?""",(status,t,t,int(status in ('declined','expired')),iid))
    c.execute("DELETE FROM intro_participant_locks WHERE order_id=?",(iid,))
    if status not in ('declined','expired'):return
    kind,source=link['right_kind'],link['right_source']
    if kind=='paid' and _paid(c,source,buyer,intro=iid,target=int(link['target_user_id'])):
        c.execute("""INSERT INTO web_intro_credits(source_order_id,buyer_user_id,credited_at)
              VALUES(?,?,?) ON CONFLICT(source_order_id) DO NOTHING""",(source,buyer,t))
    elif kind in ('credit','friend'):
        c.execute("""UPDATE web_intro_credits SET redeemed_for_order=NULL,redeemed_at=NULL
              WHERE source_order_id=? AND buyer_user_id=? AND redeemed_for_order=?""",
              (source,buyer,'web-credit-'+str(iid)))


def decide(ns,rid,recipient,decision,now=None):
    at=utc(now);t=stamp(at);rid,recipient=int(rid),int(recipient)
    if decision not in ('accept','decline'):return ('unavailable',None)
    with ns['db']() as c:
        first=c.execute("SELECT * FROM intro_consent_authorizations WHERE request_id=?",(rid,)).fetchone()
        if not first:return ('review',None)
        intro=_lock(ns,c,'intro_orders','id',first['intro_id'])
        req=_lock(ns,c,'communication_requests','id',rid)
        link=_lock(ns,c,'intro_consent_authorizations','request_id',rid)
        if not _same(link,req,intro) or int(link['target_user_id'])!=recipient:return ('unavailable',None)
        if link['status']!='pending' or req['status']!='pending' or intro['status']!='awaiting_response':
            return ('already_resolved',None)
        if _past(link['deadline'],at):
            _finish(c,link,'expired',t);return ('expired',None)
        if link['delivery_state']!='delivered':return ('processing',None)
        if not _accounts(c,int(link['buyer_user_id']),recipient):return ('unavailable',None)
        if not _valid_right(c,link):return ('review',None)
        state='accepted' if decision=='accept' else 'declined'
        _finish(c,link,state,t)
        return (state,int(link['buyer_user_id']))


def pair_state(ns,viewer,candidate,now=None):
    """Display projection. No writes, payment calls or external requests."""
    at=utc(now); viewer,candidate=int(viewer),int(candidate)
    lo,hi=sorted((viewer,candidate))
    try:
        with ns['db']() as c:
            req=c.execute("""SELECT * FROM communication_requests WHERE
                 (requester_user_id=? AND target_user_id=?) OR (requester_user_id=? AND target_user_id=?)""",(lo,hi,hi,lo)).fetchone()
            if not req or req['status'] not in ('pending','accepted'):
                legacy=c.execute("""SELECT 1 FROM match_offers WHERE status='accepted'
                   AND ((recipient_user_id=? AND subject_user_id=?) OR
                        (recipient_user_id=? AND subject_user_id=?))""",(viewer,candidate,candidate,viewer)).fetchone()
                return ('review' if legacy else 'ready',None)
            rid=int(req['id'])
            link=c.execute("SELECT * FROM intro_consent_authorizations WHERE request_id=?",(rid,)).fetchone()
            if not link:return ('review',None)
            intro=c.execute("SELECT * FROM intro_orders WHERE id=?",(link['intro_id'],)).fetchone()
            if not _same(link,req,intro) or not _valid_right(c,link) or not _accounts(c,int(link['buyer_user_id']),int(link['target_user_id'])):
                return ('review',None)
            initiator=int(link['buyer_user_id'])==viewer
            if intro['status']==req['status']==link['status']=='accepted' and link['delivery_state']=='delivered' and link['decided_at']:
                return ('accepted' if initiator else 'accepted_target',rid)
            if intro['status']=='awaiting_response' and req['status']==link['status']=='pending':
                if _past(link['deadline'],at):return ('review',None)
                if link['delivery_state']!='delivered':return ('processing',None)
                return ('pending' if initiator else 'incoming',rid)
    except Exception as exc:
        print('[intro-consent] display lookup unavailable '+type(exc).__name__,flush=True)
    return ('review',None)


def contact_allowed(ns,buyer,target,rid=None):
    state,found=pair_state(ns,buyer,target)
    return state=='accepted' and (rid is None or int(rid)==found)


def contact_url(ns,buyer,target,rid=None):
    """The sole contact-link constructor used by API and Telegram handoff."""
    if not contact_allowed(ns,buyer,target,rid):return None
    account=ns['user'](int(target))
    if not account or int(account['is_banned'] or 0):return None
    import re
    username=str(account['username'] or '').strip().lstrip('@')
    if re.fullmatch(r'[A-Za-z0-9_]{5,32}',username):return 'https://t.me/'+username
    try:
        tg_id=int(account['tg_id'])
        return f'tg://user?id={tg_id}' if tg_id>0 else None
    except (TypeError,ValueError,KeyError,IndexError):return None


def close(ns,rid,actor,now=None):
    """Both parties can finish an accepted introduction and release the lock."""
    with ns['db']() as c:
        first=c.execute("SELECT * FROM intro_consent_authorizations WHERE request_id=?",(int(rid),)).fetchone()
        if not first:return False
        intro=_lock(ns,c,'intro_orders','id',first['intro_id'])
        req=_lock(ns,c,'communication_requests','id',int(rid))
        link=_lock(ns,c,'intro_consent_authorizations','request_id',int(rid))
        if not _same(link,req,intro) or int(actor) not in (int(link['buyer_user_id']),int(link['target_user_id'])):return False
        if link['status']=='closed' and req['status']=='closed':return True
        if not (link['status']==req['status']==intro['status']=='accepted'):return False
        t=stamp(now)
        c.execute("UPDATE intro_consent_authorizations SET status='closed',closed_at=? WHERE request_id=?",(t,int(rid)))
        c.execute("UPDATE communication_requests SET status='closed' WHERE id=?",(int(rid),))
        c.execute("UPDATE intro_orders SET status='closed',closed_at=? WHERE id=?",(t,link['intro_id']))
        c.execute("DELETE FROM intro_participant_locks WHERE order_id=?",(link['intro_id'],))
        return True


def cleanup(ns,now=None,batch=100):
    """Expiry rechecks each locked row; never overwrites a concurrent decision."""
    at=utc(now);t=stamp(at)
    with ns['db']() as c:
        rows=c.execute("""SELECT request_id,intro_id FROM intro_consent_authorizations
           WHERE status='pending' AND deadline<=? ORDER BY deadline,request_id LIMIT ?""",(t,int(batch))).fetchall()
    for item in rows:
        with ns['db']() as c:
            intro=_lock(ns,c,'intro_orders','id',item['intro_id'])
            req=_lock(ns,c,'communication_requests','id',item['request_id'])
            link=_lock(ns,c,'intro_consent_authorizations','request_id',item['request_id'])
            if _same(link,req,intro) and link['status']=='pending' and req['status']=='pending' and intro['status']=='awaiting_response' and _past(link['deadline'],at):
                _finish(c,link,'expired',t)


def cleanup_unlinked(ns,now=None,batch=100):
    """Expire historical unlinked reservations without changing agreed requests."""
    at=utc(now);t=stamp(at)
    with ns['db']() as c:
        due=c.execute("""SELECT id FROM intro_orders i
         WHERE NOT EXISTS(SELECT 1 FROM intro_consent_authorizations a WHERE a.intro_id=i.id)
          AND ((status IN ('reserved','payment_pending') AND reservation_expires_at<=?)
            OR (status IN ('paid','awaiting_response') AND response_expires_at<=?))
         ORDER BY id LIMIT ?""",(t,t,int(batch))).fetchall()
    for item in due:
        with ns['db']() as c:
            row=_lock(ns,c,'intro_orders','id',item['id'])
            if not row or c.execute("SELECT 1 FROM intro_consent_authorizations WHERE intro_id=?",(item['id'],)).fetchone():continue
            state=row['status'];paid=state in ('paid','awaiting_response')
            if state not in ('reserved','payment_pending','paid','awaiting_response'):continue
            if not _past(row['response_expires_at'] if paid else row['reservation_expires_at'],at):continue
            c.execute("UPDATE intro_orders SET status='expired',closed_at=?,credit_reissued=? WHERE id=?",(t,int(paid),item['id']))
            c.execute("DELETE FROM intro_participant_locks WHERE order_id=?",(item['id'],))


def close_unprepared(ns,iid,now=None):
    """Cancel only a reservation that has not yet produced a durable request."""
    with ns['db']() as c:
        row=_lock(ns,c,'intro_orders','id',int(iid))
        if not row:return False
        if c.execute("SELECT 1 FROM intro_consent_authorizations WHERE intro_id=?",(int(iid),)).fetchone():return False
        if row['status']=='closed':return True
        if row['status'] not in ('reserved','payment_pending'):return False
        c.execute("UPDATE intro_orders SET status='closed',closed_at=? WHERE id=?",(stamp(now),int(iid)))
        c.execute("DELETE FROM intro_participant_locks WHERE order_id=?",(int(iid),))
        return True
