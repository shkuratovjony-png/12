"""Causal, fixed multiscale adaptation of Andreev; NOT his complete strategy.

Pure stdlib. All times Unix milliseconds. A Bar.t is its opening time;
known_at is a closing boundary, never the earlier extreme timestamp.
Signals and trail updates are separate immutable event records. No network,
credentials or live orders. Results after modeled costs, BEFORE funding.
"""
from __future__ import annotations

import math
from bisect import bisect_left
from collections import Counter, defaultdict, deque
from dataclasses import dataclass, field
from datetime import datetime, timezone

DEGREES = (1, 2, 4)
MINUTE = 60000


@dataclass(frozen=True, slots=True)
class Bar:
    t: int
    o: float
    h: float
    l: float
    c: float
    turnover: float = 0.0
    hi_time: int | None = None  # source child bar containing observed high
    lo_time: int | None = None  # source child bar containing observed low


@dataclass(frozen=True, slots=True)
class Pivot:
    kind: int  # raw price: -1 low, +1 high
    price: float
    extreme_time: int
    known_at: int
    degree: int
    threshold: float

    def info(self):
        return {'kind': self.kind, 'price': self.price,
                'extreme_time': self.extreme_time, 'known_at': self.known_at,
                'degree': self.degree, 'threshold': self.threshold}


@dataclass(slots=True)
class Config:
    variant: str = 'G2'
    capital: float = 1000.0
    risk: float = 0.01
    portfolio_risk: float = 0.015
    daily_stop: float = 0.015
    max_positions: int = 3
    max_notional: float = 1.0
    fee: float = 0.00055
    slip: float = 0.00035
    sl_buffer: float = 0.0002
    min_net_rr: float = 2.0
    tick_sizes: dict = field(default_factory=dict)
    # Initial entry buffers are protocol-fixed .0002 in generated events.
    # sl_buffer above controls trailing only, not historical event rewriting.


def iso(t):
    return datetime.fromtimestamp(t / 1000, timezone.utc).isoformat()


def coerce_bars(bars):
    out = []
    for b in bars:
        if isinstance(b, Bar):
            out.append(b)
        elif isinstance(b, dict):
            t = b.get('t', b.get('time_ms', b.get('timestamp')))
            out.append(Bar(int(t), float(b.get('o', b.get('open'))),
                           float(b.get('h', b.get('high'))), float(b.get('l', b.get('low'))),
                           float(b.get('c', b.get('close'))), float(b.get('turnover', 0)),
                           b.get('hi_time'),b.get('lo_time')))
        else:
            out.append(Bar(*b))
    for i, b in enumerate(out):
        if i and b.t <= out[i-1].t:
            raise ValueError('Bars must be unique and sorted ascending')
        if not all(math.isfinite(x) for x in (b.o,b.h,b.l,b.c,b.turnover)):
            raise ValueError('Nonfinite OHLCV')
        if min(b.o,b.h,b.l,b.c) <= 0 or b.l > min(b.o,b.c) or b.h < max(b.o,b.c) or b.l > b.h:
            raise ValueError('Invalid OHLC')
    return out


def resample(bars, minutes, base_minutes):
    """UTC buckets anchored at Unix epoch; incomplete buckets discarded."""
    bars = coerce_bars(bars)
    if minutes == base_minutes:
        return bars
    if minutes < base_minutes or minutes % base_minutes:
        raise ValueError('Requested timeframe must be an integer base multiple')
    width, base = minutes * MINUTE, base_minutes * MINUTE
    expected = minutes // base_minutes
    out, bucket, group = [], None, []
    def flush(items, key):
        if len(items) != expected or any(x.t != key + j*base for j,x in enumerate(items)):
            return
        high=max(x.h for x in items);low=min(x.l for x in items)
        # Latest occurrence among equal source-bar extrema is conservative:
        # an origin in the same source bar cannot establish intrabar order.
        high_bar=next(x for x in reversed(items) if x.h==high)
        low_bar=next(x for x in reversed(items) if x.l==low)
        out.append(Bar(key,items[0].o,high,low,items[-1].c,sum(x.turnover for x in items),
                       high_bar.hi_time if high_bar.hi_time is not None else high_bar.t,
                       low_bar.lo_time if low_bar.lo_time is not None else low_bar.t))
    for b in bars:
        key = b.t // width * width
        if bucket is not None and key != bucket:
            flush(group,bucket)
            group=[]
        bucket=key
        group.append(b)
    if group:
        flush(group,bucket)
    return out


def prior_atr(bars, length=20):
    out, trs, total, previous = [], deque(), 0.0, None
    for b in bars:
        out.append(total/length if len(trs)==length else None)
        tr = b.h-b.l if previous is None else max(b.h-b.l,abs(b.h-previous),abs(b.l-previous))
        trs.append(tr);total+=tr
        if len(trs)>length:
            total-=trs.popleft()
        previous=b.c
    return out


