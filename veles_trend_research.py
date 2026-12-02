"""Research only. Public Bybit data; no order submission or private API calls."""
import hashlib
import json
import math
import os
import threading
import time
from concurrent.futures import ThreadPoolExecutor, as_completed
from dataclasses import dataclass
from http.server import BaseHTTPRequestHandler, HTTPServer
from urllib.error import HTTPError, URLError
from urllib.parse import urlencode
from urllib.request import urlopen

from veles_november import MIN, HOUR, FEE, SLIP, stamp, replay, signals

MONTHS = ('2026-09', '2026-10', '2026-11')
BOUNDS = tuple(stamp(month + '-01') for month in (*MONTHS, '2026-12'))
WARM = stamp('2026-08-20')
SYMBOLS = ('HUSDT', 'HYPEUSDT', 'BTCUSDT')
state = {'phase': 'starting', 'assets': {}, 'results': {}}
state_lock = threading.Lock()

def progress(symbol, **values):
    with state_lock:
        state['assets'].setdefault(symbol, {}).update(values)

def log(label, payload):
    print(label + ' ' + json.dumps(payload, allow_nan=False, separators=(',', ':')), flush=True)

def public_market(endpoint, symbol, **params):
    url = 'https://api.bybit.com/v5/market/' + endpoint + '?' + urlencode(
        dict(category='linear', symbol=symbol, **params)
    )
    for attempt in range(4):
        try:
            with urlopen(url, timeout=15) as result:
                data = json.load(result)
        except HTTPError as exc:
            if exc.code not in {429, 500, 502, 503, 504} or attempt == 3:
                raise
            delay = exc.headers.get('Retry-After', '')
            time.sleep(max(2 ** attempt, min(30, int(delay))) if delay.isdigit() else 2 ** attempt)
            continue
        except (URLError, TimeoutError):
            if attempt == 3:
                raise
            time.sleep(2 ** attempt)
            continue
        if data['retCode'] == 0:
            return data['result']
        if data['retCode'] != 10006 or attempt == 3:
            raise RuntimeError(f'{endpoint}: {data["retCode"]} {data["retMsg"]}')
        time.sleep(2 ** attempt)

