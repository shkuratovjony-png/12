"""Chronological Bybit research replay. No private API or order submission."""

import hashlib
import json
import math
import time
from collections import Counter, deque
from concurrent.futures import ThreadPoolExecutor, as_completed
from dataclasses import dataclass
from datetime import datetime
from zoneinfo import ZoneInfo

from veles_trend_research import FEE, HOUR, MIN, SLIP, ema, log, progress, public_market, serve, stamp, state, state_lock

TZ = ZoneInfo('Asia/Vladivostok')
OFFSET = 10 * HOUR
DAY = 24 * HOUR
QUARTER = 15 * MIN
START, END = stamp('2026-11-01') - OFFSET, stamp('2026-12-01') - OFFSET
WARM = stamp('2026-10-19')
SYMBOLS = ('BTCUSDT', 'ETHUSDT', 'SOLUSDT', 'XRPUSDT', 'BNBUSDT', 'DOGEUSDT',
           'SUIUSDT', 'LINKUSDT', 'AVAXUSDT', 'ADAUSDT', 'HYPEUSDT', 'HUSDT')


def download(symbol, warm=WARM, start_time=START, end_time=END, with_volume=False):
    bars = []
    for start in range(warm, end_time, 1000 * MIN):
        end = min(start + 1000 * MIN, end_time)
        data = public_market('kline', symbol, interval=1, start=start, end=end-1, limit=1000)
        page = sorted((int(row[0]), *map(float, row[1:5]), float(row[6]),
                       *((float(row[5]),) if with_volume else ())) for row in data['list'])
        if data['symbol'] != symbol or [row[0] for row in page] != list(range(start, end, MIN)):
            raise ValueError(f'{symbol}: missing or duplicate minute at {start}')
        if any(not (0 < low <= min(op, close) <= max(op, close) <= high and turnover >= 0
                    and all(map(math.isfinite, (op, high, low, close, turnover))))
               for _, op, high, low, close, turnover, *_ in page):
            raise ValueError(f'{symbol}: invalid candle at {start}')
        if with_volume and any(not math.isfinite(row[6]) or row[6] < 0 for row in page):
            raise ValueError(f'{symbol}: invalid base volume at {start}')
        bars.extend(page)
        time.sleep(.20)
    rates = {}
    cursor = end_time - 1
    while cursor >= start_time:
        rows = public_market('funding/history', symbol, startTime=start_time, endTime=cursor, limit=200)['list']
        for row in rows:
            t, rate = int(row['fundingRateTimestamp']), float(row['fundingRate'])
            if row['symbol'] != symbol or not start_time <= t <= cursor or t % MIN or not math.isfinite(rate):
                raise ValueError(f'{symbol}: invalid funding record')
            rates[t] = rate
        if len(rows) < 200:
            break
        cursor = min(int(row['fundingRateTimestamp']) for row in rows) - 1
    if not rates:
        raise ValueError(f'{symbol}: missing funding history')
    return bars, rates


@dataclass(frozen=True)
class Candle:
    at: int
    op: float
    high: float
    low: float
    close: float
    turnover: float


@dataclass(frozen=True)
class Snapshot:
    trend: int
    h1_ema: float
    atr1: float
    atr15: float
    change: float
    turnover24: float
    candle: Candle
    prior: tuple
    volume_ratio: float