def directional_changes(bars, minutes, degree):
    """Close-confirmed DC with frozen threshold per candidate extreme.

    Neutral initialization uses observed CLOSE extrema only. After the first
    directional change, high/low candidates use the corresponding bar wick;
    after confirmation the opposite candidate starts at that bar's CLOSE.
    """
    atr=prior_atr(bars)
    state=0; high=low=None; ht=lt=None; hh=lh=None
    pivots=[]
    for i,b in enumerate(bars):
        a=atr[i]
        if a is None or a<=0:
            continue
        threshold=degree*a
        close_time=b.t+minutes*MINUTE
        high_time=b.hi_time if b.hi_time is not None else b.t
        low_time=b.lo_time if b.lo_time is not None else b.t
        if state==0:
            if high is None:
                high=low=b.c;ht=lt=close_time;hh=lh=threshold
                continue
            if b.c>high:high,ht,hh=b.c,close_time,threshold
            elif b.c==high:ht=close_time
            if b.c<low:low,lt,lh=b.c,close_time,threshold
            elif b.c==low:lt=close_time
            if b.c>=low+lh:
                pivots.append(Pivot(-1,low,lt,b.t+minutes*MINUTE,degree,lh))
                state=1;high,ht,hh=b.c,close_time,threshold
            elif b.c<=high-hh:
                pivots.append(Pivot(1,high,ht,b.t+minutes*MINUTE,degree,hh))
                state=-1;low,lt,lh=b.c,close_time,threshold
        elif state==1:
            if b.h>high:high,ht,hh=b.h,high_time,threshold
            elif b.h==high:ht=high_time
            if b.c<=high-hh:
                pivots.append(Pivot(1,high,ht,b.t+minutes*MINUTE,degree,hh))
                state=-1;low,lt,lh=b.c,close_time,threshold
        else:
            if b.l<low:low,lt,lh=b.l,low_time,threshold
            elif b.l==low:lt=low_time
            if b.c>=low+lh:
                pivots.append(Pivot(-1,low,lt,b.t+minutes*MINUTE,degree,lh))
                state=1;high,ht,hh=b.c,close_time,threshold
    return pivots


def five_wave(nodes, side):
    if len(nodes)<6:return None
    p=nodes[-6:]
    if [x.kind*side for x in p]!=[-1,1,-1,1,-1,1]:return None
    q=[x.price*side for x in p]
    if not(q[0]<q[2]<q[1]<q[3] and q[1]<q[4]<q[3]<q[5]):return None
    w1,w3,w5=q[1]-q[0],q[3]-q[2],q[5]-q[4]
    if w3<min(w1,w5):return None
    return {'pivots':p,'q':q,'known_at':p[-1].known_at,'degree':p[-1].degree,
            'wave3_longest':w3>=max(w1,w5),'wave3_not_shortest':w3>=min(w1,w5)}


