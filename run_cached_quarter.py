#!/usr/bin/env python3
"""Offline continuous-quarter replay using the frozen server candle caches.

No network, no server mutation and no parameter changes. Cached monthly
events are NEVER consumed: raw candles are merged, overlap-checked and all
signals regenerated with the exact frozen elliott_mtf.py. Primary and cold-
start comparisons are BEFORE FUNDING, since monthly funding caches cover
only the old monthly signal symbols. No incomplete rates are called clean.
"""
from __future__ import annotations

import argparse
import csv
import gzip
import hashlib
import io
import json
import math
import re
import statistics
import struct
import time
import zipfile
from collections import Counter, defaultdict
from dataclasses import asdict
from datetime import datetime, timezone
from pathlib import Path

import elliott_mtf as engine

FROZEN_ENGINE_SHA256='0e75904833486a1822158130df4adfe7a671e17fb39e5999753a0e88b4f781ed'
HOUR=3600000
DAY=24*HOUR
MONTHS=('2026-09','2026-10','2026-11')
VARIANTS=('G2','G1','G3')
COST_STRESS='G2_double_costs'


def fixed_continuous_configs():
    """Prespecified protocol comparison, never a search for a winner."""
    return {**{v:engine.Config(variant=v) for v in VARIANTS},
            COST_STRESS:engine.Config(variant='G2',fee=.00110,slip=.00070)}


def ms(text):
    return int(datetime.fromisoformat(text.replace('Z','+00:00')).timestamp()*1000)


WARMUP_START=ms('2026-08-22T00:00:00Z')
QUARTER_START=ms('2026-09-01T00:00:00Z')
QUARTER_END=ms('2026-12-01T00:00:00Z')
FRESH_START=ms('2026-11-22T00:00:00Z')
BOUNDS={m:(ms(m+'-01T00:00:00Z'),ms(n+'-01T00:00:00Z'))
        for m,n in zip(MONTHS,('2026-10','2026-11','2026-12'))}


def canonical_bytes(value):
    return json.dumps(value,ensure_ascii=False,sort_keys=True,separators=(',',':'),allow_nan=False).encode()


def canonical_digest(value):
    return hashlib.sha256(canonical_bytes(value)).hexdigest()


def save_json(path,value):
    path.parent.mkdir(parents=True,exist_ok=True)
    temp=path.with_suffix(path.suffix+'.part')
    temp.write_bytes(canonical_bytes(value));temp.replace(path)


def save_csv(path,rows):
    keys=list(dict.fromkeys(k for r in rows for k in r)) or ['no_rows']
    with path.open('w',encoding='utf-8',newline='') as f:
        writer=csv.DictWriter(f,keys);writer.writeheader()
        for r in rows:
            writer.writerow({k:canonical_bytes(v).decode() if isinstance(v,(dict,list,tuple)) else v for k,v in r.items()})


def checked_row(row):
    if not isinstance(row,(list,tuple)) or len(row)!=6:
        raise ValueError('canonical candle must have six columns')
    t=int(row[0])
    if t!=row[0] or t%HOUR:
        raise ValueError('noninteger/misaligned candle time')
    values=tuple(float(x) for x in row[1:])
    if not all(math.isfinite(x) for x in values):raise ValueError('nonfinite OHLC/turnover')
    o,h,l,c,turnover=values
    if min(o,h,l,c)<=0 or h<max(o,l,c) or l>min(o,h,c) or turnover<0:
        raise ValueError('invalid OHLC/turnover')
    return (t,*values)


def same_ieee_row(a,b):
    return a[0]==b[0] and struct.pack('>5d',*a[1:])==struct.pack('>5d',*b[1:])


