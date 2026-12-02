"""Earlier HYPEUSDT validation of frozen long-only pullback rules, no tuning."""
import hashlib
import json

from veles_trend_research import fetch, trend_events, pullback_replay, progress, state, state_lock, serve, stamp, MIN, log

MONTHS = ('2026-06','2026-07','2026-08')
BOUNDS = tuple(stamp(month + '-01') for month in (*MONTHS,'2026-09'))
WARM = stamp('2026-05-20')
SYMBOL = 'HYPEUSDT'

def validate():
    with state_lock:
        state['phase']='running'
        state['experiment']='hype_earlier_validation'
    progress(SYMBOL, phase='download')
    try:
        bars,rates=fetch(SYMBOL,WARM,BOUNDS[0],BOUNDS[-1])
        progress(SYMBOL, phase='replay')
        _,signals=trend_events(bars)
        result={
            'period': 'June through August 2026 UTC', 'symbol':SYMBOL,
            'candles':(BOUNDS[-1]-BOUNDS[0])//MIN, 'funding_records':len(rates),
            'data_sha256':hashlib.sha256(json.dumps(bars,separators=(',',':'),allow_nan=False).encode()).hexdigest(),
            'long':pullback_replay(bars,rates,signals,side_filter=1,months=MONTHS,bounds=BOUNDS),
            'long_double_cost':pullback_replay(bars,rates,signals,side_filter=1,cost_multiplier=2,months=MONTHS,bounds=BOUNDS),
        }
    except Exception as exc:
        progress(SYMBOL,phase='failed',error=str(exc))
        with state_lock:
            state['phase']='incomplete'
        log('VELES_HYPE_FAILED',{'error':str(exc)})
        return
    progress(SYMBOL,phase='complete')
    with state_lock:
        state['results'][SYMBOL]=result
        state['phase']='complete'
    log('VELES_HYPE_VALIDATION',result)

def run():
    serve(validate)