def generate_signals(bars, parent_minutes, child_minutes, direction=1):
    """Return (immutable JSON events, diagnostic dict) for one symbol/side.

    Input is the child-timeframe bars; parent bars aggregate from that feed.
    Events kind='entry' or 'trail'. All prices are raw positive prices; side
    denotes long +1 / short -1. At the entry timestamp, its signal is known
    from the immediately preceding available close. No future trail records
    are embedded in entry events, preserving prefix/full equality.
    """
    if direction not in(-1,1):raise ValueError('direction must be +1 or -1')
    if parent_minutes<=child_minutes:raise ValueError('Parent timeframe must exceed child')
    child=coerce_bars(bars)
    parent=resample(child,parent_minutes,child_minutes)
    stats=Counter(input_child_bars=len(child),input_parent_bars=len(parent))
    pstreams={k:directional_changes(parent,parent_minutes,k) for k in DEGREES}
    cstreams={k:directional_changes(child,child_minutes,k) for k in DEGREES}
    grouped=defaultdict(list)
    for k,ps in pstreams.items():
        stats['parent_pivots_degree_'+str(k)]=len(ps)
        for p in ps:grouped[p.known_at].append(('parent',p))
    for k,ps in cstreams.items():
        stats['child_pivots_degree_'+str(k)]=len(ps)
        for p in ps:grouped[p.known_at].append(('child',p))
    phist={k:[] for k in DEGREES};chist={k:[] for k in DEGREES}
    parents=[];children=[];events=[];snapshots=[];used=set()
    side=direction

    def cancel_parent(p,why,known):
        if p['active']:
            p['active']=False;stats['parent_cancel_'+why]+=1
            if len(snapshots)<100:
                snapshots.append({'kind':'parent_cancel','why':why,'known_at':known,'parent_id':p['id']})

    for index,b in enumerate(child):
        close_time=b.t+child_minutes*MINUTE
        qlo,qhi=(b.l,b.h) if side==1 else(-b.h,-b.l)
        # Old scenarios observe this just-closed child's range. A new parent
        # confirmed at this close cannot retroactively observe this range.
        for p in parents:
            if not p['active'] or close_time<=p['known_at']:continue
            if qlo<=p['q'][0]:cancel_parent(p,'origin_breached',close_time)
            elif qhi>=p['q'][5]:cancel_parent(p,'old_extreme_revisited',close_time)
            elif p['watch_at'] is None and qhi>=p['zone_low'] and qlo<=p['zone_high']:
                p['watch_at']=close_time;stats['parent_zone_touches']+=1
                if len(snapshots)<100:
                    snapshots.append({'kind':'watch','known_at':close_time,'parent_id':p['id'],
                                      'zone':[side*p['zone_low'],side*p['zone_high']],
                                      'parent_pivots':[x.info() for x in p['pivots']]})
        # Invalidate child hypotheses forward only. No demand for strict ABC.
        for c in children:
            if not c['active'] or close_time<=c['known_at']:continue
            if not c['parent']['active']:
                c['active']=False;stats['child_cancel_parent_inactive']+=1
            elif qlo<=c['q'][0]:
                c['active']=False;stats['child_cancel_origin_breached']+=1
            elif qlo<c['q'][5]-.618*(c['q'][5]-c['q'][0]):
                c['active']=False;stats['child_cancel_w2_too_deep']+=1

        items=sorted(grouped.get(close_time,()),key=lambda x:(0 if x[0]=='parent' else 1,-x[1].degree))
        candidates=[]
        for level,pivot in items:
            hist=phist if level=='parent' else chist
            hist[pivot.degree].append(pivot)
            if level=='parent':
                opposite=five_wave(hist[pivot.degree],-side)
                if opposite:
                    stats['opposite_parent_impulses']+=1
                    for p in parents:
                        if p['degree']<=pivot.degree:cancel_parent(p,'opposite_impulse',close_time)
                wave=five_wave(hist[pivot.degree],side)
                if not wave:continue
                stats['parent_impulses']+=1
                if wave['wave3_longest']:stats['parent_wave3_longest']+=1
                ident=f'P:{side}:{pivot.degree}:{wave["pivots"][0].extreme_time}:{pivot.extreme_time}'
                d=wave['q'][5]-wave['q'][0]
                wave.update(id=ident,active=True,watch_at=None,zone_low=wave['q'][5]-.618*d,
                            zone_high=wave['q'][5]-.5*d)
                parents.append(wave)
                active=[p for p in parents if p['active'] and p['degree']==pivot.degree]
                for old in sorted(active,key=lambda p:p['known_at'])[:-3]:
                    cancel_parent(old,'scenario_capacity',close_time)
                continue

            if pivot.kind*side==-1:
                # A later replay may use this only after its known_at close.
                events.append({'kind':'trail','side':side,'known_at':pivot.known_at,
                               'effective_at':pivot.known_at,'degree':pivot.degree,
                               'price':pivot.price,'extreme_time':pivot.extreme_time})
                for c in children:
                    if not c['active'] or c['degree']!=pivot.degree or pivot.known_at<=c['known_at']:continue
                    q=pivot.price*side
                    retr=(c['q'][5]-q)/(c['q'][5]-c['q'][0])
                    if not(.5<=retr<=.618) or q<=c['q'][0]:
                        stats['confirmed_w2_outside_zone']+=1;continue
                    if pivot.extreme_time<=c['pivots'][-1].extreme_time:continue
                    stats['confirmed_w2_in_zone']+=1
                    candidates.append((c,pivot,retr))
            wave=five_wave(hist[pivot.degree],side)
            if wave is None:continue
            stats['child_impulses_all']+=1
            base=wave['q'][0]
            matching=[p for p in parents if p['active'] and p['watch_at'] is not None
                      and p['watch_at']<=close_time and p['zone_low']<=base<=p['zone_high']
                      and wave['pivots'][0].extreme_time>p['pivots'][-1].extreme_time]
            if not matching:
                stats['child_impulses_no_parent_zone']+=1;continue
            p=max(matching,key=lambda p:(p['degree'],p['known_at']))
            wave.update(id=f'C:{side}:{pivot.degree}:{wave["pivots"][0].extreme_time}:{pivot.extreme_time}',
                        active=True,parent=p)
            children.append(wave);stats['child_impulses_in_parent_zone']+=1
            active=[c for c in children if c['active'] and c['degree']==pivot.degree]
            for old in sorted(active,key=lambda c:c['known_at'])[:-3]:
                old['active']=False;stats['child_cancel_scenario_capacity']+=1

        if candidates:
            candidates.sort(key=lambda x:(x[0]['parent']['degree'],x[0]['parent']['known_at'],
                                          x[0]['degree'],x[0]['known_at']),reverse=True)
            for c,low,retr in candidates:
                p=c['parent']
                identity=(side,c['pivots'][0].extreme_time,c['pivots'][-1].extreme_time)
                if not c['active'] or not p['active'] or identity in used:continue
                used.add(identity);c['active']=False
                stats['entry_setups']+=1
                # A setup may be known at the dataset's last close; its entry
                # time is still recorded but no fabricated future bar used.
                entry_time=close_time
                origin=c['pivots'][0].price
                oldhigh=p['pivots'][-1].price
                correction=[x for x in phist[p['degree']]
                            if x.extreme_time>p['pivots'][-1].extreme_time
                            and x.known_at<=close_time]
                ca=None;overshoot=None
                if len(correction)>=3:
                    a,bp,cp=correction[:3]
                    if [x.kind*side for x in(a,bp,cp)]==[-1,1,-1]:
                        alen=side*(oldhigh-a.price);clen=side*(bp.price-cp.price)
                        ca=clen/alen if alen>0 else None
                        overshoot=side*(bp.price-oldhigh)>0
                event={'kind':'entry','side':side,'known_at':close_time,'entry_time':entry_time,
                       'setup_id':f'S:{side}:{identity[1]}:{identity[2]}',
                       'parent_id':p['id'],'child_id':c['id'],'parent_degree':p['degree'],
                       'child_degree':c['degree'],'parent_minutes':parent_minutes,'child_minutes':child_minutes,
                       'target':oldhigh,'sl_g1':origin*(1-side*.0002),'sl_g2':origin*(1-side*.0002),
                       'sl_g3':low.price*(1-side*.0002),'child_origin':origin,'w2_price':low.price,
                       'w2_pivot':low.info(),'parent_known_at':p['known_at'],'watch_at':p['watch_at'],
                       'child_w1_known_at':c['known_at'],'retracement':retr,
                       'parent_wave3_longest':p['wave3_longest'],'child_wave3_longest':c['wave3_longest'],
                       'parent_pivots':[x.info() for x in p['pivots']],
                       'child_pivots':[x.info() for x in c['pivots']],
                       'parent_zone':[side*p['zone_low'],side*p['zone_high']],
                       'parent_correction_pivots':[x.info() for x in correction],
                       'ca_ratio_diagnostic':ca,'b_exceeds_parent_peak_diagnostic':overshoot,
                       'abc_diagnostic_basis':'first3 known parent-degree correction pivots; no filter',
                       'alternation_diagnostic':{'wave2_retracement':(p['q'][1]-p['q'][2])/(p['q'][1]-p['q'][0]),
                                                'wave4_retracement':(p['q'][3]-p['q'][4])/(p['q'][3]-p['q'][2]),
                                                'wave2_duration_ms':p['pivots'][2].extreme_time-p['pivots'][1].extreme_time,
                                                'wave4_duration_ms':p['pivots'][4].extreme_time-p['pivots'][3].extreme_time},
                       'abc_required':False,'liquidity_proxy':'previous_parent_extreme_not_Coinglass'}
                events.append(event)
                if len(snapshots)<100:snapshots.append(event.copy())
                # Only one event per symbol/side at a close. Unchosen labels
                # cannot trigger a second signal for the same initial impulse.
                break
        # Bounded live automata; immutable pivot event arrays remain separate.
        if len(parents)>200:parents=[p for p in parents if p['active']]
        if len(children)>200:children=[c for c in children if c['active']]
    events.sort(key=lambda e:(e.get('entry_time',e['known_at']),0 if e['kind']=='trail' else 1,
                              -e.get('degree',e.get('child_degree',0))))
    stats['active_parents_at_end']=sum(p['active'] for p in parents)
    stats['active_children_at_end']=sum(c['active'] for c in children)
    return events,{'counts':dict(stats),'snapshots':snapshots,'degrees':list(DEGREES),
                   'parent_minutes':parent_minutes,'child_minutes':child_minutes,'direction':side,
                   'bucket_anchor':'Unix epoch UTC','atr':'mean TR of previous 20 closed bars',
                   'threshold':'frozen at candidate extreme; refreshed only upon new extreme'}


