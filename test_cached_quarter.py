"""Independent tiny fixtures for month-cache stitching.

No network, trading signals or P&L. Payload digests are valid even in the
intentional conflict case: the test is conflicting source values, not a
corrupt checksum. A conflict/gap must remove the whole affected instrument.
"""
from __future__ import annotations

import json
import contextlib
import csv
import gzip
import hashlib
import io
import tempfile
import zipfile
import math
from dataclasses import asdict
from datetime import datetime, timezone
from pathlib import Path

HOUR = 3_600_000
T0 = int(datetime(2026, 9, 30, 23, tzinfo=timezone.utc).timestamp() * 1000)


def row(i):
    base = 100 + i / 10
    return [T0 + i * HOUR, base, base + 1, base - 1, base + .25, 1_000_000.0 + i]


def payload(module, symbol, rows):
    return {
        'symbol': symbol, 'category': 'linear', 'interval': 60,
        'start_inclusive_ms': min(x[0] for x in rows),
        'end_exclusive_ms': max(x[0] for x in rows) + HOUR,
        'input_sha256': module.canonical_digest(rows), 'bars': rows,
    }


def canonical_rows(bars):
    """Read either the documented Bar API or JSON-shaped diagnostic output."""
    result = []
    for bar in bars:
        if hasattr(bar, 't'):
            result.append([bar.t, bar.o, bar.h, bar.l, bar.c, bar.turnover])
        elif isinstance(bar, dict):
            result.append([bar['t'], bar['o'], bar['h'], bar['l'], bar['c'], bar['turnover']])
        else:
            result.append(list(bar))
    return result


def exclusion_reasons(report, symbol):
    return {reason['reason']
            for excluded in report.get('exclusions', []) if excluded['symbol'] == symbol
            for reason in excluded.get('reasons', [])}


def run_fixed_cost_stress_check(module):
    """Predeclared stress changes costs only; independently verify cash math.

    Do not assert stress must always have lower P&L: a different cost filter
    or risk-based size can change the set/quantity of executed trades.
    """
    configs = module.fixed_continuous_configs()
    assert set(configs) == {'G2', 'G1', 'G3', 'G2_double_costs'}
    baseline, stress = configs['G2'], configs['G2_double_costs']
    base_values, stress_values = asdict(baseline), asdict(stress)
    changed = {key for key in base_values if base_values[key] != stress_values[key]}
    assert changed == {'fee', 'slip'}, ('stress changes unrelated parameters', changed)
    assert stress.variant == baseline.variant == 'G2'
    assert stress.fee == 2 * baseline.fee == .00110
    assert stress.slip == 2 * baseline.slip == .00070
    bars = [module.engine.Bar(T0, 100, 101, 99, 100, 1000),
            module.engine.Bar(T0 + HOUR, 120, 121, 119, 120, 1000)]
    event = {'kind': 'entry', 'entry_time': T0, 'known_at': T0,
             'side': 1, 'setup_id': 'manual_cost_accounting',
             'parent_degree': 4, 'child_degree': 2, 'target': 200,
             'sl_g1': 90, 'sl_g2': 90, 'sl_g3': 90,
             'child_origin': 95, 'w2_price': 96}
    for name in ('G2', 'G2_double_costs'):
        cfg = configs[name]
        result = module.engine.replay({'XUSDT': bars}, {'XUSDT': [event]}, cfg,
                                       T0, T0 + HOUR, 60)
        assert len(result['trades']) == 1 and len(result['fills']) == 2
        enter, exit_ = result['fills']
        assert enter['kind'] == 'entry' and exit_['kind'] == 'end_of_sample'
        qty = enter['qty']
        entry_price, exit_price = 100 * (1 + cfg.slip), 120 * (1 - cfg.slip)
        fees = qty * (entry_price + exit_price) * cfg.fee
        expected_pnl = qty * (exit_price - entry_price) - fees
        for actual, expected, label in (
            (enter['price'], entry_price, 'adverse entry'),
            (exit_['price'], exit_price, 'adverse exit'),
            (exit_['qty'], qty, 'whole remainder quantity'),
            (sum(f['fee'] for f in result['fills']), fees, 'both execution fees'),
            (result['trades'][0]['pnl_net'], expected_pnl, 'trade net P&L'),
            (result['summary']['final_equity'], 1000 + expected_pnl, 'final cash'),
        ):
            assert math.isclose(actual, expected, rel_tol=1e-10, abs_tol=1e-8), (name, label, actual, expected)
        assert result['summary']['funding_status'] == 'before_funding'
    return 'fixed_G2_double_costs_changes_only_fee_slip_and_matches_manual_fill_accounting'


