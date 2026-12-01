#!/usr/bin/env python3
"""Offline pilot only: ten saved H1 symbols and separate BTC/ETH M1.

All G1/G2/G3 rules are fixed before this runner opens any P&L. Local coverage
is not all Bybit. Server adapter separately broadens the market universe.
"""
import argparse
import csv
import gzip
import hashlib
import json
import time
from dataclasses import asdict
from datetime import datetime
from pathlib import Path

from elliott_mtf import Bar, Config, generate_signals, replay

HERE=Path(__file__).resolve().parent


def stamp(s):
    return int(datetime.fromisoformat(s.replace('Z','+00:00')).timestamp()*1000)


def load(paths):
    out=[]
    for path in paths:
        opener=gzip.open if path.suffix=='.gz' else open
        with opener(path,'rt',encoding='utf-8',newline='') as f:
            for r in csv.DictReader(f):
                t=int(r['time_ms']) if 'time_ms'in r else stamp(r['time'])
                out.append(Bar(t,*(float(r[k]) for k in ('open','high','low','close','turnover'))))
    out.sort(key=lambda b:b.t)
    return out


def csvwrite(path,rows):
    if not rows:
        path.write_text('no_records\n',encoding='utf-8');return
    keys=list(dict.fromkeys(k for row in rows for k in row))
    with path.open('w',encoding='utf-8',newline='') as f:
        w=csv.DictWriter(f,keys);w.writeheader()
        for row in rows:
            w.writerow({k:json.dumps(v,ensure_ascii=False,separators=(',',':')) if isinstance(v,(dict,list)) else v for k,v in row.items()})


def save_run(dest,result):
    dest.mkdir(parents=True,exist_ok=True)
    (dest/'summary.json').write_text(json.dumps(result['summary'],ensure_ascii=False,indent=2),encoding='utf-8')
    (dest/'diagnostics.json').write_text(json.dumps(result['diagnostics'],ensure_ascii=False,indent=2),encoding='utf-8')
    for name in('trades','fills','equity','monthly'):csvwrite(dest/(name+'.csv'),result[name])


def main():
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument('--h1-data',type=Path,default=Path('/Users/admin/Downloads/smart_trader_4_0/data'))
    p.add_argument('--m1-data',type=Path,default=Path('/Users/admin/Downloads/smart_scalper_lab/minute_data'))
    p.add_argument('--output',type=Path,default=HERE/'pilot_results')
    p.add_argument('--dataset',choices=['h1','btc','eth','all'],default='all')
    args=p.parse_args();args.output.mkdir(parents=True,exist_ok=True)
    data=[]
    if args.dataset in('h1','all'):
        paths=sorted(args.h1_data.glob('*USDT_60.csv'))
        data.append(('h4_h1_10coins',{x.stem.rsplit('_',1)[0]:load([x]) for x in paths},240,60,
                     [('development','2025-09-01T00:00:00Z','2026-02-28T23:00:00Z'),
                      ('validation','2026-03-01T00:00:00Z','2026-05-31T23:00:00Z'),
                      ('retrospective','2026-06-01T00:00:00Z','2026-11-20T23:00:00Z')],paths))
    for name,symbol in [('btc','BTCUSDT'),('eth','ETHUSDT')]:
        if args.dataset not in(name,'all'):continue
        paths=sorted((args.m1_data/symbol).glob('*.csv.gz'))
        if not paths:continue
        windows=([('development','2026-08-11T00:00:00Z','2026-08-31T23:59:00Z'),
                  ('validation','2026-09-01T00:00:00Z','2026-09-30T23:59:00Z'),
                  ('retrospective','2026-10-01T00:00:00Z','2026-11-21T23:59:00Z')]
                 if name=='btc'else [('independent_replication','2026-08-11T00:00:00Z','2026-10-07T23:59:00Z')])
        data.append(('m7_m1_'+name,{symbol:load(paths)},7,1,windows,paths))
    allresults=[]
    for name,frames,parent,child,windows,paths in data:
        d=args.output/name;d.mkdir(exist_ok=True)
        started=time.monotonic();events={};diagnostics={};entryrows=[];snapshots=[]
        for symbol,bars in sorted(frames.items()):
            events[symbol]=[]
            for side in(1,-1):
                records,diag=generate_signals(bars,parent,child,side)
                events[symbol].extend(records);diagnostics[f'{symbol}:{side}']=diag
                entryrows.extend(dict(e,symbol=symbol) for e in records if e['kind']=='entry')
                snapshots.extend(dict(e,symbol=symbol,side=side) for e in diag['snapshots'])
            print(json.dumps({'dataset':name,'symbol':symbol,'entry_events':sum(e['kind']=='entry' for e in events[symbol]),'elapsed_seconds':round(time.monotonic()-started,2)}),flush=True)
        snapshots.sort(key=lambda x:(x['known_at'],x['symbol'],x['side']))
        csvwrite(d/'entry_signals.csv',entryrows)
        (d/'signal_diagnostics.json').write_text(json.dumps(diagnostics,ensure_ascii=False,indent=2),encoding='utf-8')
        (d/'causal_snapshots_first20.json').write_text(json.dumps(snapshots[:20],ensure_ascii=False,indent=2),encoding='utf-8')
        manifest={'scope':'LOCAL PILOT, not all Bybit','parent_minutes':parent,'child_minutes':child,
                  'base_bucket_anchor':'Unix epoch UTC','symbols':sorted(frames),
                  'inputs':[{'path':str(x),'sha256':hashlib.sha256(x.read_bytes()).hexdigest()} for x in paths],
                  'code_sha256':hashlib.sha256((HERE/'elliott_mtf.py').read_bytes()).hexdigest(),
                  'windows':windows,'fixed_config':asdict(Config()),
                  'features':{'ATR_degrees':[1,2,4],'ATR_length':20,'ABC_hard_filter':False},
                  'funding':'Unavailable: all returns before funding','shorts':'Symmetric research extension',
                  'monthly_windows':'Window-specific independent initial1000; do not compound window results'}
        (d/'manifest.json').write_text(json.dumps(manifest,ensure_ascii=False,indent=2),encoding='utf-8')
        for window,start,end in windows:
            for variant in('G2','G1','G3'):
                result=replay(frames,events,Config(variant=variant),stamp(start),stamp(end),child)
                save_run(d/(window+'_'+variant),result)
                allresults.append({'dataset':name,'window':window,**result['summary']})
            # Predeclared stress: only main G2, double both modeled costs.
            result=replay(frames,events,Config(variant='G2',fee=.0011,slip=.0007),stamp(start),stamp(end),child)
            save_run(d/(window+'_G2_double_costs'),result)
            allresults.append({'dataset':name,'window':window,'cost_scenario':'double',**result['summary']})
        print(json.dumps({'dataset_complete':name,'elapsed_seconds':round(time.monotonic()-started,2)}),flush=True)
    (args.output/'all_summaries.json').write_text(json.dumps(allresults,ensure_ascii=False,indent=2),encoding='utf-8')


if __name__=='__main__':main()
