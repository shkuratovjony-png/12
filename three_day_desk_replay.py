"""Paper replay of a discretionary-style trading desk on closed Bybit data."""

import hashlib
import json
import math
from collections import Counter
from concurrent.futures import ThreadPoolExecutor, as_completed
from dataclasses import dataclass

from november_market_replay import (
    DAY, FEE, HOUR, MIN, OFFSET, QUARTER, SLIP, SYMBOLS, Idea, clock, download,
    ideas, log, progress, serve, snapshots, stamp, state, state_lock,
)

START = stamp('2026-11-29') - OFFSET
END = stamp('2026-12-02') - OFFSET
WARM = stamp('2026-11-17')
EQUITY = 1000.
DAY_GOAL = .0075
DAY_FLOOR = .015
TRADE_RISK = .006
MAX_ENTRIES = 4
MAX_NOTIONAL = 2.


@dataclass(frozen=True)
class Levels:
    day_high: float
    day_low: float
    vwap: float
    hours: float
    opening_range: tuple | None


def price_levels(bars):
    day_high, day_low = 0., math.inf
    previous_high, previous_low = 0., 0.
    quote = base = 0.
    session_high, session_low = 0., math.inf
    result = {}
    for t, _, high, low, _, turnover, volume in bars:
        if (t+OFFSET) % DAY == 0:
            previous_high, previous_low = day_high, day_low
            quote = base = day_high = 0.
            day_low = math.inf
        day_high, day_low = max(day_high,high), min(day_low,low)
        quote += turnover
        base += volume
        utc = t % DAY
        if utc == 8*HOUR:
            session_high, session_low = 0., math.inf
        if 8*HOUR <= utc < 9*HOUR:
            session_high, session_low = max(high,session_high), min(low,session_low)
        at = t+MIN
        if at >= START and at % QUARTER == 0:
            opening = (session_high,session_low) if 9*HOUR <= at%DAY < 12*HOUR else None
            hours = ((at-1+OFFSET) % DAY + 1)/HOUR
            result[at] = Levels(previous_high,previous_low,quote/base if base else 0.,hours,opening)
    return result


def select(board, levels):
    candidates, market = ideas(board)
    strongest = sorted(board,key=lambda symbol: (board[symbol].change,symbol))
    ranks = {symbol:i/(len(strongest)-1) for i,symbol in enumerate(strongest)}
    mean = (board['BTCUSDT'].change+board['ETHUSDT'].change)/2
    for symbol, shot in board.items():
        if shot.turnover24 < 10_000_000:
            continue
        q, atr, local = shot.candle, shot.atr15, levels[symbol]
        for side in (-1,1):
            if (market and market != side) or shot.trend == -side:
                continue
            prior = shot.prior
            low,high = (q.low,q.high) if side == 1 else (-q.high,-q.low)
            price, body = side*q.close,side*(q.close-q.op)
            if body < .30*atr or high-price > .4*(high-low):
                continue
            rank = ranks[symbol] if side == 1 else 1-ranks[symbol]
            prior_level = local.day_high if side == 1 else -local.day_low
            relative = side*(shot.change-mean)
            breadth = sum(x.trend == side for x in board.values())/len(board)
            stop = min(price-1.10*atr,low-.15*atr)
            if price-stop > 3.2*atr:
                continue
            target = None
            tested = prior_level-.35*atr <= low <= prior_level+.20*atr
            moved = any(side*x.close > prior_level+.2*atr for x in prior[-8:])
            if (shot.trend == side and rank >= .55 and tested and moved
                    and price > prior_level+.22*atr and shot.volume_ratio >= 1.05):
                setup, score = 'prior_level_retest',2.75
            elif (not market and local.hours >= 3 and shot.volume_ratio >= 1.25 and local.vwap > 0
                  and side*local.vwap-price >= 2.1*(price-stop)
                  and low < min(side*(x.low if side == 1 else x.high) for x in prior[-8:])
                  and side*q.op-low >= .5*atr):
                setup, score, target = 'vwap_reversal',2.35,local.vwap
            elif local.opening_range and shot.trend == side and rank >= .55:
                range_high, range_low = local.opening_range
                edge = range_high if side == 1 else -range_low
                if not (side*prior[-1].close <= edge < price and shot.volume_ratio >= 1.45
                        and 0 < price-edge <= 1.25*atr and range_high-range_low <= 2.4*shot.atr1):
                    continue
                setup, score = 'opening_range',2.65
            else:
                continue
            score += .70*rank + .35*min(shot.volume_ratio,3) + .25*min(body/atr,2)
            candidates.append(Idea(symbol,side,setup,score,side*stop,target,q.close,
                                   atr,shot.volume_ratio,relative,breadth,market))
    return sorted(candidates,key=lambda x:(-x.score,x.symbol,x.setup,x.side)),market