@dataclass(slots=True)
class Position:
    symbol: str
    side: int
    qty: float
    original_qty: float
    entry: float
    stop: float
    target: float
    entry_time: int
    entry_fee: float
    risk_per_unit: float
    event: dict
    last_pivot_q: float
    partial_done: bool = False
    gross: float = 0.0
    exit_fees: float = 0.0
    funding: float = 0.0  # signed cash flow, positive receipt
    trail_candidate: float | None = None


def replay(frames, events, cfg=None, start_ms=None, end_ms=None,
           base_minutes=60, funding_by_symbol=None):
    """Replay one shared portfolio, returning JSON-serializable result dict.

    frames {symbol:[Bar or bar-dict]}, events {symbol:[generate_signals events]}
    permits differing feed start/end times. Start/end refer to bar OPEN times.
    Config.variants G1/G2/G3 share entries; RR/sizing use variant's actual SL.
    G2/G3 trailing activates ONLY after partial, as fixed before results.
    Pivot info known after entry is retained; a stop newly activated by a
    partial becomes effective at the next open, never inside that same bar.
    Optional funding_by_symbol={symbol:{timestamp_ms:rate}} is applied at
    matching observed opens to existing quantities BEFORE exits/new entries.
    Missing funding is omitted and explicitly disclosed, never fabricated.
    """
    cfg=cfg or Config()
    if cfg.variant not in('G1','G2','G3'):raise ValueError('variant must be G1/G2/G3')
    frames={s:coerce_bars(bs) for s,bs in frames.items() if bs}
    step=base_minutes*MINUTE
    if not frames:raise ValueError('No frames')
    first=min(bs[0].t for bs in frames.values())
    last=max(bs[-1].t for bs in frames.values())
    start_ms=first if start_ms is None else int(start_ms)
    end_ms=last if end_ms is None else int(end_ms)
    rows={s:{b.t:b for b in bs if start_ms<=b.t<=end_ms} for s,bs in frames.items()}
    timeline=sorted({t for r in rows.values() for t in r})
    if not timeline:raise ValueError('No bars in requested replay window')
    end_of_feed={s:max(r) for s,r in rows.items() if r}
    entries=defaultdict(list);trails=defaultdict(list)
    available_times={s:sorted(r) for s,r in rows.items()}
    for s,records in events.items():
        if s not in frames:continue
        for e in records:
            if e['kind']=='entry':
                t=int(e['entry_time'])
                if int(e['known_at'])>t:raise ValueError('Entry uses unknown future signal')
                # Planned first-open time never embeds a future timestamp in
                # a past signal. Execute on the first actually available open
                # at/after it, without carrying pre-window entries forward.
                if start_ms<=t<=end_ms:
                    times=available_times[s];j=bisect_left(times,t)
                    if j<len(times):entries[times[j]].append((s,e))
            elif e['kind']=='trail':
                effective=max(int(e.get('effective_at',e['known_at'])),int(e['known_at']))
                trails[effective].append((s,e))
    # Rolling turnover is built BEFORE each open; the current bar is excluded.
    turnover={}
    for s,bs in frames.items():
        window=deque();total=0.0;bytime={}
        for b in bs:
            cutoff=b.t-86400000
            while window and window[0][0]<cutoff:
                total-=window.popleft()[1]
            bytime[b.t]=total
            window.append((b.t,b.turnover));total+=b.turnover
        turnover[s]=bytime
    cash=cfg.capital;positions={};trades=[];fills=[];curve=[];counts=Counter()
    last_prices={s:bs[0].o for s,bs in frames.items()}
    day=None;day_start=cfg.capital;paused=False;peak=cfg.capital;maxdd=0.0
    pending_trails=sorted(trails);trail_cursor=0
    max_positions_seen=0;max_risk=0.0;max_notional=0.0
    funding_rates={s:{int(t):float(v) for t,v in rates.items()} for s,rates in (funding_by_symbol or {}).items()}
    # Fail closed rather than silently lose a real charge at a gap/off-grid
    # time and incorrectly label a partially modeled history as complete.
    for s,rates in funding_rates.items():
        for ft,rate in rates.items():
            if not math.isfinite(rate):raise ValueError('Nonfinite funding rate')
            if start_ms<=ft<=end_ms and ft not in rows.get(s,{}):
                raise ValueError(f'Funding timestamp lacks observed own-symbol bar: {s} {ft}')
    funding_missing_symbols=set();funding_applied=0.0

    def mtm(prices):
        return cash+sum(p.qty*p.side*(prices.get(s,last_prices[s])-p.entry) for s,p in positions.items())

    def stop_round(price,side,symbol):
        tick=cfg.tick_sizes.get(symbol)
        if not tick:return price
        return (math.floor(price/tick) if side==1 else math.ceil(price/tick))*tick

    def finish(s,t,reason,bar_start):
        p=positions.pop(s)
        net=p.gross-p.entry_fee-p.exit_fees+p.funding
        risk=p.original_qty*p.risk_per_unit
        trades.append({'symbol':s,'side':p.side,'variant':cfg.variant,
                       'setup_id':p.event['setup_id'],'entry_time':p.entry_time,'exit_time':t,
                       'exit_bar_start':bar_start,'entry':p.entry,'original_qty':p.original_qty,
                       'initial_risk_usdt':risk,'gross_pnl_after_slippage':p.gross,
                       'fees':p.entry_fee+p.exit_fees,'funding_cashflow':p.funding,
                       'pnl_net':net,'r_multiple':net/risk if risk else None,
                       'partial_done':p.partial_done,'reason':reason,
                       'parent_degree':p.event.get('parent_degree'),
                       'child_degree':p.event.get('child_degree'),
                       'known_at':p.event['known_at'],'target':p.target,
                       'initial_stop':p.event['_initial_stop_executed'],
                       'initial_stop_event':p.event['sl_g3' if cfg.variant=='G3' else 'sl_g2' if cfg.variant=='G2' else 'sl_g1'],
                       'initial_stop_executed':p.event['_initial_stop_executed'],
                       'final_stop':p.stop})

    def exit_qty(s,qty,reference,t,reason,bar_start):
        nonlocal cash
        p=positions[s]
        qty=min(qty,p.qty)
        fill=reference*(1-p.side*cfg.slip)
        gross=qty*p.side*(fill-p.entry);fee=qty*fill*cfg.fee
        cash+=gross-fee;p.gross+=gross;p.exit_fees+=fee;p.qty-=qty
        fills.append({'symbol':s,'side':p.side,'setup_id':p.event['setup_id'],
                      'time':t,'bar_start':bar_start,'kind':reason,'qty':qty,'price':fill,
                      'fee':fee,'gross_pnl_after_slippage':gross,'cashflow':gross-fee})
        if p.qty<=p.original_qty*1e-12:finish(s,t,reason,bar_start)

    def tighten(p):
        if p.trail_candidate is None or not p.partial_done or cfg.variant=='G1':return
        raw=p.trail_candidate*(1-p.side*cfg.sl_buffer)
        proposal=stop_round(raw,p.side,p.symbol)
        if p.side*(proposal-p.stop)>0:
            p.stop=proposal;counts['trailing_stop_updates']+=1

    for t in timeline:
        bars={s:r[t] for s,r in rows.items() if t in r}
        opens={s:b.o for s,b in bars.items()}
        open_prices=last_prices|opens
        date=iso(t)[:10]
        if date!=day:day,day_start,paused=date,mtm(open_prices),False
        # Effective updates known at an earlier close; preserve post-entry
        # higher-low evidence even before first partial, but do not activate.
        while trail_cursor<len(pending_trails) and pending_trails[trail_cursor]<=t:
            et=pending_trails[trail_cursor]
            for s,e in trails[et]:
                p=positions.get(s)
                if not p or cfg.variant=='G1' or e['side']!=p.side:continue
                if int(e['known_at'])<=p.entry_time:continue
                if e['degree']!=p.event['child_degree']:continue
                q=p.side*e['price']
                if q>p.last_pivot_q:
                    if p.trail_candidate is None or q>p.side*p.trail_candidate:
                        p.trail_candidate=e['price']
                    tighten(p)
                p.last_pivot_q=q
            trail_cursor+=1
        # A partial during the preceding bar may now activate prior known
        # post-entry pivot evidence, at this open rather than retroactively.
        for p in positions.values():tighten(p)
        # Optional actual funding: existing remaining quantities only.
        for s,p in positions.items():
            if s not in funding_rates:funding_missing_symbols.add(s)
            rate=funding_rates.get(s,{}).get(t)
            if rate is not None and s in opens:
                flow=-p.side*p.qty*opens[s]*rate
                cash+=flow;p.funding+=flow;funding_applied+=flow
                fills.append({'symbol':s,'side':p.side,'setup_id':p.event['setup_id'],
                              'time':t,'bar_start':t,'kind':'funding','qty':p.qty,
                              'price':opens[s],'fee':0.0,'gross_pnl_after_slippage':0.0,'cashflow':flow})
                counts['funding_charges']+=1
        if mtm(open_prices)<=day_start*(1-cfg.daily_stop):paused=True
        # Gap exits are genuinely observable at this open. Intrabar exits
        # below do NOT free slots or risk budgets for this earlier phase.
        for s,p in list(positions.items()):
            if s not in bars:continue
            o=opens[s]
            if p.side*(o-p.stop)<=0:
                exit_qty(s,p.qty,o,t,'gap_stop',t)
            elif not p.partial_done and p.side*(o-p.target)>=0:
                if cfg.variant=='G1':exit_qty(s,p.qty,p.target,t,'gap_target',t)
                else:
                    exit_qty(s,p.original_qty*.5,p.target,t,'gap_partial',t)
                    positions[s].partial_done=True
                    # Any newly activated trailing stop waits until the next
                    # bar, including when this partial occurs at an open.
        if mtm(open_prices)<=day_start*(1-cfg.daily_stop):paused=True
        candidates=sorted(entries.get(t,()),key=lambda x:(-turnover[x[0]].get(t,0),x[0],
                          -x[1].get('parent_degree',0),-x[1].get('parent_known_at',0),
                          -x[1].get('child_degree',0),-x[1].get('child_w1_known_at',0),-x[1]['side']))
        seen_at_open=set()
        for s,e in candidates:
            counts['entry_events_in_window']+=1
            if s not in bars:counts['skip_missing_entry_bar']+=1;continue
            if s in seen_at_open:counts['skip_same_symbol_same_open']+=1;continue
            seen_at_open.add(s)
            if paused:counts['skip_daily_stop']+=1;continue
            if s in positions:counts['skip_already_open']+=1;continue
            if len(positions)>=cfg.max_positions:counts['skip_position_limit']+=1;continue
            side=e['side'];entry=opens[s]*(1+side*cfg.slip)
            stop=stop_round(e['sl_g3' if cfg.variant=='G3' else 'sl_g2' if cfg.variant=='G2' else 'sl_g1'],side,s)
            target=e['target']
            if side*(opens[s]-stop)<=0 or side*(target-entry)<=0:
                counts['skip_stop_or_target_already_crossed']+=1;continue
            stopfill=stop*(1-side*cfg.slip);targetfill=target*(1-side*cfg.slip)
            unitrisk=side*(entry-stopfill)+cfg.fee*(entry+stopfill)
            reward=side*(targetfill-entry)-cfg.fee*(entry+targetfill)
            if unitrisk<=0 or reward/unitrisk<cfg.min_net_rr:
                counts['skip_net_rr']+=1;continue
            eq=mtm(open_prices)
            openrisk=sum(p.qty*p.risk_per_unit for p in positions.values())
            held=sum(p.qty*open_prices[sym] for sym,p in positions.items())
            entrycost=cfg.fee*entry+side*(entry-opens[s])
            qty=min(eq*cfg.risk/(unitrisk+cfg.risk*entrycost),
                    max(0,eq*cfg.portfolio_risk-openrisk)/(unitrisk+cfg.portfolio_risk*entrycost),
                    max(0,eq*cfg.max_notional-held)/(opens[s]+cfg.max_notional*entrycost))
            if qty<=1e-15 or eq<=0:counts['skip_capital_or_risk']+=1;continue
            fee=qty*entry*cfg.fee;cash-=fee
            executed_event=dict(e,_initial_stop_executed=stop)
            positions[s]=Position(s,side,qty,qty,entry,stop,target,t,fee,unitrisk,executed_event,
                                   side*e.get('w2_price',e.get('child_origin',stop)))
            fills.append({'symbol':s,'side':side,'setup_id':e['setup_id'],'time':t,
                          'bar_start':t,'kind':'entry','qty':qty,'price':entry,'fee':fee,
                          'gross_pnl_after_slippage':0.0,'cashflow':-fee})
            counts['entries']+=1;counts['entries_long' if side==1 else 'entries_short']+=1
            neweq=mtm(open_prices)
            max_risk=max(max_risk,sum(p.qty*p.risk_per_unit for p in positions.values())/neweq)
            max_notional=max(max_notional,sum(p.qty*open_prices[sym] for sym,p in positions.items())/neweq)
            max_positions_seen=max(max_positions_seen,len(positions))
            if neweq<=day_start*(1-cfg.daily_stop):paused=True
        # Full-bar conservative path: SL before any target/partial, including
        # on entry bars. Existing partial state never creates a second trade.
        for s,p in list(positions.items()):
            b=bars.get(s)
            if b is None:continue
            stop_hit=b.l<=p.stop if p.side==1 else b.h>=p.stop
            target_hit=b.h>=p.target if p.side==1 else b.l<=p.target
            if stop_hit:exit_qty(s,p.qty,p.stop,t+step,'stop',t)
            elif target_hit and not p.partial_done:
                if cfg.variant=='G1':exit_qty(s,p.qty,p.target,t+step,'target',t)
                else:
                    exit_qty(s,p.original_qty*.5,p.target,t+step,'partial',t)
                    positions[s].partial_done=True
        # Last available close for a delisted/ended feed. Do not freeze a
        # live position forever or silently mark it using another instrument.
        for s,p in list(positions.items()):
            if end_of_feed[s]==t:
                exit_qty(s,p.qty,bars[s].c,t+step,'end_of_sample' if t==timeline[-1] else 'data_end',t)
        last_prices.update({s:b.c for s,b in bars.items()})
        eq=mtm(last_prices);peak=max(peak,eq);maxdd=max(maxdd,(peak-eq)/peak)
        if eq<=day_start*(1-cfg.daily_stop):paused=True
        notional=sum(p.qty*last_prices[s] for s,p in positions.items())
        curve.append({'time':t+step,'bar_start':t,'equity':eq,'cash':cash,
                      'open_positions':len(positions),'notional':notional,
                      'exposure_ratio':notional/eq if eq else 0,'paused':paused})
    if positions:raise AssertionError('Unclosed end-of-feed positions')
    pnl=sum(t['pnl_net'] for t in trades)
    flows=sum(f['cashflow'] for f in fills)
    if not math.isclose(cash,cfg.capital+pnl,abs_tol=1e-7):raise AssertionError('Trade accounting mismatch')
    if not math.isclose(cash,cfg.capital+flows,abs_tol=1e-7):raise AssertionError('Fill accounting mismatch')
    monthly=[];groups=defaultdict(list);previous=cfg.capital
    for row in curve:groups[iso(row['bar_start'])[:7]].append(row)
    for month,rs in sorted(groups.items()):
        ending=rs[-1]['equity']
        ts=[x for x in trades if iso(x['exit_bar_start'])[:7]==month]
        monthly.append({'month':month,'first_bar':rs[0]['bar_start'],'last_bar':rs[-1]['bar_start'],
                        'start_equity':previous,'end_equity':ending,'pnl_mtm':ending-previous,
                        'return_pct':100*(ending/previous-1),'closed_trades':len(ts),
                        'wins':sum(x['pnl_net']>0 for x in ts),
                        'open_positions_at_month_end':rs[-1]['open_positions']})
        previous=ending
    def stats_for(ts):
        positive=sum(max(0,x['pnl_net']) for x in ts);negative=-sum(min(0,x['pnl_net']) for x in ts)
        return {'trades':len(ts),'wins':sum(x['pnl_net']>0 for x in ts),
                'pnl_net':sum(x['pnl_net'] for x in ts),
                'winrate_pct':100*sum(x['pnl_net']>0 for x in ts)/len(ts) if ts else None,
                'profit_factor':positive/negative if negative else None,
                'mean_r':sum(x['r_multiple'] for x in ts)/len(ts) if ts else None,
                'fees':sum(x['fees'] for x in ts),'funding_cashflow':sum(x['funding_cashflow'] for x in ts)}
    funding_status=('before_funding' if funding_by_symbol is None else
                    'partial_funding' if funding_missing_symbols else 'provided_records_applied_schedule_unverified')
    summary={'variant':cfg.variant,'initial_equity':cfg.capital,'final_equity':cash,
             'return_pct':100*(cash/cfg.capital-1),'max_drawdown_close_pct':100*maxdd,
             'first_bar':timeline[0],'last_bar':timeline[-1],'bar_minutes':base_minutes,
             'symbols_scanned':len(frames),'trade_stats':stats_for(trades),
             'long_stats':stats_for([x for x in trades if x['side']==1]),
             'short_stats':stats_for([x for x in trades if x['side']==-1]),
             'max_positions':max_positions_seen,'max_initial_risk_pct':100*max_risk,
             'max_notional_pct_at_entry':100*max_notional,
             'mean_close_exposure_pct':100*sum(r['exposure_ratio'] for r in curve)/len(curve),
             'funding_status':funding_status,
             'funding_cashflow':funding_applied,'funding_missing_symbols':sorted(funding_missing_symbols),
             'fees_per_fill':cfg.fee,'adverse_slippage_per_fill':cfg.slip,
             'stop_tick_rounding':'provided_current_tick_sizes' if cfg.tick_sizes else 'unrounded_no_tick_metadata',
             'qty_rounding':'none','accounting_checks':'trades_and_fill_cashflows_passed',
             'trailing_rule':'G2/G3 only after partial; post-entry confirmed pivots; next-open effect',
             'initial_stop_buffer_fixed':0.0002,'trailing_stop_buffer':cfg.sl_buffer,
             'forced_data_end_stats':stats_for([x for x in trades if x['reason']=='data_end']),
             'forced_sample_end_stats':stats_for([x for x in trades if x['reason']=='end_of_sample']),
             'limitations':['Mechanical adaptation, not complete author strategy',
                            'Earlier data_end exits use retrospectively known feed ends; freed capital is a censoring convention, not a causal strategy exit',
                            'Funding records cannot establish a complete funding schedule by themselves',
                            'Drawdown sampled at candle closes; no tick/lot/min-notional/market-impact model'],
             'counts':dict(counts)}
    bysymbol={s:stats_for([x for x in trades if x['symbol']==s]) for s in sorted({x['symbol'] for x in trades})}
    return {'summary':summary,'trades':trades,'fills':fills,'equity':curve,'monthly':monthly,
            'diagnostics':{'counts':dict(counts),'by_symbol':bysymbol}}