def snapshots(bars):
    last15 = deque(maxlen=96)
    fast4 = deque(maxlen=4)
    h4_fast = h4_slow = h1_ema = h1_prev = atr1 = atr15 = None
    h4_count = 0
    h1_high, h1_low = -math.inf, math.inf
    output = {}
    quarter = []
    for t, op, high, low, close, turnover in bars:
        quarter.append((op, high, low, turnover))
        at = t + MIN
        if at % QUARTER:
            continue
        q = Candle(at, quarter[0][0], max(x[1] for x in quarter), min(x[2] for x in quarter),
                   close, sum(x[3] for x in quarter))
        quarter.clear()
        h1_high, h1_low = max(h1_high, q.high), min(h1_low, q.low)
        if at % HOUR == 0:
            tr = h1_high - h1_low if h1_prev is None else max(h1_high, h1_prev) - min(h1_low, h1_prev)
            atr1, h1_ema = ema(tr, atr1, 27), ema(close, h1_ema, 20)
            h1_prev = close
            h1_high, h1_low = -math.inf, math.inf
        if at % (4 * HOUR) == 0:
            h4_count += 1
            h4_fast, h4_slow = ema(close, h4_fast, 20), ema(close, h4_slow, 50)
            fast4.append(h4_fast)
        q_tr = q.high-q.low if not last15 else max(q.high, last15[-1].close)-min(q.low,last15[-1].close)
        atr15 = ema(q_tr, atr15, 27)
        if h4_count >= 50 and len(last15) == 96 and atr1 and atr15:
            trend = 0
            if close > h4_fast > h4_slow and h4_fast > fast4[0]:
                trend = 1
            elif close < h4_fast < h4_slow and h4_fast < fast4[0]:
                trend = -1
            prior = tuple(last15)[-20:]
            avg_turnover = sum(x.turnover for x in prior) / len(prior)
            output[at] = Snapshot(trend, h1_ema, atr1, atr15, close/last15[0].close-1,
                                  sum(x.turnover for x in last15), q, prior,
                                  q.turnover/avg_turnover if avg_turnover else 0)
        last15.append(q)
    return output


@dataclass(frozen=True)
class Idea:
    symbol: str
    side: int
    setup: str
    score: float
    stop: float
    target: float | None
    close: float
    atr: float
    volume_ratio: float
    relative_change: float
    breadth: float
    market: int


def ideas(board):
    market_mean = (board['BTCUSDT'].change + board['ETHUSDT'].change)/2
    breadth = {side: sum(x.trend == side for x in board.values())/len(board) for side in (-1, 1)}
    lead = (board['BTCUSDT'].trend, board['ETHUSDT'].trend)
    market = next((side for side in (-1, 1)
                   if side in lead and -side not in lead and breadth[side] >= .50), 0)
    eligible = {symbol: shot for symbol, shot in board.items() if shot.turnover24 >= 10_000_000}
    ranking = sorted(eligible, key=lambda symbol: (eligible[symbol].change, symbol))
    rank = {symbol: index/max(1,len(ranking)-1) for index,symbol in enumerate(ranking)}
    candidates = []
    for symbol, shot in eligible.items():
        q, prior = shot.candle, shot.prior
        for side in (-1, 1):
            # Work in price coordinates that increase in the proposed direction.
            def levels(candle):
                return (candle.low, candle.high) if side == 1 else (-candle.high,-candle.low)

            low, high = levels(q)
            base, close = side*q.op, side*q.close
            history = [levels(x) for x in prior]
            body = close-base
            rel = (shot.change-market_mean)*side
            percentile = rank[symbol] if side == 1 else 1-rank[symbol]
            atr = shot.atr15
            if not (body >= .30*atr and high-close <= .40*(high-low)):
                continue
            if market == side and shot.trend == side and percentile >= .55:
                ceiling = max(hi for _,hi in history[-12:])
                swing = min([low, *(lo for lo,_ in history[-4:])])
                stretch = close-side*shot.h1_ema
                if close > ceiling and shot.volume_ratio >= 1.5 and 0 < stretch <= 2.2*shot.atr1:
                    setup, score = 'breakout', 2.4
                    stop_at = max(swing-.15*atr, close-2.45*atr)
                elif (close > max(hi for _,hi in history[-2:]) and shot.volume_ratio >= 1.05
                      and 0 < stretch <= 1.45*shot.atr1
                      and swing < side*shot.h1_ema+.50*shot.atr1):
                    setup, score = 'pullback', 2.6
                    stop_at = swing-.15*atr
                else:
                    continue
                stop_at = min(stop_at, close-1.10*atr)
                if close-stop_at > 3.2*atr:
                    continue
                target = None
                score += .90*percentile
            elif not market and shot.trend != -side:
                floor = min(lo for lo,_ in history[-16:])
                ceiling = max(hi for _,hi in history[-16:])
                midpoint = (floor+ceiling)/2
                if not (low < floor-.08*atr and close > floor+.12*atr and base-low >= .4*atr
                        and shot.volume_ratio >= 1.20):
                    continue
                stop_at = min(low-.15*atr,close-1.10*atr)
                if not 1.7 <= (midpoint-close)/(close-stop_at) or close-stop_at > 2.75*atr:
                    continue
                setup, score, target = 'failed_break', 2.2, side*midpoint
            else:
                continue
            score += .35*min(shot.volume_ratio,3) + .25*min(body/atr,2)
            candidates.append(Idea(symbol,side,setup,score,side*stop_at,target,q.close,
                                   atr,shot.volume_ratio,rel,breadth[side],market))
    return sorted(candidates, key=lambda idea: (-idea.score,idea.symbol,idea.side)), market