@dataclass
class Ticket:
    idea: Idea
    opened: int
    entry: float
    qty: float
    stop: float
    target: float
    entry_fee: float
    actual_risk: float
    rank: int
    candidates: int
    funding: float = 0.


def open_ticket(idea, t, op, cash, risk, rank, count):
    side = idea.side
    entry = op*(1+side*SLIP)
    distance = side*(entry-idea.stop)
    if not (abs(op-idea.close) <= .35*idea.atr and .70*idea.atr <= distance <= 3.6*idea.atr and idea.stop > 0):
        return None
    target = idea.target if idea.target is not None else entry+side*2.35*distance
    stop_fill, target_fill = idea.stop*(1-side*SLIP),target*(1-side*SLIP)
    unit_loss = side*(entry-stop_fill) + FEE*(entry+stop_fill)
    unit_profit = side*(target_fill-entry) - FEE*(entry+target_fill)
    if target <= 0 or unit_profit < 1.35*unit_loss:
        return None
    qty = min(risk/unit_loss,cash*MAX_NOTIONAL/(entry*(1+FEE)))
    return Ticket(idea,t,entry,qty,idea.stop,target,qty*entry*FEE,qty*unit_loss,rank,count)


def net_pnl(ticket, raw_exit):
    side = ticket.idea.side
    fill = raw_exit*(1-side*SLIP)
    fee = ticket.qty*fill*FEE
    pnl = side*ticket.qty*(fill-ticket.entry) - ticket.entry_fee - fee + ticket.funding
    return pnl,fill,fee


def decide_exit(ticket, t, bar):
    _,op,high,low,close,*_ = bar
    side = ticket.idea.side
    if side*(op-ticket.stop) <= 0:
        return op,'gap_stop'
    if t-ticket.opened >= 6*HOUR:
        return op,'time'
    if (low <= ticket.stop if side == 1 else high >= ticket.stop):
        return ticket.stop,'stop' if ticket.stop == ticket.idea.stop else 'raised_stop'
    if (high > ticket.target if side == 1 else low < ticket.target):
        return ticket.target,'target'
    if (t+MIN+OFFSET) % DAY == 0:
        return close,'day_end'
    return None,None


def protect(ticket, close):
    pnl,_,_ = net_pnl(ticket,close)
    if pnl < 1.25*ticket.actual_risk:
        return
    side = ticket.idea.side
    lock_total = .10*ticket.actual_risk
    required_fill = (side*ticket.entry+(lock_total+ticket.entry_fee-ticket.funding)/ticket.qty)/(side-FEE)
    protected = required_fill/(1-side*SLIP)
    if side*(protected-ticket.stop) > 0 and side*(close-protected) > 0:
        ticket.stop = protected