def fetch(symbol, warm=WARM, start_time=BOUNDS[0], end=BOUNDS[-1]):
    bars = []
    for start in range(warm, end, 1000 * MIN):
        page_end = min(start + 1000 * MIN, end)
        payload = public_market('kline', symbol, interval=1, start=start, end=page_end - 1, limit=1000)
        page = sorted((int(row[0]), *map(float, row[1:5])) for row in payload['list'])
        if payload['symbol'] != symbol or [row[0] for row in page] != list(range(start, page_end, MIN)):
            raise ValueError(f'{symbol}: incomplete minute candles at {start}')
        for _, o, h, l, c in page:
            if not (all(math.isfinite(x) for x in (o,h,l,c)) and 0 < l <= min(o,c) <= max(o,c) <= h):
                raise ValueError(f'{symbol}: invalid candle at {start}')
        bars.extend(page)
        if len(bars) % 20000 == 0 or page_end == end:
            progress(symbol, candles=len(bars), expected=(end-warm)//MIN)
            log('VELES_V2_FETCH', {'symbol': symbol, 'candles': len(bars), 'expected': (end-warm)//MIN})
        time.sleep(.28)
    rates = {}
    cursor = end - 1
    while cursor >= start_time:
        rows = public_market('funding/history', symbol, startTime=start_time, endTime=cursor, limit=200)['list']
        for row in rows:
            t = int(row['fundingRateTimestamp'])
            rate = float(row['fundingRate'])
            if not (row['symbol'] == symbol and start_time <= t <= cursor and t % MIN == 0 and math.isfinite(rate)):
                raise ValueError(f'{symbol}: invalid funding record')
            if t in rates and rates[t] != rate:
                raise ValueError(f'{symbol}: conflicting funding')
            rates[t] = rate
        if len(rows) < 200:
            break
        cursor = min(int(row['fundingRateTimestamp']) for row in rows) - 1
        time.sleep(.28)
    if not rates:
        raise ValueError(f'{symbol}: no funding history returned')
    return bars, rates

def ema(value, current, n):
    return value if current is None else current + 2/(n+1)*(value-current)

def trend_events(bars):
    """Signals at the minute after the completed H1 and H4 candles."""
    regimes = {}
    entries = {}
    h1 = None
    h1_count = h4_count = 0
    prev_close = prev_high = prev_low = None
    fast = slow = None
    short_ema_history = []
    atr = gain = loss = 0.0
    prior_rsi = []
    for t, o, h, l, c in bars:
        h1 = (h,l) if h1 is None else (max(h,h1[0]), min(l,h1[1]))
        decision_at = t + MIN
        if decision_at % HOUR:
            continue
        high, low = h1
        h1 = None
        h1_count += 1
        if decision_at % (4*HOUR) == 0:
            h4_count += 1
            fast, slow = ema(c,fast,20), ema(c,slow,50)
            short_ema_history.append(fast)
        regime = 0
        if h4_count >= 50:
            older = short_ema_history[-4]
            if c > slow and fast > slow and fast > older:
                regime = 1
            elif c < slow and fast < slow and fast < older:
                regime = -1
        regimes[decision_at] = regime
        if prev_close is not None:
            move = c-prev_close
            tr = max(high-low,abs(high-prev_close),abs(low-prev_close))
            if h1_count <= 15:
                atr += tr/14
                gain += max(move,0)/14
                loss += max(-move,0)/14
            else:
                atr = (13*atr+tr)/14
                gain = (13*gain+max(move,0))/14
                loss = (13*loss+max(-move,0))/14
            if h1_count >= 15:
                rsi = 100*gain/(gain+loss) if gain+loss else 50
                recent = prior_rsi[-6:]
                if len(recent) == 6 and atr > 0:
                    if regime == 1 and min(recent) < 45 <= rsi and c > prev_high:
                        entries[decision_at] = (1,atr)
                    elif regime == -1 and max(recent) > 55 >= rsi and c < prev_low:
                        entries[decision_at] = (-1,atr)
                prior_rsi.append(rsi)
        prev_close, prev_high, prev_low = c, high,low
    return regimes, entries

@dataclass
class Trade:
    side: int
    qty: float
    entry: float
    stop: float
    target: float
    opened: int
    cash_before: float
    risk: float

def pullback_replay(bars, rates, entries, cost_multiplier=1, side_filter=0, months=MONTHS, bounds=BOUNDS):
    fee, slip = FEE*cost_multiplier, SLIP*cost_multiplier
    cash = peak = 1000.
    position = None
    max_dd = paid = funding = 0.
    trades = []
    monthly = {}
    month_start = 1000.
    month_peak = 1000.
    month_dd = 0.
    month_index = 0
    closed_at_month_start = 0
    for t,o,h,l,c in bars:
        if t < bounds[0]:
            continue
        if position and t in rates:
            payment = -position.side * position.qty * o * rates[t]
            cash += payment
            funding += payment
        signal = entries.get(t)
        if position is None and signal and cash > 0 and (not side_filter or signal[0] == side_filter):
            side, atr = signal
            distance = 1.5*atr
            entry = o*(1+side*slip)
            stop, target = entry-side*distance, entry+side*2*distance
            if min(stop,target) > 0:
                fill_at_stop = stop*(1-side*slip)
                unit_risk = distance + stop*slip + fee*(entry+fill_at_stop)
                qty = min(cash*.01/unit_risk, cash/(entry*(1+fee)))
                position = Trade(side,qty,entry,stop,target,t,cash,qty*unit_risk)
                cash -= qty*entry*fee
                paid += qty*entry*fee
        if position:
            side = position.side
            raw_exit = None
            reason = None
            if t-position.opened >= 24*HOUR:
                raw_exit, reason = o, 'time'
            elif side*(o-position.stop)<=0:
                raw_exit, reason = o, 'stop'
            elif (side == 1 and l<=position.stop) or (side == -1 and h>=position.stop):
                raw_exit, reason = position.stop, 'stop'
            elif (side == 1 and h>position.target) or (side == -1 and l<position.target):
                raw_exit, reason = position.target, 'target'
            elif t+MIN == bounds[-1]:
                raw_exit, reason = c, 'sample_end'
            if reason:
                fill = raw_exit*(1-side*slip)
                exit_fee = position.qty*fill*fee
                cash += side*position.qty*(fill-position.entry)-exit_fee
                paid += exit_fee
                trades.append((cash-position.cash_before, side, reason, position.risk))
                position = None
        equity = cash if position is None else cash + position.side*position.qty*(c-position.entry)
        peak = max(peak,equity)
        max_dd = max(max_dd,1-equity/peak)
        month_peak = max(month_peak,equity)
        month_dd = max(month_dd,1-equity/month_peak)
        if t+MIN == bounds[month_index+1]:
            monthly[months[month_index]] = {
                'return_pct': 100*(equity/month_start-1), 'start': month_start, 'end': equity,
                'dd_pct': 100*month_dd, 'closed':len(trades)-closed_at_month_start,
                'carried_position':position is not None
            }
            month_index += 1
            month_start = month_peak = equity
            month_dd = 0.
            closed_at_month_start = len(trades)
    assert position is None and month_index == len(months)
    assert math.isclose(sum(row[0] for row in trades),cash-1000,abs_tol=1e-8)
    return {
        'return_pct':100*(cash/1000-1), 'end':cash, 'dd_pct':100*max_dd, 'closed':len(trades),
        'wins':sum(row[0]>0 for row in trades), 'stops':sum(row[2]=='stop' for row in trades),
        'long_pnl':sum(row[0] for row in trades if row[1]==1),
        'short_pnl':sum(row[0] for row in trades if row[1]==-1),
        'long_trades':sum(row[1]==1 for row in trades),
        'short_trades':sum(row[1]==-1 for row in trades),
        'fees':paid, 'funding':funding, 'monthly':monthly
    }

def execute(symbol):
    progress(symbol, phase='download')
    bars,rates=fetch(symbol)
    progress(symbol, phase='replay')
    regimes, entries=trend_events(bars)
    baseline = {}
    for month,(start,end) in zip(MONTHS,zip(BOUNDS,BOUNDS[1:])):
        warm = start-4*24*HOUR
        sample=bars[(warm-WARM)//MIN:(end-WARM)//MIN]
        original=signals(sample)
        rsi = original['RSI']
        baseline[month] = {
            'rsi_grid': replay(sample,rates,rsi,False,start,end),
            'rsi_capped': replay(sample,rates,rsi,True,start,end),
            'rsi_capped_filter': replay(sample,rates,{t for t in rsi if regimes.get(t)==1},True,start,end)
        }
    raw_digest=hashlib.sha256(json.dumps(bars,separators=(',',':'),allow_nan=False).encode()).hexdigest()
    result = {
        'symbol':symbol,'candles':len(bars),'test_candles':(BOUNDS[-1]-BOUNDS[0])//MIN,
        'data_sha256':raw_digest,'funding_records':len(rates),'baseline_independent_months':baseline,
        'trend_both':pullback_replay(bars,rates,entries),
        'trend_long_diagnostic':pullback_replay(bars,rates,entries,side_filter=1),
        'trend_both_double_cost':pullback_replay(bars,rates,entries,cost_multiplier=2)
    }
    log('VELES_V2_RESULT',result)
    return result

def calculate():
    with state_lock:
        state['phase']='running'
    with ThreadPoolExecutor(max_workers=len(SYMBOLS)) as executor:
        futures={executor.submit(execute,symbol):symbol for symbol in SYMBOLS}
        for future in as_completed(futures):
            symbol=futures[future]
            try:
                result=future.result()
            except Exception as exc:
                progress(symbol,phase='failed',error=str(exc))
                log('VELES_V2_FAILED',{'symbol':symbol,'error':str(exc)})
            else:
                with state_lock:
                    state['results'][symbol]=result
                progress(symbol,phase='complete')
    with state_lock:
        state['phase']='complete' if len(state['results'])==len(SYMBOLS) else 'incomplete'
        log('VELES_V2_COMPLETE',{'phase':state['phase'],'assets':state['assets']})

class Handler(BaseHTTPRequestHandler):
    def do_GET(self):
        with state_lock:
            payload=json.dumps(state,allow_nan=False).encode()
        self.send_response(200)
        self.send_header('Content-Type','application/json')
        self.end_headers()
        self.wfile.write(payload)

def serve(target=calculate):
    threading.Thread(target=target,daemon=True).start()
    HTTPServer(('0.0.0.0',int(os.getenv('PORT','10000'))),Handler).serve_forever()
