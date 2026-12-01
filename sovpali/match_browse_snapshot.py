"""Read-only batch materialization for the manual shortlist.

Only a display optimization. Pair opening/payment/consent continue to use
their authoritative checks; a shortlist is not an entitlement or reservation.
"""
from datetime import timedelta
from natal_compat import preloaded_natal_rows


def shortlist(ns, uid, viewer, excluded, limit):
    uid=int(uid)
    engine=ns['MATCH_PUSH_ENGINE']
    engine.init_db()
    now=engine.now()
    stamp=engine.naive_iso(now)
    pending_after=engine.naive_iso(now-timedelta(hours=24))
    sm_stamp=ns['sm_iso']()
    owners={}
    busy=set()
    with ns['db']() as conn:
        # Snapshot is for display only. One read-only, repeatable-read local
        # transaction avoids inconsistent per-candidate reads and N+1 calls.
        if ns['USE_POSTGRES']:
            conn.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ READ ONLY")
        def fetch(q,params=()):
            return conn.execute(q,params).fetchall()
        def directions(rows):
            for row in rows:
                lo,hi=int(row['pair_low']),int(row['pair_high'])
                if uid not in (lo,hi):continue
                cid=hi if lo==uid else lo
                owners.setdefault(cid,int(row['owner']))
        # Same precedence as MatchPushEngine.pair_owner + sm_direction_owner.
        # Read permanent assignment (all statuses) first, then latest active
        # paid order, active request, active legacy offer, non-expired lock,
        # and finally earliest previously shown legacy offer.
        directions(fetch("""SELECT pair_low,pair_high,recipient_user_id AS owner
             FROM match_pair_directions WHERE pair_low=? OR pair_high=?""",(uid,uid)))
        directions(fetch("""SELECT pair_low,pair_high,buyer_user_id AS owner
             FROM intro_orders WHERE (pair_low=? OR pair_high=?)
               AND status IN ('reserved','payment_pending','paid','awaiting_response','accepted')
             ORDER BY id DESC""",(uid,uid)))
        directions(fetch("""SELECT pair_low,pair_high,requester_user_id AS owner
             FROM communication_requests WHERE (pair_low=? OR pair_high=?)
               AND status IN ('pending','accepted') ORDER BY id DESC""",(uid,uid)))
        active=tuple(ns['XM_ACTIVE'])
        marks=','.join('?' for _ in active)
        directions(fetch(f"""SELECT pair_low,pair_high,recipient_user_id AS owner
             FROM match_offers WHERE (pair_low=? OR pair_high=?)
               AND status IN ({marks}) ORDER BY id DESC""",(uid,uid)+active))
        directions(fetch("""SELECT pair_low,pair_high,owner_user_id AS owner
             FROM pair_direction_locks WHERE (pair_low=? OR pair_high=?)
               AND expires_at>?""",(uid,uid,sm_stamp)))
        directions(fetch("""SELECT pair_low,pair_high,recipient_user_id AS owner
             FROM match_offers WHERE (pair_low=? OR pair_high=?)
               AND status NOT IN ('send_failed','reserved') ORDER BY offered_at ASC,id ASC""",(uid,uid)))
        # Preserve target_in_active_request semantics, including its most
        # recent twelve active intro records per target.
        intro=fetch("""SELECT target_user_id,status,reservation_expires_at,response_expires_at
             FROM (SELECT target_user_id,status,reservation_expires_at,response_expires_at,
                    ROW_NUMBER() OVER (PARTITION BY target_user_id ORDER BY id DESC) AS pos
                   FROM intro_orders
                   WHERE status IN ('reserved','payment_pending','paid','awaiting_response','accepted')) ranked
             WHERE pos<=12""")
        for row in intro:
            status=str(row['status'])
            cutoff=row['response_expires_at'] if status in ('paid','awaiting_response') else row['reservation_expires_at']
            if status=='accepted' or not cutoff or str(cutoff)>stamp:
                busy.add(int(row['target_user_id']))
        busy.update(int(r['target_user_id']) for r in fetch("""SELECT DISTINCT target_user_id
            FROM communication_requests WHERE status='pending' AND created_at>=?""",(pending_after,)))
        candidates=fetch("""SELECT p.*,u.tg_id,u.username,u.is_banned
              FROM profiles p JOIN users u ON u.id=p.user_id
              WHERE p.user_id<>? AND u.is_banned=0 ORDER BY p.user_id ASC""",(uid,))
        extras=fetch("""SELECT n.user_id,n.birth_time,n.lifestyle,n.relationship_style,n.family_plan
                         FROM natal_profile_data n JOIN profiles p ON p.user_id=n.user_id""")
    strict,fallback=[],[]
    with preloaded_natal_rows(extras):
        for candidate in candidates:
            cid=int(candidate['user_id'])
            if cid in excluded or cid in busy or owners.get(cid,uid)!=uid:continue
            if not ns['eligible'](viewer,candidate):continue
            item=(int(ns['score'](viewer,candidate)),candidate)
            (strict if viewer['goal']==candidate['goal'] else fallback).append(item)
    # Stable tie-breaker independent of PostgreSQL physical row ordering.
    for group in (strict,fallback):
        group.sort(key=lambda item:(-item[0],int(item[1]['user_id'])))
    return (strict+fallback)[:max(1,int(limit))]