def merge_payloads(items,universe=None):
    """Merge raw monthly caches; conflicts/gaps exclude the WHOLE symbol.

    items is an iterable of (ZIP member name, parsed cache dictionary).
    No trade outcome, event cache or P&L is read. Available contiguous partial
    histories remain included and visibly left-censored, not silently called
    complete-quarter histories. Metadata does not rank/filter symbols.
    """
    merged={};source_months=defaultdict(set);files=[];bad=defaultdict(list)
    duplicate_rows=0;per_month=Counter();source_symbols=set();all_conflicts=[]
    for name,payload in items:
        match=re.fullmatch(r'cache/(2026-(?:09|10|11))/([A-Z0-9_]+USDT)\.json\.gz',name)
        if not match:raise ValueError('Unexpected candle cache member: '+name)
        month,symbol=match.groups();source_symbols.add(symbol);per_month[month]+=1
        try:
            if payload.get('symbol')!=symbol:raise ValueError('cache symbol differs from filename')
            if payload.get('category')!='linear' or str(payload.get('interval'))!='60':
                raise ValueError('cache is not H1 linear')
            raw=payload['bars']
            if canonical_digest(raw)!=payload['input_sha256']:raise ValueError('cached raw-candle hash mismatch')
            a=int(payload['start_inclusive_ms']);b=int(payload['end_exclusive_ms'])
            if a%HOUR or b%HOUR or b<=a:raise ValueError('misaligned source cache bounds')
            rows=[checked_row(x) for x in raw]
            if not rows or len(rows)!=(b-a)//HOUR or any(r[0]!=a+i*HOUR for i,r in enumerate(rows)):
                raise ValueError('source cache range incomplete/misaligned')
            dest=merged.setdefault(symbol,{})
            for row in rows:
                t=row[0]
                if not WARMUP_START<=t<QUARTER_END:continue
                if t in dest:
                    if not same_ieee_row(dest[t],row):
                        conflict={'symbol':symbol,'timestamp':t,'month':month,'member':name,
                                  'previous':list(dest[t]),'incoming':list(row)}
                        if len(all_conflicts)<100:all_conflicts.append(conflict)
                        bad[symbol].append({'reason':'conflicting_overlap','timestamp':t,'member':name})
                    else:duplicate_rows+=1
                else:dest[t]=row
            source_months[symbol].add(month)
            files.append({'path':name,'symbol':symbol,'month':month,'source_rows':len(rows),
                          'source_start':a,'source_end_exclusive':b,'input_sha256':payload['input_sha256'],
                          'fetched_at_utc':payload.get('fetched_at_utc')})
        except (KeyError,TypeError,ValueError,OverflowError) as exc:
            bad[symbol].append({'reason':'invalid_source_cache','member':name,'detail':str(exc)})
    metadata={r['symbol']:r for r in (universe or {}).get('instruments',[])}
    frames={};coverage={}
    for symbol in sorted(source_symbols):
        rows=sorted(merged.get(symbol,{}).values())
        if bad[symbol]:continue
        if not rows or rows[-1][0]<QUARTER_START:
            bad[symbol].append({'reason':'no_test_quarter_bars'});continue
        gaps=[(left[0],right[0]) for left,right in zip(rows,rows[1:]) if right[0]-left[0]!=HOUR]
        if gaps:
            bad[symbol].append({'reason':'internal_gap_after_merge','gap_count':len(gaps),'examples':gaps[:10]});continue
        item=metadata.get(symbol,{})
        launch=int(item.get('launch_time_ms') or 0)
        # Older-than-source or unknown launch means an unobserved prior path.
        # A truly new listing may have no earlier path, but ATR initialization
        # and finite history still limit its available parent structures.
        left_censored=not launch or launch<rows[0][0]
        coverage[symbol]={'first_bar':rows[0][0],'last_bar':rows[-1][0],'bars':len(rows),
                          'months_with_raw_cache':sorted(source_months[symbol]),
                          'launch_time_ms':launch or None,'delivery_time_ms':item.get('delivery_time_ms'),
                          'left_censored_history':left_censored,
                          'history_before_september_days':max(0,(QUARTER_START-rows[0][0])/DAY),
                          'history_before_november_days':max(0,(BOUNDS['2026-11'][0]-rows[0][0])/DAY),
                          'merged_input_sha256':canonical_digest(rows)}
        frames[symbol]=[engine.Bar(*row) for row in rows]
    exclusions=[{'symbol':s,'reasons':bad[s]} for s in sorted(bad) if bad[s]]
    report={'source_symbols':len(source_symbols),'included_symbols':len(frames),
            'excluded_symbols':len(exclusions),'cache_file_count_by_month':dict(per_month),
            'identical_overlap_rows_deduplicated':duplicate_rows,'conflict_examples':all_conflicts,
            'exclusions':exclusions,'sources':files,'coverage_by_symbol':coverage,
            'total_merged_bars':sum(len(v) for v in frames.values()),
            'overlap_rule':'timestamp plus IEEE754 bytes of all five canonical numeric columns',
            'exclusion_rule':'whole symbol on any invalid cache, conflicting overlap or internal gap; independent of P&L',
            'initial_left_edge':'2026-08-22, prior history unavailable; September warmup at most 10 days',
            'newer_history_note':'November has up to 71 days before November 1, but histories remain finitely left-censored'}
    return frames,report