def run_full_bundle_contract_check(module):
    """Wrapper integration on a flat market, not a strategy evaluation.

    The old event cache is hash-valid ZIP content but deliberately not gzip.
    Reading it would fail; successful zero-trade replay proves this path
    regenerates events from raw candles instead of consuming stale events.
    """
    engine_source = Path(module.engine.__file__).read_bytes()
    assert hashlib.sha256(engine_source).hexdigest() == module.FROZEN_ENGINE_SHA256
    bars = [[t, 100.0, 101.0, 99.0, 100.0, 1000.0]
            for t in range(module.WARMUP_START, module.QUARTER_END, HOUR)]
    assert len(bars) == 2424
    manifest = {
        'complete': True, 'engine_sha256': module.FROZEN_ENGINE_SHA256,
        'periods': {month: {'complete': True} for month in module.MONTHS},
    }
    members = {
        'manifest.json': module.canonical_bytes(manifest),
        'universe.json': module.canonical_bytes({'instruments': [
            {'symbol': 'XUSDT', 'launch_time_ms': module.WARMUP_START - HOUR}]}),
        'source/elliott_mtf.py': engine_source,
        'events/2026-09/XUSDT.json.gz': b'deliberately-not-gzip-or-valid-json',
    }
    for month, (a, b) in module.BOUNDS.items():
        rows = [r for r in bars if a - 10 * module.DAY <= r[0] < b]
        cache = payload(module, 'XUSDT', rows)
        assert cache['start_inclusive_ms'] == a - 10 * module.DAY
        assert cache['end_exclusive_ms'] == b
        members[f'cache/{month}/XUSDT.json.gz'] = gzip.compress(module.canonical_bytes(cache), mtime=0)
    bundle_manifest = {
        'created_at_utc': '2026-12-01T00:00:00Z',
        'engine_sha256': module.FROZEN_ENGINE_SHA256,
        'files': [{'path': name, 'sha256': hashlib.sha256(raw).hexdigest()}
                  for name, raw in sorted(members.items())],
    }
    with tempfile.TemporaryDirectory(prefix='andreev_flat_bundle_') as directory:
        root = Path(directory)
        bundle, output = root / 'research_bundle.zip', root / 'output'
        with zipfile.ZipFile(bundle, 'w', compression=zipfile.ZIP_DEFLATED) as archive:
            for name, raw in members.items():
                archive.writestr(name, raw)
            archive.writestr('bundle_manifest.json', module.canonical_bytes(bundle_manifest))
        with contextlib.redirect_stdout(io.StringIO()):
            module.main(['--bundle', str(bundle), '--output', str(output)])
        run = json.loads((output / 'run_manifest.json').read_text())
        assert run['complete'] is True and run['merged_bars'] == 2424 and run['symbols'] == 1
        assert run['source_event_caches'] == 'NEVER read or reused'
        assert run['engine_sha256'] == module.FROZEN_ENGINE_SHA256
        merge = json.loads((output / 'merge_manifest.json').read_text())
        assert merge['total_merged_bars'] == 2424 and merge['included_symbols'] == 1
        all_summaries = json.loads((output / 'all_summaries.json').read_text())
        assert all_summaries['continuous']['G2']['final_equity'] == 1000
        assert all_summaries['continuous']['G2']['trade_stats']['trades'] == 0
        assert len(all_summaries['comparison']) == 9
        with (output / 'continuous_vs_monthly_coldstart.csv').open(newline='') as stream:
            comparisons = list(csv.DictReader(stream))
        assert len(comparisons) == 9
        assert all(float(r['continuous_pnl_mtm']) == 0 and float(r['coldstart_return_pct']) == 0
                   for r in comparisons)
        fresh = json.loads((output / 'fresh_nov22_30_continuous_mtm.json').read_text())
        assert all(r['pnl_mtm'] == 0 and r['return_pct'] == 0
                   and r['start_equity'] == r['end_equity'] == 1000 for r in fresh.values())
        report = json.loads((output / 'report_comparison.json').read_text())
        assert report['primary'] == 'G2' and report['no_champion_selected'] is True
        diagnostic = report['continuous']['G2_double_costs']
        assert diagnostic['primary_result'] is False and diagnostic['diagnostic_only'] is True
        assert diagnostic['variant'] == 'G2' and diagnostic['funding_status'] == 'before_funding'
        assert [r['month'] for r in diagnostic['monthly_mtm']] == list(module.MONTHS)
        assert all(r['fees_usdt'] == 0 and r['funding_status'] == 'before_funding'
                   for r in diagnostic['monthly_mtm'])
        assert report['cost_stress']['label'] == 'G2_double_costs'
        assert report['cost_stress']['diagnostic_only'] is True
        assert report['cost_stress']['all_other_parameters_identical_to_G2'] is True
    return 'full_bundle_wrapper_2424_flat_bars_regenerates_events_ignores_poisoned_old_cache'