@dataclass
class Position:
    idea: Idea
    opened: int
    entry: float
    qty: float
    target: float
    budget: float
    entry_fee: float
    funding: float = 0.


def open_position(idea, t, op, cash, fee, slip):
    side = idea.side
    if abs(op-idea.close) > .35*idea.atr:
        return None
    entry = op*(1+side*slip)
    distance = side*(entry-idea.stop)
    if not (0 < idea.stop and .7*idea.atr <= distance <= 3.6*idea.atr):
        return None
    stop_fill = idea.stop*(1-side*slip)
    loss_per_unit = side*(entry-stop_fill) + fee*(entry+stop_fill)
    target = idea.target if idea.target is not None else entry+side*2.35*distance
    target_fill = target*(1-side*slip)
    reward = side*(target_fill-entry)-fee*(entry+target_fill)
    if target <= 0 or reward < 1.35*loss_per_unit:
        return None
    qty = min(cash*.01/loss_per_unit, cash*2/(entry*(1+fee)))
    return Position(idea,t,entry,qty,target,qty*loss_per_unit,qty*entry*fee)


def exit_at(position, t, op, high, low, close):
    side = position.idea.side
    stop = position.idea.stop
    if side*(op-stop) <= 0:
        return op, 'stop_gap'
    if t-position.opened >= 12*HOUR:
        return op, 'time'
    if (low <= stop if side == 1 else high >= stop):
        return stop, 'stop'
    if (high > position.target if side == 1 else low < position.target):
        return position.target, 'target'
    if t+MIN == END:
        return close, 'month_end'
    return None, None


def clock(t):
    return datetime.fromtimestamp(t/1000,TZ).isoformat(timespec='minutes')