class BundleReader:
    def __init__(self,path):
        self.path=Path(path);self.archive=zipfile.ZipFile(self.path)
        names=self.archive.namelist()
        if len(names)!=len(set(names)):raise ValueError('Duplicate member names in bundle')
        self.names=set(names)
        self.bundle=self.json('bundle_manifest.json',verify=False)
        self.hashes={r['path']:r['sha256'] for r in self.bundle.get('files',[])}
        self.manifest=self.json('manifest.json')
        self.universe=self.json('universe.json')
        if self.bundle.get('engine_sha256')!=FROZEN_ENGINE_SHA256 or self.manifest.get('engine_sha256')!=FROZEN_ENGINE_SHA256:
            raise ValueError('Bundle engine differs from frozen engine')
        if not self.manifest.get('complete') or any(not self.manifest.get('periods',{}).get(m,{}).get('complete') for m in MONTHS):
            raise ValueError('All three monthly jobs must be complete before quarter replay')
        if 'source/elliott_mtf.py' in self.names:
            if hashlib.sha256(self.raw('source/elliott_mtf.py')).hexdigest()!=FROZEN_ENGINE_SHA256:
                raise ValueError('Bundled source engine hash mismatch')

    def raw(self,name,verify=True):
        raw=self.archive.read(name)
        if verify:
            expected=self.hashes.get(name)
            if expected is None or hashlib.sha256(raw).hexdigest()!=expected:
                raise ValueError('Bundle file hash mismatch/missing: '+name)
        return raw

    def json(self,name,verify=True):
        raw=self.raw(name,verify)
        return json.loads(gzip.decompress(raw) if name.endswith('.gz') else raw)

    def candle_items(self):
        for name in sorted(self.names):
            if re.fullmatch(r'cache/(2026-(?:09|10|11))/[A-Z0-9_]+USDT\.json\.gz',name):
                yield name,self.json(name)

    def funding_caches(self):
        available={};errors=[]
        for name in sorted(self.names):
            match=re.fullmatch(r'funding_cache/(2026-(?:09|10|11))/([A-Z0-9_]+USDT)\.json\.gz',name)
            if not match:continue
            month,symbol=match.groups()
            try:
                payload=self.json(name);records={int(k):float(v) for k,v in payload['records'].items()}
                if canonical_digest(records)!=payload['input_sha256']:raise ValueError('funding records hash mismatch')
                a,b=BOUNDS[month]
                if payload['start_inclusive_ms']!=a or payload['end_exclusive_ms']!=b:
                    raise ValueError('funding month coverage bounds mismatch')
                if any(not a<=t<b or not math.isfinite(v) for t,v in records.items()):raise ValueError('invalid funding record')
                available[(month,symbol)]={'records':len(records),'input_sha256':payload['input_sha256'],
                                            'api_range_paginated':payload.get('api_range_paginated',False),
                                            'historical_schedule_completeness_proven':False}
            except (KeyError,TypeError,ValueError) as exc:errors.append({'member':name,'reason':str(exc)})
        return available,errors


