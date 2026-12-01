"""Real-data prefix causality validation; no parameter selection."""
import hashlib
import json
from pathlib import Path

import elliott_mtf as e
from run_local_pilot import load


def main():
    checks=[]
    for label,paths,parent,child in [
        ('H1_BTC',[Path('/Users/admin/Downloads/smart_trader_4_0/data/BTCUSDT_60.csv')],240,60),
        ('M1_BTC',sorted(Path('/Users/admin/Downloads/smart_scalper_lab/minute_data/BTCUSDT').glob('*.csv.gz')),7,1),
    ]:
        bars=load(paths)
        full={side:e.generate_signals(bars,parent,child,side)[0] for side in(1,-1)}
        cuts=[len(bars)//3,len(bars)*2//3,len(bars)-13]
        for n in cuts:
            close=bars[n-1].t+child*60000
            for side in(1,-1):
                prefix=e.generate_signals(bars[:n],parent,child,side)[0]
                expected=[x for x in full[side] if x['known_at']<=close]
                assert prefix==expected,(label,n,side)
                checks.append({'dataset':label,'prefix_bars':n,'side':side,
                               'events':len(prefix),'known_through':close})
        records=full[1]+full[-1]
        start=bars[len(bars)//3].t
        complete=e.replay({'BTC':bars},{'BTC':records},e.Config(),start,bars[-1].t,child)
        for n in cuts[1:]:
            cutoff=bars[n-1].t
            prefix=e.replay({'BTC':bars[:n]},
                {'BTC':[x for x in records if x['known_at']<=cutoff+child*60000]},
                e.Config(),start,cutoff,child)
            real=lambda result:[x for x in result['fills']
                                if x['time']<=cutoff+child*60000
                                and x['kind']not in('end_of_sample','data_end')]
            assert real(prefix)==real(complete),(label,n,'fills')
            expected=[x for x in complete['equity'] if x['bar_start']<cutoff]
            assert prefix['equity'][:-1]==expected,(label,n,'MTM')
            checks.append({'dataset':label,'prefix_bars':n,
                           'replay_fills':len(real(prefix)),'mtm_rows':len(expected)})
    result={'engine_sha256':hashlib.sha256(Path(e.__file__).read_bytes()).hexdigest(),
            'checks':checks,'status':'passed'}
    (Path(__file__).parent/'real_data_prefix_validation.json').write_text(json.dumps(result,indent=2))
    print(json.dumps(result,indent=2))


if __name__=='__main__':main()
