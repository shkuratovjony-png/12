"""A historical chart and fill simulator. The operator supplies every trade decision."""

import argparse
import gzip
import hashlib
import json
import math
from datetime import datetime
from pathlib import Path
from statistics import median
from zoneinfo import ZoneInfo

MIN = 60000
DAY = 1440*MIN
FEE = .00055
SLIP = .00035
TZ = ZoneInfo('Asia/Vladivostok')
TAPE = Path('/tmp/manual_chart_bybit_tape.json.gz')
STATE = Path('/tmp/manual_chart_journal.json')


def clock(t):
    return datetime.fromtimestamp(t/1000,TZ).isoformat(timespec='minutes')


def parse_clock(value):
    time = datetime.fromisoformat(value)
    if time.tzinfo is None:
        time = time.replace(tzinfo=TZ)
    return int(time.timestamp()*1000)


def save():
    STATE.write_text(json.dumps(s,ensure_ascii=False,indent=2)+'\n')


def note(action, reason, **other):
    s['journal'].append({'time':clock(s['time']),'action':action,'reason':reason,**other})


def close_trade(t, raw, reason):
    p = s['position']
    side = p['side']
    price = raw*(1-side*SLIP)
    fee = p['qty']*price*FEE
    pnl = side*p['qty']*(price-p['entry'])-p['fee']-fee+p['funding']
    s['cash'] += pnl
    day = s['days'][-1]
    trade = {**p,'exit_time':clock(t),'exit':price,'exit_reason':reason,'exit_fee':fee,'pnl':pnl,'balance':s['cash']}
    day['trades'].append(trade)
    s['position'] = None
    print(f"CLOSED {clock(t)} {p['symbol']} {reason} P&L={pnl:+.4f} balance={s['cash']:.4f}")
    if s['cash'] > day['start']+1e-8:
        day.update(status='profit_locked',locked_at=clock(t),end=s['cash'])
        print(f"DAY CLOSED IN PROFIT {s['cash']-day['start']:+.4f}; no further entries allowed today")