def replay(data, events, multiplier):
    fee, slip = FEE*multiplier, SLIP*multiplier
    cash = peak = 1000.
    dd = 0.
    position = None
    trades, days = [], []
    cooldown = {}
    first_minute = (START-WARM)//MIN
    for offset in range((END-START)//MIN):
        t = START+offset*MIN
        index = first_minute+offset
        if offset % (DAY//MIN) == 0:
            daily = {'date':clock(t)[:10],'market':Counter(),'no_setup':0,'skipped_position':0,
                     'skipped_limits':0,'skipped_cost_or_gap':0,'entries':0,'start':cash if not position else equity}
            days.append(daily)
        if position:
            symbol = position.idea.symbol
            if t in data[symbol][1]:
                payment = -position.idea.side*position.qty*data[symbol][0][index][1]*data[symbol][1][t]
                position.funding += payment
                cash += payment
        if t in events:
            candidates, market = events[t]
            daily['market'][market] += 1
            if not candidates:
                daily['no_setup'] += 1
            elif position:
                daily['skipped_position'] += 1
            elif daily['entries'] >= 2 or cash <= 0:
                daily['skipped_limits'] += 1
            else:
                for rank, idea in enumerate(candidates,1):
                    if t < cooldown.get(idea.symbol,0):
                        continue
                    op = data[idea.symbol][0][index][1]
                    position = open_position(idea,t,op,cash,fee,slip)
                    if position:
                        daily['entries'] += 1
                        cash -= position.entry_fee
                        position_rank = rank
                        candidate_count = len(candidates)
                        break
                if position is None:
                    daily['skipped_cost_or_gap'] += 1
        equity = cash
        if position:
            idea = position.idea
            _, op, high, low, close, _ = data[idea.symbol][0][index]
            raw, reason = exit_at(position,t,op,high,low,close)
            if raw is not None:
                fill = raw*(1-idea.side*slip)
                exit_fee = position.qty*fill*fee
                trade_result = idea.side*position.qty*(fill-position.entry)
                cash += trade_result-exit_fee
                pnl = trade_result-position.entry_fee-exit_fee+position.funding
                trades.append({'entry_time':clock(position.opened),'exit_time':clock(t),'symbol':idea.symbol,
                               'side':'long' if idea.side == 1 else 'short','setup':idea.setup,'market':idea.market,
                               'rank':position_rank,'candidates':candidate_count,'breadth':idea.breadth,
                               'relative_24h_pct':100*idea.relative_change,'volume_ratio':idea.volume_ratio,
                               'entry':position.entry,'stop':idea.stop,'target':position.target,'exit':fill,
                               'notional':position.qty*position.entry,'exit_reason':reason,'risk':position.budget,
                               'fees':position.entry_fee+exit_fee,'funding':position.funding,'pnl':pnl,'equity':cash})
                cooldown[idea.symbol] = t+3*HOUR
                position = None
                equity = cash
            else:
                equity += idea.side*position.qty*(close-position.entry)
        peak = max(peak,equity)
        dd = max(dd,1-equity/peak)
        daily['end'] = equity
    assert position is None and len(days) == 30
    assert math.isclose(sum(row['pnl'] for row in trades),cash-1000,abs_tol=1e-8)
    return {'starting_equity':1000,'end':cash,'return_pct':(cash/1000-1)*100,'dd_pct':dd*100,
            'wins':sum(x['pnl']>0 for x in trades),'trades':trades,'days':days}


def calculate():
    with state_lock:
        state['phase']='running'
        state['experiment']='november_market_replay'
    try:
        data = {}
        with ThreadPoolExecutor(max_workers=8) as executor:
            futures = {executor.submit(download,symbol):symbol for symbol in SYMBOLS}
            for future in as_completed(futures):
                symbol = futures[future]
                data[symbol] = future.result()
                progress(symbol,phase='downloaded')
                log('NOV_REPLAY_DATA',{'symbol':symbol,'candles':len(data[symbol][0])})
        # Freeze the candidate set for each decision using only charts closed at that instant.
        frames = {symbol:snapshots(data[symbol][0]) for symbol in SYMBOLS}
        events = {t:ideas({symbol:frames[symbol][t] for symbol in SYMBOLS}) for t in range(START,END,QUARTER)}
        result = {'period_local':[clock(START),clock(END)],'symbols':SYMBOLS,'november_minutes_per_symbol':(END-START)//MIN,
                  'data':{symbol:{'sha256':hashlib.sha256(json.dumps(data[symbol],sort_keys=True,separators=(',',':')).encode()).hexdigest(),
                                  'funding_records':len(data[symbol][1])} for symbol in SYMBOLS},
                  'taker_fee_per_fill':FEE,'slippage_per_fill':SLIP,
                  'base':replay(data,events,1),'double_cost':replay(data,events,2)}
    except Exception as exc:
        with state_lock:
            state['phase']='incomplete'
        log('NOV_REPLAY_FAILED',{'type':type(exc).__name__,'error':str(exc)})
        return
    with state_lock:
        state['results']=result
        state['phase']='complete'
    for mode in ('base','double_cost'):
        run = result[mode]
        log('NOV_REPLAY_SUMMARY',{'mode':mode,**{k:v for k,v in run.items() if k not in ('trades','days')},
                                  'trade_count':len(run['trades'])})
        for index,row in enumerate(run['trades']):
            log('NOV_REPLAY_TRADE',{'mode':mode,'index':index,**row})
        for row in run['days']:
            log('NOV_REPLAY_DAY',{'mode':mode,**row})
    log('NOV_REPLAY_METADATA',{k:v for k,v in result.items() if k not in ('base','double_cost')})
    log('NOV_REPLAY_COMPLETE',{'phase':'complete'})


def run():
    serve(calculate)