def run_merge_checks(module):
    checked = []

    # Month names label three independent cache objects. Their bounded tiny
    # scopes deliberately overlap, as a stitcher's duplicate boundary can.
    equal_overlap = [
        ('cache/2026-09/XUSDT.json.gz', payload(module, 'XUSDT', [row(0), row(1)])),
        ('cache/2026-10/XUSDT.json.gz', payload(module, 'XUSDT', [row(1), row(2)])),
        ('cache/2026-11/XUSDT.json.gz', payload(module, 'XUSDT', [row(2), row(3)])),
    ]
    # Present out of order to ensure the result doesn't depend on cache order.
    frames, report = module.merge_payloads([equal_overlap[2], equal_overlap[0], equal_overlap[1]])
    assert set(frames) == {'XUSDT'}, ('equal overlaps unexpectedly excluded', frames, report)
    assert canonical_rows(frames['XUSDT']) == [row(i) for i in range(4)], ('stitch/dedup/sort mismatch', frames, report)
    checked.append('three_payload_equal_overlap_stitches_deduplicates_sorts')

    conflicting_bar = row(2)
    conflicting_bar[4] += .01  # Valid OHLC, different price at the same time.
    conflict = equal_overlap[:2] + [
        ('cache/2026-11/XUSDT.json.gz', payload(module, 'XUSDT', [conflicting_bar, row(3)])),
    ]
    frames, report = module.merge_payloads(conflict)
    assert 'XUSDT' not in frames, ('conflicting symbol must be excluded entirely', frames, report)
    assert 'XUSDT' in json.dumps(report), ('excluded symbol absent from diagnostics', report)
    assert 'conflicting_overlap' in exclusion_reasons(report, 'XUSDT'), ('wrong exclusion cause', report)
    checked.append('third_payload_float_conflict_excludes_whole_instrument')

    gap_and_control = [
        ('cache/2026-09/XUSDT.json.gz', payload(module, 'XUSDT', [row(0), row(1)])),
        ('cache/2026-11/XUSDT.json.gz', payload(module, 'XUSDT', [row(3), row(4)])),
        ('cache/2026-10/YUSDT.json.gz', payload(module, 'YUSDT', [row(i) for i in range(5)])),
    ]
    frames, report = module.merge_payloads(gap_and_control)
    assert 'XUSDT' not in frames, ('hour-gap instrument must be excluded entirely', frames, report)
    assert set(frames) == {'YUSDT'}, ('unaffected control instrument lost', frames, report)
    assert canonical_rows(frames['YUSDT']) == [row(i) for i in range(5)]
    assert 'XUSDT' in json.dumps(report), ('gap exclusion absent from diagnostics', report)
    assert 'internal_gap_after_merge' in exclusion_reasons(report, 'XUSDT'), ('wrong gap exclusion cause', report)
    checked.append('internal_hour_gap_excludes_symbol_retains_unaffected_control')
    checked.append(run_full_bundle_contract_check(module))
    checked.append(run_fixed_cost_stress_check(module))
    return {'status': 'passed', 'check_count': len(checked), 'checks': checked}


if __name__ == '__main__':
    import run_cached_quarter
    print(json.dumps(run_merge_checks(run_cached_quarter), ensure_ascii=False, indent=2))