def bar_at(symbol,t):
    return tape['data'][symbol][0][(t-tape['warm'])//MIN]


def roll(to):
    day_origin = s['day_origin']
    if not s['time'] < to <= day_origin+DAY or to%MIN:
        raise ValueError('Advance within the current date, in whole minutes')
    p = s['position']
    if p is None:
        s['time'] = to
        return
    rates = tape['data'][p['symbol']][1]
    side = p['side']
    for t in range(s['time'],to,MIN):
        _, op, high, low, close, *_ = bar_at(p['symbol'],t)
        if t > p['open_ms'] and str(t) in rates:
            p['funding'] -= side*p['qty']*op*rates[str(t)]
        s['time'] = t+MIN
        if side*(op-p['stop']) <= 0:
            close_trade(t,op,'стоп с гэпом')
        elif (low <= p['stop'] if side == 1 else high >= p['stop']):
            close_trade(t,p['stop'],'стоп')
        elif (high > p['target'] if side == 1 else low < p['target']):
            close_trade(t,p['target'],'цель')
        elif t+MIN == day_origin+DAY:
            close_trade(t,close,'закрытие перед сменой дня')
        if s['position'] is None:
            return


def market_close(reason):
    p = s['position']
    if p is None:
        raise ValueError('No position to close')
    t = s['time']
    op = bar_at(p['symbol'],t)[1]
    rates = tape['data'][p['symbol']][1]
    if t > p['open_ms'] and str(t) in rates:
        p['funding'] -= p['side']*p['qty']*op*rates[str(t)]
    if p['side']*(op-p['stop']) <= 0:
        close_trade(t,op,'стоп с гэпом')
    elif p['side']*(op-p['target']) > 0:
        close_trade(t,p['target'],'цель задетa на открытии минуты')
    else:
        close_trade(t,op,reason)
    s['time'] += MIN


def enter(args):
    if s['position'] or s['days'][-1].get('status') or s['time']>=s['day_origin']+DAY:
        raise ValueError('Entry unavailable')
    side = {'long':1,'short':-1}[args.side]
    t = s['time']
    note('вход',args.reason,symbol=args.symbol,side=args.side,stop=args.stop,target=args.target,risk=args.risk)
    entry = bar_at(args.symbol,t)[1]*(1+side*SLIP)
    if not (0 < args.risk <= s['cash']*.01 and args.stop > 0 and args.target > 0
            and side*(entry-args.stop)>0 and side*(args.target-entry)>0):
        print('NO FILL: observed opening price violated submitted stop or target conditions')
        return
    stop_fill = args.stop*(1-side*SLIP)
    risk_per_unit = side*(entry-stop_fill)+FEE*(entry+stop_fill)
    qty = min(args.risk/risk_per_unit,2*s['cash']/entry)
    s['position'] = dict(symbol=args.symbol,side=side,entry=entry,qty=qty,stop=args.stop,target=args.target,
                         fee=qty*entry*FEE,open_ms=t,entry_time=clock(t),reason=args.reason,
                         risk=qty*risk_per_unit,funding=0.)
    print(f"OPEN {clock(t)} {args.symbol} {args.side} price={entry:.8g} stop={args.stop:g} target={args.target:g} risk={qty*risk_per_unit:.4f}")


def group(rows,n):
    blocks = []
    for row in rows:
        t,op,high,low,close,turnover,_ = row
        slot = t//(n*MIN)*(n*MIN)
        if not blocks or blocks[-1][0]!=slot:
            blocks.append([slot,op,high,low,close,turnover])
        else:
            b=blocks[-1]
            b[2],b[3],b[4],b[5]=max(b[2],high),min(b[3],low),close,b[5]+turnover
    return blocks


def screen(args):
    t = s['time']
    end = (t-tape['warm'])//MIN
    print(f"SCREEN {clock(t)} balance={s['cash']:.4f} days={len(s['days'])} status={s['days'][-1].get('status')}")
    if s['position']:
        p=s['position']
        c=bar_at(p['symbol'],t-MIN)[4]
        x=c*(1-p['side']*SLIP)
        pnl=p['side']*p['qty']*(x-p['entry'])-p['fee']-p['qty']*x*FEE+p['funding']
        print(f"POSITION {p['symbol']} entry={p['entry']:.8g} stop={p['stop']:g} target={p['target']:g} estimated_net={pnl:+.4f}")
    if not args.only:
        print('PAIR       CLOSE       15m%      1h%      4h%     24h%       day low      day high   vol/med15m')
        for symbol,(bars,_) in tape['data'].items():
            c=bars[end-1][4]
            changes=[100*(c/bars[end-n-1][4]-1) for n in (15,60,240,1440)]
            window=bars[end-max(1,min(1440,(t-s['day_origin'])//MIN)):end]
            vl=bars[end-315:end-15]
            volumes=[sum(x[5] for x in vl[i:i+15]) for i in range(0,len(vl),15)]
            ratio=sum(x[5] for x in bars[end-15:end])/max(1,median(volumes))
            ch=' '.join(f'{v:8.2f}' for v in changes)
            print(f'{symbol:10s} {c:11.6g} {ch} {min(x[3] for x in window):13.7g} {max(x[2] for x in window):13.7g} {ratio:8.2f}')
    for symbol in args.symbols:
        bars=tape['data'][symbol][0]
        print(f'{symbol}  M{args.minutes}  start open high low close turnover(USDT)')
        for b in group(bars[max(0,end-args.minutes*(args.count+1)):end],args.minutes)[-args.count:]:
            print(f'{clock(b[0])[5:16]}  '+ ' '.join(f'{v:.8g}' for v in b[1:5])+f' {b[5]:.0f}')


def plot(args):
    import matplotlib
    matplotlib.use('Agg')
    import matplotlib.pyplot as plt
    from matplotlib.patches import Rectangle
    t=s['time']
    end=(t-tape['warm'])//MIN
    fig,axes=plt.subplots(len(args.symbols),1,figsize=(10,2.1*len(args.symbols)+.6),squeeze=False)
    for ax,symbol in zip(axes[:,0],args.symbols):
        bars=tape['data'][symbol][0]
        candles=group(bars[max(0,end-args.minutes*(args.count+1)):end],args.minutes)[-args.count:]
        for i,(_,op,high,low,close,_) in enumerate(candles):
            color='#168878' if close>=op else '#c24b57'
            ax.vlines(i,low,high,color=color,linewidth=1)
            ax.add_patch(Rectangle((i-.31,min(op,close)),.62,max(abs(close-op),close*.00003),color=color))
        ax.set_xlim(-1,len(candles)); ax.set_title(f'{symbol}   M{args.minutes}   {clock(t)[:16]}',fontsize=11)
        marks=list(range(0,len(candles),max(1,len(candles)//6)))
        ax.set_xticks(marks,[clock(candles[i][0])[11:16] for i in marks]); ax.grid(alpha=.21)
    fig.tight_layout(); fig.savefig('/tmp/manual_chart_screen.png',dpi=115); plt.close(fig)


def init(t):
    return {'time':t,'day_origin':t,'cash':1000.,'position':None,
            'days':[{'date':clock(t)[:10],'start':1000.,'trades':[]}],'journal':[]}


def next_day(reason):
    if s['position'] is not None:
        raise ValueError('Close the open position first')
    day=s['days'][-1]
    note('конец дня',reason)
    day.update(end=s['cash'],status=day.get('status','finished'),review=reason)
    t=s['day_origin']+DAY
    if t < tape['end']:
        s.update(time=t,day_origin=t)
        s['days'].append({'date':clock(t)[:10],'start':s['cash'],'trades':[]})
    else:
        s['complete']=True


if __name__ == '__main__':
    parser=argparse.ArgumentParser()
    sub=parser.add_subparsers(dest='command',required=True)
    reset=sub.add_parser('init')
    reset.add_argument('--tape-checksum',action='store_true')
    for verb in ('screen','plot'):
        p=sub.add_parser(verb); p.add_argument('symbols',nargs='*'); p.add_argument('-m','--minutes',type=int,default=15)
        p.add_argument('-n','--count',type=int,default=8); p.add_argument('--only',action='store_true')
    p=sub.add_parser('go'); p.add_argument('time'); p.add_argument('reason')
    p=sub.add_parser('open'); p.add_argument('symbol'); p.add_argument('side',choices=('long','short'))
    p.add_argument('stop',type=float); p.add_argument('target',type=float); p.add_argument('risk',type=float); p.add_argument('reason')
    for verb in ('close','day'):
        p=sub.add_parser(verb); p.add_argument('reason')
    sub.add_parser('journal')
    args=parser.parse_args()
    tape=json.loads(gzip.decompress(TAPE.read_bytes()))
    if args.command=='init':
        if STATE.exists():
            raise SystemExit('Existing journal. Replay initialization is immutable.')
        s=init(tape['start']); save()
        if args.tape_checksum:
            print('Source SHA256',hashlib.sha256(TAPE.read_bytes()).hexdigest())
    else:
        s=json.loads(STATE.read_text())
        if args.command=='journal':
            print(json.dumps(s,ensure_ascii=False,indent=2))
        elif args.command=='screen':
            screen(args)
        elif args.command=='plot':
            plot(args)
        else:
            if s.get('complete'):
                raise SystemExit('Replay is complete.')
            if args.command=='go':
                to=parse_clock(args.time)
                note('следующее наблюдение',args.reason,until=clock(to)); roll(to)
                print('AT',clock(s['time']))
            elif args.command=='open':
                enter(args)
            elif args.command=='close':
                note('ручной выход',args.reason); market_close(args.reason)
            elif args.command=='day':
                next_day(args.reason)
                print('COMPLETE' if s.get('complete') else 'NEXT DAY '+clock(s['time']))
            save()