def save_replay(folder,result):
    folder.mkdir(parents=True,exist_ok=True)
    save_json(folder/'summary.json',result['summary']);save_json(folder/'diagnostics.json',result['diagnostics'])
    for name in('trades','fills','equity','monthly'):save_csv(folder/(name+'.csv'),result[name])


def add_monthly_costs(result):
    """Actual modeled fill fees by month, including entry fees on open trades."""
    fees=defaultdict(float)
    for fill in result['fills']:fees[engine.iso(fill['bar_start'])[:7]]+=fill['fee']
    for row in result['monthly']:
        row['fees_usdt']=fees[row['month']]
        row['funding_status']='before_funding'


def compact_summary(summary):
    return {key:summary[key] for key in ('variant','initial_equity','final_equity','return_pct',
            'max_drawdown_close_pct','trade_stats','long_stats','short_stats','funding_status',
            'funding_cashflow','fees_per_fill','adverse_slippage_per_fill','forced_data_end_stats',
            'forced_sample_end_stats')}


def origin_coverage(symbol,bars,records):
    """Signal-origin coverage, not a claim that missing prehistory is absent."""
    first={}
    parent=engine.resample(bars,240,60)
    for degree in engine.DEGREES:
        pivots=engine.directional_changes(parent,240,degree)
        if pivots:first[degree]=pivots[0]
    rows=[]
    for event in records:
        if event['kind']!='entry' or not QUARTER_START<=event['entry_time']<QUARTER_END:continue
        origin=event['parent_pivots'][0];month=engine.iso(event['entry_time'])[:7]
        seed=first.get(event['parent_degree'])
        is_first=(seed is not None and seed.extreme_time==origin['extreme_time']
                  and seed.kind==origin['kind'] and seed.price==origin['price'])
        rows.append({'symbol':symbol,'side':event['side'],'setup_id':event['setup_id'],
                     'known_at':event['known_at'],'entry_time':event['entry_time'],'month':month,
                     'parent_degree':event['parent_degree'],'parent_origin_time':origin['extreme_time'],
                     'parent_origin_known_at':origin['known_at'],'source_first_bar':bars[0].t,
                     'parent_origin_is_first_confirmed_DC_pivot':is_first,
                     'parent_origin_precedes_monthly_10day_warmup':origin['extreme_time']<BOUNDS[month][0]-10*DAY,
                     'parent_origin_age_days_at_signal':(event['known_at']-origin['extreme_time'])/DAY,
                     'history_available_days_at_signal':(event['known_at']-bars[0].t)/DAY})
    return rows


def fresh_mtm_slice(result):
    curve=result['equity']
    anchors=[r for r in curve if r['time']<=FRESH_START]
    if not anchors:raise ValueError('No continuous MTM anchor before November 22')
    anchor=anchors[-1];tail=[r for r in curve if FRESH_START<=r['bar_start']<QUARTER_END]
    if not tail:raise ValueError('No November 22-30 observations')
    ending=tail[-1]['equity'];starting=anchor['equity']
    closed=[t for t in result['trades'] if FRESH_START<=t['exit_bar_start']<QUARTER_END]
    return {'period':'2026-11-22 through 2026-11-30 UTC','state':'continuous quarter; no balance, pivot or position reset',
            'start_equity':starting,'end_equity':ending,'pnl_mtm':ending-starting,
            'return_pct':100*(ending/starting-1),'anchor_time':anchor['time'],
            'positions_carried_into_slice':anchor['open_positions'],'closed_trades_in_slice':len(closed),
            'funding_status':'before_funding','curve':tail}


def funding_coverage(result,available):
    required=set()
    for trade in result['trades']:
        for month,(a,b) in BOUNDS.items():
            if trade['entry_time']<b and trade['exit_time']>a:required.add((month,trade['symbol']))
    missing=sorted(required-set(available))
    return {'primary_results':'before_funding; no funding applied to any replay',
            'required_held_symbol_months':len(required),'available_held_symbol_months':len(required&set(available)),
            'missing_held_symbol_months':[{'month':m,'symbol':s} for m,s in missing],
            'cached_records_for_required_symbol_months':sum(available[k]['records'] for k in required&set(available)),
            'status':'incomplete' if missing else 'cached records available; historical schedule still unverified',
            'partial_cashflow_diagnostic':'not applied, to keep continuous/cold-start comparisons consistently before funding',
            'historical_schedule_completeness_proven':False}