def replay(data, events):
    cash = peak = EQUITY
    max_dd = 0.
    trades, days = [],[]
    cooldown = {}
    ticket = None
    first = (START-WARM)//MIN
    for minute in range((END-START)//MIN):
        t,index = START+minute*MIN,first+minute
        here = (t+OFFSET) % DAY
        if here == 0:
            assert ticket is None
            day = {'date':clock(t)[:10],'start':cash,'entries':0,'losses':0,'market':Counter(),
                   'skips':Counter(),'halt':None,'halted_at':None}
            days.append(day)
        if ticket:
            symbol = ticket.idea.symbol
            rate = data[symbol][1].get(t)
            if rate is not None:
                funding = -ticket.idea.side*ticket.qty*data[symbol][0][index][1]*rate
                cash += funding
                ticket.funding += funding
        if t in events:
            candidates,market = events[t]
            day['market'][market] += 1
            if day['halt']:
                day['skips']['day_limit'] += 1
            elif ticket:
                day['skips']['position_open'] += 1
            elif here >= 22*HOUR:
                day['skips']['late'] += 1
            elif not candidates:
                day['skips']['no_signal'] += 1
            else:
                room = cash-day['start']*(1-DAY_FLOOR)
                risk = min(room, min(cash,day['start'])*TRADE_RISK*(.75**day['losses']))
                if risk >= day['start']*.0025:
                    seen = set()
                    for rank,idea in enumerate(candidates,1):
                        if idea.symbol in seen or t < cooldown.get(idea.symbol,0):
                            continue
                        seen.add(idea.symbol)
                        op = data[idea.symbol][0][index][1]
                        ticket = open_ticket(idea,t,op,cash,risk,rank,len(candidates))
                        if ticket:
                            cash -= ticket.entry_fee
                            day['entries'] += 1
                            break
                    if ticket is None:
                        day['skips']['execution_or_cooldown'] += 1
                else:
                    day['halt'],day['halted_at'] = 'risk_budget',clock(t)
        equity = cash
        if ticket:
            idea = ticket.idea
            bar = data[idea.symbol][0][index]
            raw,reason = decide_exit(ticket,t,bar)
            if raw is not None:
                pnl,fill,fee = net_pnl(ticket,raw)
                cash += idea.side*ticket.qty*(fill-ticket.entry)-fee
                trades.append({'entry_time':clock(ticket.opened),'exit_time':clock(t),'symbol':idea.symbol,
                               'side':'long' if idea.side == 1 else 'short','setup':idea.setup,'rank':ticket.rank,
                               'candidates':ticket.candidates,'market':idea.market,'breadth':idea.breadth,
                               'relative_24h_pct':100*idea.relative_change,'volume_ratio':idea.volume_ratio,
                               'entry':ticket.entry,'stop_initial':idea.stop,'stop_final':ticket.stop,
                               'target':ticket.target,'exit':fill,'reason':reason,'risk':ticket.actual_risk,
                               'notional':ticket.qty*ticket.entry,'pnl':pnl,'fees':ticket.entry_fee+fee,
                               'funding':ticket.funding,'after':cash})
                cooldown[idea.symbol] = t+HOUR
                ticket = None
                equity = cash
                day['losses'] += pnl < 0
                change = cash/day['start']-1
                halt = ('goal' if change >= DAY_GOAL else 'loss_limit' if change <= -DAY_FLOOR
                        else 'entry_limit' if day['entries'] >= MAX_ENTRIES else None)
                if halt:
                    day['halt'],day['halted_at'] = halt,clock(t)
            else:
                close = bar[4]
                equity += idea.side*ticket.qty*(close-ticket.entry)
                if (t+MIN) % QUARTER == 0:
                    protect(ticket,close)
        peak = max(peak,equity)
        max_dd = max(max_dd,1-equity/peak)
        if here == DAY-MIN:
            assert ticket is None
            day['end'] = cash
            day['pnl'] = cash-day['start']
            day['return_pct'] = 100*(cash/day['start']-1)
    assert ticket is None and len(days) == 3
    assert all(sum(day['market'].values()) == 96 and day['entries'] <= MAX_ENTRIES for day in days)
    assert math.isclose(sum(row['pnl'] for row in trades),cash-EQUITY,abs_tol=1e-8)
    return {'end':cash,'pnl':cash-EQUITY,'return_pct':100*(cash/EQUITY-1),'drawdown_pct':100*max_dd,
            'trades':trades,'days':days}


def calculate():
    with state_lock:
        state['phase'],state['experiment'] = 'running','three_day_desk'
    try:
        data = {}
        with ThreadPoolExecutor(max_workers=8) as executor:
            jobs = {executor.submit(download,symbol,WARM,START,END,True):symbol for symbol in SYMBOLS}
            for job in as_completed(jobs):
                symbol = jobs[job]
                data[symbol] = job.result()
                progress(symbol,phase='downloaded')
        frames = {symbol:snapshots([row[:6] for row in data[symbol][0]]) for symbol in SYMBOLS}
        levels = {symbol:price_levels(data[symbol][0]) for symbol in SYMBOLS}
        events = {t:select({s:frames[s][t] for s in SYMBOLS},{s:levels[s][t] for s in SYMBOLS})
                  for t in range(START,END,QUARTER)}
        result = {'period':[clock(START),clock(END)],'symbols':SYMBOLS,'starting_balance':EQUITY,
                  'minute_candles_per_pair':(END-START)//MIN,'fee_per_fill':FEE,'slippage_per_fill':SLIP,
                  'risk_per_trade':TRADE_RISK,'daily_goal':DAY_GOAL,'daily_loss_limit':DAY_FLOOR,
                  'data':{s:{'sha256':hashlib.sha256(json.dumps(data[s],sort_keys=True).encode()).hexdigest(),
                             'funding_records':len(data[s][1])} for s in SYMBOLS},**replay(data,events)}
    except Exception as exc:
        with state_lock:
            state['phase'] = 'incomplete'
        log('THREE_DAY_FAILED',{'type':type(exc).__name__,'error':str(exc)})
        return
    with state_lock:
        state['phase'],state['results'] = 'complete',result
    log('THREE_DAY_COMPLETE',{k:v for k,v in result.items() if k not in ('trades','data')})
    for trade in result['trades']:
        log('THREE_DAY_TRADE',trade)


def run():
    serve(calculate)
