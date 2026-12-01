"""One-off HUSDT November replay, informed by Veles, with public Bybit data."""
import json, math, os, statistics, threading, time
from datetime import datetime, timezone
from http.server import BaseHTTPRequestHandler, HTTPServer
from urllib.request import urlopen
from urllib.parse import urlencode

def stamp(s):
    return int(datetime.fromisoformat(s).replace(tzinfo=timezone.utc).timestamp()*1000)

START=stamp('2026-11-01')
END=stamp('2026-12-01')
WARM=stamp('2026-10-28')
MIN=60000
HOUR=60*MIN
FEE=.00055
MAKER=.0002
SLIP=.00035

def market(endpoint, **params):
    url='https://api.bybit.com/v5/market/'+endpoint+'?'+urlencode(dict(category='linear',symbol='HUSDT',**params))
    with urlopen(url, timeout=15) as result:
        response=json.load(result)
    if response['retCode']!=0:
        raise RuntimeError(response['retMsg'])
    return response['result']

def data():
    bars=[]
    for start in range(WARM,END,1000*MIN):
        end=min(start+1000*MIN,END)
        response=market('kline',interval=1,start=start,end=end-1,limit=1000)
        if response['symbol']!='HUSDT':
            raise ValueError('Unexpected symbol')
        page=sorted((int(x[0]),*map(float,x[1:5])) for x in response['list'])
        if [x[0] for x in page]!=list(range(start,end,MIN)):
            raise ValueError(f'Incomplete minute data: {start}')
        if any(not all(math.isfinite(x) and x>0 for x in row[1:]) or not row[3]<=min(row[1],row[4])<=max(row[1],row[4])<=row[2] for row in page):
            raise ValueError('Invalid candle')
        bars.extend(page)
        time.sleep(.25)
    rates={}
    end=END-1
    while end>=START:
        rows=market('funding/history',startTime=START,endTime=end,limit=200)['list']
        if not rows:
            break
        for row in rows:
            ts=int(row['fundingRateTimestamp'])
            if not START<=ts<=end or ts%MIN or row['symbol']!='HUSDT':
                raise ValueError('Invalid funding record')
            rates[ts]=float(row['fundingRate'])
        if len(rows)<200:
            break
        end=min(int(row['fundingRateTimestamp']) for row in rows)-1
    return bars,rates

def signals(bars):
    prices=[]; prior=None; gain=loss=0; last_rsi=last_below=None
    entries={'RSI':set(),'Bollinger':set()}
    for t,_,_,_,price in bars:
        if (t+MIN)%HOUR:
            continue
        prices.append(price)
        if prior is not None:
            move=price-prior
            if len(prices)<=15:
                gain+=max(move,0)/14
                loss+=max(-move,0)/14
            else:
                gain=(13*gain+max(move,0))/14
                loss=(13*loss+max(-move,0))/14
            if len(prices)>=15:
                rsi=100*gain/(gain+loss) if gain+loss else 50
                if last_rsi is not None and last_rsi<=30<rsi:
                    entries['RSI'].add(t+MIN)
                last_rsi=rsi
        prior=price
        if len(prices)>=20:
            window=prices[-20:]
            below=price<statistics.mean(window)-2*statistics.pstdev(window)
            if last_below and not below:
                entries['Bollinger'].add(t+MIN)
            last_below=below
    return entries

def replay(bars, rates, entries, protected):
    cash=peak=1000.; dd=0.; pos=None; pnls=[]; stops=0; funding=0.; fees=0.; forced=False
    gaps=[1.2**i for i in range(5)]
    levels=[1]+[1-.15*sum(gaps[:i])/sum(gaps) for i in range(1,6)]
    for t,o,h,l,c in bars:
        if t<START:
            continue
        if pos and t in rates:
            payment=-pos['qty']*o*rates[t]
            cash+=payment
            funding+=payment
        if pos is None and t in entries and cash>0:
            stop=o*(.96 if protected else .81)
            grid=[o*p for p in levels if not protected or o*p>stop]
            grid[0]*=1+SLIP
            weights=[1. if protected else 1.75**i for i in range(len(grid))]
            weights=[w/sum(weights) for w in weights]
            loss_per_notional=sum(w*(1-stop*(1-SLIP)*(1-FEE)/p+(FEE if i==0 else MAKER)) for i,(w,p) in enumerate(zip(weights,grid)))
            total=(min(cash,.01*cash/loss_per_notional) if protected else cash)
            order_sizes=[w*total for w in weights]
            fee=order_sizes[0]*FEE
            pos={'grid':grid,'sizes':order_sizes,'cost':order_sizes[0],'qty':order_sizes[0]/grid[0],'next':1,'stop':stop,'cash_before':cash}
            cash-=fee
            fees+=fee
        if pos:
            # Assume eligible buy orders fill before a stop in the same bar.
            while pos['next']<len(pos['grid']) and l<pos['grid'][pos['next']]:
                i=pos['next']; price=pos['grid'][i]; size=pos['sizes'][i]
                pos['qty']+=size/price; pos['cost']+=size; pos['next']+=1
                cash-=size*MAKER; fees+=size*MAKER
            avg=pos['cost']/pos['qty']
            target=avg*1.01
            reason=None
            if (protected or pos['next']==len(pos['grid'])) and l<=pos['stop']:
                exit_price=min(o,pos['stop'])*(1-SLIP)
                reason='stop'; stops+=1
            elif c>=target:
                # Close-confirmed proxy, instead of guessing the original MACD/ROC.
                exit_price=c*(1-SLIP); reason='target'
            elif t+MIN==END:
                exit_price=c*(1-SLIP); reason='end'; forced=True
            if reason:
                fee=pos['qty']*exit_price*FEE
                cash+=pos['qty']*exit_price-pos['cost']-fee; fees+=fee
                pnls.append(cash-pos['cash_before']); pos=None
        equity=cash if not pos else cash+pos['qty']*c-pos['cost']
        peak=max(peak,equity); dd=max(dd,1-equity/peak)
    assert math.isclose(sum(pnls),cash-1000,abs_tol=1e-8)
    return dict(end=round(cash,4),ret_pct=round((cash/1000-1)*100,4),dd_pct=round(100*dd,4),trades=len(pnls),wins=sum(p>0 for p in pnls),stops=stops,fees=round(fees,4),funding=round(funding,4),forced_end=forced)

result={'phase':'starting'}

def calculate():
    global result
    try:
        bars,rates=data()
        entries=signals(bars)
        result={'phase':'complete','minutes':sum(b[0]>=START for b in bars),'funding_records':len(rates),'signals':{k:sum(START<=t<END for t in v) for k,v in entries.items()},
                'runs':{k+(' capped' if cap else ' grid'):replay(bars,rates,v,cap) for k,v in entries.items() for cap in (False,True)}}
    except Exception as exc:
        result={'phase':'failed','error':str(exc)}
    print('VELES_NOV_RESULT '+json.dumps(result),flush=True)

class Handler(BaseHTTPRequestHandler):
    def do_GET(self):
        payload=json.dumps(result).encode()
        self.send_response(200); self.send_header('Content-Type','application/json'); self.end_headers(); self.wfile.write(payload)

if __name__=='__main__':
    threading.Thread(target=calculate,daemon=True).start()
    HTTPServer(('0.0.0.0',int(os.getenv('PORT','10000'))),Handler).serve_forever()