def main(argv=None):
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--bundle',type=Path,required=True,help='Completed server research_bundle.zip')
    parser.add_argument('--output',type=Path,required=True)
    args=parser.parse_args(argv)
    code=Path(engine.__file__).read_bytes()
    if hashlib.sha256(code).hexdigest()!=FROZEN_ENGINE_SHA256:raise ValueError('Local engine is not the frozen version')
    args.output.mkdir(parents=True,exist_ok=True);started=time.monotonic()
    source=BundleReader(args.bundle)
    frames,merge=merge_payloads(source.candle_items(),source.universe)
    save_json(args.output/'merge_manifest.json',merge)
    if not frames:raise ValueError('No usable merged symbols')
    funding,funding_errors=source.funding_caches()
    save_json(args.output/'funding_cache_inventory.json',{'available':[dict(v,month=m,symbol=s) for (m,s),v in sorted(funding.items())],
                                                        'errors':funding_errors,'applied':False})
    events={};funnel={};origins=[];entry_rows=[]
    for i,(symbol,bars) in enumerate(sorted(frames.items()),1):
        events[symbol]=[];funnel[symbol]={}
        for side in(1,-1):
            records,diag=engine.generate_signals(bars,240,60,side)
            events[symbol].extend(records);funnel[symbol][str(side)]=diag['counts']
        origins.extend(origin_coverage(symbol,bars,events[symbol]))
        entry_rows.extend(dict(e,symbol=symbol) for e in events[symbol]
                          if e['kind']=='entry' and QUARTER_START<=e['entry_time']<QUARTER_END)
        if i%25==0 or i==len(frames):
            print(json.dumps({'phase':'regenerate_continuous_events','processed':i,'total':len(frames),
                              'elapsed_seconds':round(time.monotonic()-started,2)}),flush=True)
    save_json(args.output/'signal_funnel_by_symbol.json',funnel)
    save_csv(args.output/'continuous_entry_events.csv',entry_rows)
    save_csv(args.output/'parent_origin_coverage.csv',origins)
    origin_stats={}
    for month in MONTHS:
        rs=[r for r in origins if r['month']==month];ages=[r['parent_origin_age_days_at_signal'] for r in rs]
        origin_stats[month]={'entry_setups':len(rs),
                             'origin_precedes_monthly_10day_warmup':sum(r['parent_origin_precedes_monthly_10day_warmup'] for r in rs),
                             'origin_is_first_confirmed_DC_pivot':sum(r['parent_origin_is_first_confirmed_DC_pivot'] for r in rs),
                             'parent_origin_age_days_min':min(ages) if ages else None,
                             'parent_origin_age_days_median':statistics.median(ages) if ages else None,
                             'parent_origin_age_days_max':max(ages) if ages else None}
    save_json(args.output/'parent_origin_coverage_summary.json',{
        'by_month':origin_stats,'left_censored_source_symbols':sum(r['left_censored_history'] for r in merge['coverage_by_symbol'].values()),
        'warning':'Origins outside available prehistory cannot be reconstructed or counted as observed. First-pivot flag is a visible initialization-risk proxy, not a proof of complete wave ancestry.',
        'september':'Only 10 days of initial history; initial state still left-censored',
        'november':'Up to 71 days before November 1, 101 days total by December 1; listing-specific shorter histories remain explicit'})
    summaries={};continuous_months={};fresh={};funding_reports={};stress_summary=None
    continuous_configs=fixed_continuous_configs()
    for label,cfg in continuous_configs.items():
        result=engine.replay(frames,events,cfg,QUARTER_START,QUARTER_END-HOUR,60,None)
        result['summary'].update({'comparison':'continuous quarter, no month-boundary reset',
                                  'engine_sha256':FROZEN_ENGINE_SHA256,'funding_applied':False,
                                  'result_label':label,'primary_result':label=='G2',
                                  'diagnostic_only':label!='G2',
                                  'cost_scenario':'double modeled fee and slippage' if label==COST_STRESS else 'standard'})
        add_monthly_costs(result)
        save_replay(args.output/'continuous'/label,result)
        if label==COST_STRESS:stress_summary=result['summary']
        else:summaries[label]=result['summary']
        continuous_months[label]=result['monthly']
        slice_=fresh_mtm_slice(result);save_csv(args.output/'continuous'/label/'fresh_nov22_30_equity.csv',slice_.pop('curve'))
        fresh[label]=slice_;funding_reports[label]=funding_coverage(result,funding)
    save_json(args.output/'fresh_nov22_30_continuous_mtm.json',fresh)
    save_json(args.output/'continuous_funding_coverage.json',funding_reports)
    # Recompute cold starts with the SAME merged raw source, before funding.
    # This isolates the stated history/state reset convention; original cloud
    # outputs may include funding and are retained separately for reference.
    comparison=[];cold_summaries={}
    for month,(a,b) in BOUNDS.items():
        cold_frames={s:[x for x in bs if a-10*DAY<=x.t<b] for s,bs in frames.items()
                     if bs[-1].t>=a and bs[0].t<b}
        cold_events={}
        for symbol,bars in cold_frames.items():
            cold_events[symbol]=[]
            for side in(1,-1):cold_events[symbol].extend(engine.generate_signals(bars,240,60,side)[0])
        for variant in VARIANTS:
            result=engine.replay(cold_frames,cold_events,engine.Config(variant=variant),a,b-HOUR,60,None)
            result['summary'].update({'comparison':'monthly cold start; independent initial1000; 10-day warmup',
                                      'engine_sha256':FROZEN_ENGINE_SHA256,'funding_applied':False})
            add_monthly_costs(result)
            save_replay(args.output/'monthly_coldstart'/month/variant,result)
            cold_summaries[month+':'+variant]=result['summary']
            cont=next(r for r in continuous_months[variant] if r['month']==month)
            comparison.append({'month':month,'variant':variant,'primary':variant=='G2',
                               'continuous_start_equity':cont['start_equity'],'continuous_end_equity':cont['end_equity'],
                               'continuous_pnl_mtm':cont['pnl_mtm'],'continuous_return_pct':cont['return_pct'],
                               'continuous_closed_trades':cont['closed_trades'],
                               'continuous_fees_usdt':cont['fees_usdt'],
                               'coldstart_start_equity':1000,'coldstart_end_equity':result['summary']['final_equity'],
                               'coldstart_return_pct':result['summary']['return_pct'],
                               'coldstart_closed_trades':result['summary']['trade_stats']['trades'],
                               'coldstart_fees_usdt':result['summary']['trade_stats']['fees'],
                               'funding_status':'both before funding','comparison_note':'state/history/balance reset differs; no winning convention selected'})
        print(json.dumps({'phase':'coldstart_comparison_complete','month':month,'symbols':len(cold_frames),
                          'elapsed_seconds':round(time.monotonic()-started,2)}),flush=True)
    save_csv(args.output/'continuous_vs_monthly_coldstart.csv',comparison)
    save_json(args.output/'all_summaries.json',{'continuous':summaries,'monthly_coldstart':cold_summaries,
                                             'continuous_cost_stress':stress_summary,
                                             'stress_tests':{COST_STRESS:{**stress_summary,
                                                 'monthly_mtm':continuous_months[COST_STRESS],
                                                 'fresh_nov22_30_mtm':fresh[COST_STRESS]}},
                                             'fresh_continuous_mtm':fresh,'comparison':comparison})
    compact_continuous={}
    for label,summary in [*summaries.items(),(COST_STRESS,stress_summary)]:
        coverage=funding_reports[label]
        compact_continuous[label]={**compact_summary(summary),'primary_result':label=='G2',
                                   'diagnostic_only':label!='G2','monthly_mtm':continuous_months[label],
                                   'fresh_nov22_30_mtm':fresh[label],
                                   'funding_coverage':{key:coverage[key] for key in(
                                       'primary_results','required_held_symbol_months','available_held_symbol_months',
                                       'cached_records_for_required_symbol_months','status','historical_schedule_completeness_proven')},
                                   'missing_funding_symbol_months_count':len(coverage['missing_held_symbol_months']),
                                   'missing_funding_examples':coverage['missing_held_symbol_months'][:10]}
    save_json(args.output/'report_comparison.json',{
        'engine_sha256':FROZEN_ENGINE_SHA256,'primary':'G2','no_champion_selected':True,
        'funding_status':'all comparable replays before funding; no partial rates mixed in',
        'coverage':{key:merge[key] for key in('source_symbols','included_symbols','excluded_symbols','total_merged_bars')},
        'initial_state_limitation':'September still has only 10-day warmup; November has up to 71 days prior history',
        'continuous':compact_continuous,
        'stress_tests':{COST_STRESS:compact_continuous[COST_STRESS]},
        'monthly_coldstart':{key:compact_summary(value) for key,value in cold_summaries.items()},
        'continuous_vs_coldstart':comparison,'parent_origin_coverage_by_month':origin_stats,
        'cost_stress':{'label':COST_STRESS,'diagnostic_only':True,'scope':'continuous quarter only',
                       'fee_per_fill':.00110,'adverse_slippage_per_fill':.00070,
                       'all_other_parameters_identical_to_G2':True,
                       'predeclared':'same double-cost scenario as original protocol/local pilot; not tuned to quarter P&L'}})
    cloud_refs={}
    for month in MONTHS:
        for variant in VARIANTS:
            name=f'{month}_final_{variant}_summary.json'
            if name in source.names:cloud_refs[month+':'+variant]=source.json(name)
    save_json(args.output/'original_cloud_coldstart_reference.json',cloud_refs)
    bundle_hash=hashlib.sha256()
    with args.bundle.open('rb') as f:
        while block:=f.read(1024*1024):bundle_hash.update(block)
    save_json(args.output/'run_manifest.json',{
        'engine_sha256':FROZEN_ENGINE_SHA256,'runner_sha256':hashlib.sha256(Path(__file__).read_bytes()).hexdigest(),
        'source_bundle':str(args.bundle),'source_bundle_sha256':bundle_hash.hexdigest(),
        'source_bundle_created_at_utc':source.bundle.get('created_at_utc'),
        'all_three_source_periods_complete':True,'warmup_start':WARMUP_START,'start':QUARTER_START,'end_exclusive':QUARTER_END,
        'parent_minutes':240,'child_minutes':60,'directions':[1,-1],'variants':list(VARIANTS),'primary':'G2',
        'configs':{label:asdict(cfg) for label,cfg in continuous_configs.items()},
        'cost_stress':{'label':COST_STRESS,'diagnostic_only':True,'primary_G2_unchanged':True,
                       'fee':.00110,'slip':.00070,'scope':'continuous quarter only'},
        'symbols':len(frames),'merged_bars':merge['total_merged_bars'],'funding_applied':False,
        'state':'no month-boundary signal/pivot/position/balance reset in primary quarter',
        'monthly_comparison':'same merged data source; independent 1000 per month, 10-day warmup; before funding',
        'source_event_caches':'NEVER read or reused','no_parameter_changes':True,
        'limitations':['Initial September state has only 10-day warmup and earlier history is missing',
                       'Current API universe remains historically incomplete / survivorship-biased',
                       'Internal gaps/conflicts exclude entire instruments, with explicit reasons',
                       'Data-end closures are retrospective censoring conventions, not causal author exits',
                       'All primary results are before funding; partial monthly funding caches are not called complete'],
        'complete':True,'elapsed_seconds':time.monotonic()-started})
    print(json.dumps({'complete':True,'output':str(args.output),'symbols':len(frames),
                      'elapsed_seconds':round(time.monotonic()-started,2)}),flush=True)


if __name__=='__main__':main()
