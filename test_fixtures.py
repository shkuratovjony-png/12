"""Independent, hand-constructed execution cases for the MTF replay engine.

No market-data search and no tuning. This module deliberately computes
expected P&L from manually specified event prices and actual executed initial
quantity, so it tests fill accounting rather than a second copy of sizing.
"""
from __future__ import annotations

import math
import json
import hashlib
from pathlib import Path

T = 1767225600000  # 2026-01-01 00:00 UTC
MINUTE = 60000


def bar(engine, offset, open_, high, low, close):
    return engine.Bar(T + offset * MINUTE, open_, high, low, close, 1_000_000.0)


def entry(offset=0, side=1, setup='fixture', target=None, stop=None):
    stop = (90.0 if side == 1 else 110.0) if stop is None else stop
    target = (130.0 if side == 1 else 70.0) if target is None else target
    return {
        'kind': 'entry', 'entry_time': T + offset * MINUTE,
        'known_at': T + offset * MINUTE, 'side': side, 'setup_id': setup,
        'parent_degree': 4.0, 'child_degree': 2.0, 'target': target,
        'sl_g1': stop, 'sl_g2': stop, 'sl_g3': stop,
        'parent_id': 'parent_' + setup, 'child_id': 'child_' + setup,
        'child_origin': 95.0 if side == 1 else 105.0,
        'w2_price': 96.0 if side == 1 else 104.0,
    }


def trail(offset, price, side=1, degree=2.0, extreme_offset=None):
    return {
        'kind': 'trail', 'known_at': T + offset * MINUTE,
        'effective_at': T + offset * MINUTE, 'side': side,
        'degree': degree, 'price': price,
        'extreme_time': T + (extreme_offset if extreme_offset is not None else offset - 1) * MINUTE,
    }


def fixtures(engine):
    B = lambda i, o, h, l, c: bar(engine, i, o, h, l, c)
    return {
        # Partial in candle 1, remaining half stopped in candle 2.
        # Neither candle touches the other barrier, so the order is certain.
        'partial_then_stop': {
            'frames': {'X': [B(0, 100, 101, 99, 100), B(1, 100, 131, 99, 130), B(2, 100, 101, 89, 90)]},
            'events': {'X': [entry()]}, 'variant': 'G2',
        },
        # A 50% exit must not be counted as a separate closed winning trade.
        'partial_then_end': {
            'frames': {'X': [B(0, 100, 101, 99, 100), B(1, 100, 131, 99, 130), B(2, 120, 121, 119, 120)]},
            'events': {'X': [entry()]}, 'variant': 'G2',
        },
        'entry_bar_stop_first': {
            'frames': {'X': [B(0, 100, 140, 80, 135)]},
            'events': {'X': [entry()]}, 'variant': 'G2',
        },
        'adverse_gap_stop': {
            'frames': {'X': [B(0, 100, 101, 99, 100), B(1, 80, 85, 79, 82)]},
            'events': {'X': [entry()]}, 'variant': 'G2',
        },
        # A partial must precede activation of G2 trailing. The new low is
        # known at 00:03; the gap at that first effective open fills at 100.
        'trailing_known_at_next_open': {
            'frames': {'X': [B(0, 100, 101, 99, 100), B(1, 120, 131, 119, 130),
                             B(2, 120, 121, 105, 110), B(3, 100, 101, 99, 100)]},
            'events': {'X': [entry(), trail(3, 105, extreme_offset=2)]}, 'variant': 'G2',
        },
        # Prior to confirmation the historical high/low must have no effect.
        'future_trailing_does_not_apply_early': {
            'frames': {'X': [B(0, 100, 101, 99, 100), B(1, 120, 131, 119, 130), B(2, 120, 121, 105, 110)]},
            'events': {'X': [entry(), trail(3, 105, extreme_offset=2)]}, 'variant': 'G2',
        },
        'prepartial_does_not_trail': {
            'frames': {'X': [B(0, 100, 101, 99, 100), B(1, 105, 115, 105, 110), B(2, 100, 101, 99, 100)]},
            'events': {'X': [entry(), trail(2, 105, extreme_offset=1)]}, 'variant': 'G2',
        },
        'short_partial_then_stop': {
            'frames': {'X': [B(0, 100, 101, 99, 100), B(1, 100, 101, 69, 70), B(2, 100, 111, 99, 110)]},
            'events': {'X': [entry(side=-1)]}, 'variant': 'G2',
        },
        'g1_full_target': {
            'frames': {'X': [B(0, 100, 101, 99, 100), B(1, 100, 131, 99, 130), B(2, 120, 121, 119, 120)]},
            'events': {'X': [entry()]}, 'variant': 'G1',
        },
        'g3_uses_distinct_w2_stop': {
            'frames': {'X': [B(0, 100, 101, 99, 100), B(1, 100, 101, 95, 96)]},
            'events': {'X': [dict(entry(), sl_g3=96.0)]}, 'variant': 'G3',
        },
        'long_partial_funding': {
            'frames': {'X': [B(0, 100, 101, 99, 100), B(1, 100, 131, 99, 130), B(2, 120, 121, 119, 120)]},
            'events': {'X': [entry()]}, 'variant': 'G2',
            'funding': {'X': {T: .01, T + MINUTE: .01, T + 2 * MINUTE: .01}},
        },
        'short_partial_funding': {
            'frames': {'X': [B(0, 100, 101, 99, 100), B(1, 100, 101, 69, 70), B(2, 80, 81, 79, 80)]},
            'events': {'X': [entry(side=-1)]}, 'variant': 'G2',
            'funding': {'X': {T: .01, T + MINUTE: .01, T + 2 * MINUTE: .01}},
        },
        # X's target is hit during candle 1, after the time Y could enter.
        # With max_positions=1, Y must be rejected at candle 1 open.
        'no_intrabar_capital_reuse': {
            'frames': {
                'X': [B(0, 100, 101, 99, 100), B(1, 100, 131, 99, 130)],
                'Y': [B(0, 100, 101, 99, 100), B(1, 100, 101, 99, 100)],
            },
            'events': {'X': [entry(setup='X')], 'Y': [entry(offset=1, setup='Y')]},
            'variant': 'G1', 'max_positions': 1,
        },
    }


def _get(record, *names):
    for name in names:
        if name in record:
            return record[name]
    raise AssertionError(f'Missing fields {names}; available {sorted(record)}')


def _close(a, b, label):
    assert math.isclose(float(a), float(b), rel_tol=1e-9, abs_tol=1e-7), (label, a, b)


def _equity(result):
    return _get(result['summary'], 'final_equity_before_funding', 'final_equity', 'ending_equity', 'cash')


def run_execution_checks(engine):
    """Run deterministic edge cases after importing the production module."""
    checks = []
    for name, case in fixtures(engine).items():
        fee, slip = .001, .001
        cfg = engine.Config(variant=case['variant'], capital=1000, risk=.10,
                            portfolio_risk=.20, fee=fee, slip=slip,
                            max_positions=case.get('max_positions', 3), max_notional=1)
        last = max(bs[-1].t for bs in case['frames'].values())
        result = engine.replay(case['frames'], case['events'], cfg, T, last, 1,
                               funding_by_symbol=case.get('funding'))
        trades, fills = result['trades'], result['fills']
        assert len(trades) == 1, (name, 'partial must remain one trade', trades)
        tx = trades[0]
        qty = float(_get(tx, 'original_qty', 'initial_qty', 'qty'))
        side = -1 if name.startswith('short_') else 1
        entry_px = 100 * (1 + side * slip)
        exit_refs = {
            'partial_then_stop': [(qty / 2, 130), (qty / 2, 90)],
            'partial_then_end': [(qty / 2, 130), (qty / 2, 120)],
            'entry_bar_stop_first': [(qty, 90)],
            'adverse_gap_stop': [(qty, 80)],
            'trailing_known_at_next_open': [(qty / 2, 130), (qty / 2, 100)],
            'future_trailing_does_not_apply_early': [(qty / 2, 130), (qty / 2, 110)],
            'prepartial_does_not_trail': [(qty, 100)],
            'short_partial_then_stop': [(qty / 2, 70), (qty / 2, 110)],
            'g1_full_target': [(qty, 130)],
            'g3_uses_distinct_w2_stop': [(qty, 96)],
            'long_partial_funding': [(qty / 2, 130), (qty / 2, 120)],
            'short_partial_funding': [(qty / 2, 70), (qty / 2, 80)],
            'no_intrabar_capital_reuse': [(qty, 130)],
        }[name]
        expected_exit_fills = [(q, px * (1 - side * slip)) for q, px in exit_refs]
        expected_fees = qty * entry_px * fee + sum(q * px * fee for q, px in expected_exit_fills)
        expected_gross = sum(q * side * (px - entry_px) for q, px in expected_exit_fills)
        expected_funding = (-1.6 * qty if name == 'long_partial_funding'
                            else 1.4 * qty if name == 'short_partial_funding' else 0.0)
        expected_net = expected_gross - expected_fees + expected_funding
        _close(_equity(result), 1000 + expected_net, name + ' total cash')
        _close(_get(tx, 'pnl_net_before_funding', 'pnl_net', 'net_pnl'), expected_net, name + ' trade net')
        _close(_get(tx, 'fees', 'fees_usdt'), expected_fees, name + ' all fees')
        _close(_get(tx, 'entry', 'entry_price'), entry_px, name + ' adverse entry')
        # Only the entry fee plus the prescribed number of exits is allowed.
        funding_fills = [f for f in fills if f['kind'] == 'funding']
        assert len(fills) == len(exit_refs) + 1 + (2 if expected_funding else 0), (name, 'unexpected fill count', fills)
        _close(sum(f['cashflow'] for f in funding_fills), expected_funding, name + ' funding remaining quantity')
        _close(sum(f['cashflow'] for f in fills), expected_net, name + ' summed fill cashflows')
        if name == 'trailing_known_at_next_open':
            assert fills[-1]['time'] == T + 3 * MINUTE and fills[-1]['kind'] == 'gap_stop'
        if name == 'prepartial_does_not_trail':
            assert fills[-1]['kind'] == 'end_of_sample'
        if name == 'no_intrabar_capital_reuse':
            assert tx['symbol'] == 'X'
        checks.append(name)
    return checks


def run_prefix_checks(engine):
    """Adversarially oscillating price path; never a profitability test."""
    bars = []
    previous = 100.0
    for i in range(1200):
        close = 100 + 5 * math.sin(i / 22) + 2 * math.sin(i / 6) + .8 * math.sin(i / 2)
        bars.append(bar(engine, i, previous, max(previous, close) + .1,
                        min(previous, close) - .1, close))
        previous = close

    def canonical(events, last_open):
        relevant = []
        for event in events:
            if event['kind'] == 'entry':
                if event['entry_time'] > last_open:
                    continue
            elif event['known_at'] > last_open + MINUTE:
                continue
            relevant.append(json.dumps(event, sort_keys=True))
        return relevant

    checked = []
    for side in (1, -1):
        complete, _ = engine.generate_signals(bars, 7, 1, direction=side)
        assert any(e['kind'] == 'trail' for e in complete), 'Prefix fixture must exercise real detector events'
        for event in complete:
            assert event['known_at'] >= T
            if event['kind'] == 'entry':
                assert event['known_at'] <= event['entry_time']
            elif event['kind'] == 'trail':
                assert event['extreme_time'] <= event['known_at'] <= event['effective_at']
        for n in (400, 800, 1100):
            prefix, _ = engine.generate_signals(bars[:n], 7, 1, direction=side)
            assert canonical(prefix, bars[n - 1].t) == canonical(complete, bars[n - 1].t), ('prefix signal mismatch', side, n)
            checked.append({'side': side, 'prefix_bars': n})
    return checked


def run_directional_change_checks(engine):
    """A large intrabar wick changes ATR but cannot rebase a frozen extreme.

    Twenty prior bars each have TR=2. The candidate high at minute 22 has
    threshold 2.06. A subsequent wide wick grows ATR to 3.755 while high=105
    stays unchanged. Close=102.8 must confirm that high using the old 2.06
    threshold; rebasing to the new ATR would incorrectly delay confirmation.
    The following low must initialize at 102.8 close, not the 101 candle low.
    """
    bars = [bar(engine, i, 100, 101, 99, 100) for i in range(21)]
    bars.extend([
        bar(engine, 21, 100, 103.1, 99.9, 103),
        bar(engine, 22, 103, 105, 102, 104),
        bar(engine, 23, 104, 104.9, 70, 104),
        bar(engine, 24, 104, 104.5, 101, 102.8),
        bar(engine, 25, 102.8, 107.1, 102.8, 107),
    ])
    pivots = engine.directional_changes(bars, 1, 1)
    assert len(pivots) == 3, pivots
    initial_low, high, next_low = pivots
    assert initial_low.known_at == T + 22 * MINUTE
    _close(high.price, 105, 'confirmed high')
    _close(high.threshold, 2.06, 'frozen old ATR threshold')
    assert high.extreme_time == T + 22 * MINUTE
    assert high.known_at == T + 25 * MINUTE
    _close(next_low.price, 102.8, 'new opposite candidate must use close')
    # This candidate starts at minute-24 CLOSE, i.e. the minute-25 boundary.
    assert next_low.extreme_time == T + 25 * MINUTE
    assert next_low.known_at == T + 26 * MINUTE
    return ['frozen_threshold_ignores_later_atr_spike', 'known_at_after_extreme',
            'opposite_candidate_initializes_at_confirmation_close']


def run_aggregate_extreme_time_checks(engine):
    """A late parent high cannot precede an earlier low inside its H4 bar.

    The high=105 occurs in source hours 90 and 91; the low=102 occurs in
    source hours 88 and 89. Latest ties therefore belong to hours 91 and 89.
    Using the aggregate's hour-88 opening timestamp for its eventual high
    would incorrectly treat the earlier child origin at hour 89 as later.
    """
    hour = 60 * MINUTE
    bars = [engine.Bar(T + i * hour, 100, 101, 99, 100, 1_000_000) for i in range(100)]
    for i in range(84, 88):
        bars[i] = engine.Bar(T + i * hour, 100, 103.1, 99.9, 103, 1_000_000)
    replacement = [
        (103, 104, 102, 103.5),
        (103.5, 104, 102, 103.4),
        (103.4, 105, 103, 104),
        (104, 105, 103.8, 104),
    ]
    for i, values in enumerate(replacement, start=88):
        bars[i] = engine.Bar(T + i * hour, *values, 1_000_000)
    for i in range(92, 96):
        bars[i] = engine.Bar(T + i * hour, 104, 104.9, 70 if i == 92 else 103.5,
                             104, 1_000_000)
    for i in range(96, 100):
        bars[i] = engine.Bar(T + i * hour, 104, 104.5, 101, 102.8, 1_000_000)
    parents = engine.resample(bars, 240, 60)
    assert len(parents) == 25
    peak_bar = parents[22]
    assert peak_bar.t == T + 88 * hour
    assert peak_bar.hi_time == T + 91 * hour
    assert peak_bar.lo_time == T + 89 * hour
    pivots = engine.directional_changes(parents, 240, 1)
    high = next(p for p in pivots if p.kind == 1 and p.price == 105)
    assert high.extreme_time == T + 91 * hour
    assert high.known_at == T + 100 * hour
    _close(high.threshold, 2.06, 'aggregate source-attribution keeps ATR threshold')
    child_origin = T + 89 * hour
    assert child_origin > peak_bar.t  # The old coarse-open attribution would accept.
    assert not child_origin > high.extreme_time  # Correct chronology rejects.
    return ['aggregate_latest_tie_high_and_low_source_times',
            'parent_dc_pivot_retains_actual_source_extreme_time',
            'earlier_child_origin_is_not_after_late_parent_peak']


def run_replay_prefix_checks(engine):
    """Completed trades and real fills must not depend on the unseen tail.

    Prefix replay closes its last open position for bookkeeping. Exclude
    only that artificial terminal fill/trade, not any actual stop/partial.
    Compare every earlier MTM observation verbatim as well.
    """
    B = lambda i, o, h, l, c: bar(engine, i, o, h, l, c)
    bars = [B(0, 100, 101, 99, 100), B(1, 100, 131, 99, 130),
            B(2, 120, 121, 119, 120), B(3, 120, 121, 89, 90)]
    events = {'X': [entry(), trail(3, 105, extreme_offset=2)]}
    checked = []
    terminal = {'end_of_sample', 'data_end'}
    for variant in ('G1', 'G2'):
        cfg = engine.Config(variant=variant)
        full = engine.replay({'X': bars}, events, cfg, T, bars[-1].t, 1)
        for n in (2, 3):
            partial = engine.replay({'X': bars[:n]}, events, cfg, T, bars[n - 1].t, 1)
            cutoff = bars[n - 1].t + MINUTE
            prefix_fills = [f for f in partial['fills'] if f['kind'] not in terminal]
            full_fills = [f for f in full['fills'] if f['kind'] not in terminal and f['time'] <= cutoff]
            assert prefix_fills == full_fills, ('fill prefix mismatch', variant, n)
            prefix_trades = [t for t in partial['trades'] if t['reason'] not in terminal]
            full_trades = [t for t in full['trades'] if t['reason'] not in terminal and t['exit_time'] <= cutoff]
            assert prefix_trades == full_trades, ('trade prefix mismatch', variant, n)
            assert partial['equity'][:-1] == full['equity'][:n - 1], ('MTM prefix mismatch', variant, n)
            checked.append({'variant': variant, 'prefix_bars': n})
    # Reject an event that asserts its signal was known after its entry.
    bad = entry()
    bad['known_at'] += MINUTE
    try:
        engine.replay({'X': bars}, {'X': [bad]}, engine.Config(), T, bars[-1].t, 1)
    except ValueError:
        checked.append({'future_entry_rejected': True})
    else:
        raise AssertionError('Unknown future entry was accepted')
    return checked


def run_funding_grid_checks(engine):
    """Provided funding cannot disappear because its own price bar is absent.

    Both checks intentionally have no positions. Rejecting inconsistent
    supplied data before replay is safer than silently skipping the cashflow.
    """
    B = lambda i: bar(engine, i, 100, 101, 99, 100)
    frames = {'A': [B(0), B(2)], 'B': [B(0), B(1), B(2)]}
    cases = {
        'funding_symbol_bar_missing_despite_other_symbol_bar': T + MINUTE,
        'funding_offgrid_timestamp_missing_globally': T + MINUTE // 2,
    }
    checked = []
    for label, funding_time in cases.items():
        try:
            engine.replay(frames, {'A': [], 'B': []}, engine.Config(), T,
                           T + 2 * MINUTE, 1,
                           funding_by_symbol={'A': {funding_time: .01}})
        except ValueError:
            checked.append(label)
        else:
            raise AssertionError('Inconsistent provided funding was silently skipped: ' + label)
    return checked


def run_all_checks(engine):
    groups = {
        'directional_change': run_directional_change_checks(engine),
        'aggregate_extreme_time': run_aggregate_extreme_time_checks(engine),
        'execution': run_execution_checks(engine),
        'detector_prefix': run_prefix_checks(engine),
        'replay_prefix_and_future_entry': run_replay_prefix_checks(engine),
        'funding_grid_fail_closed': run_funding_grid_checks(engine),
    }
    return {
        'status': 'passed', 'check_count': sum(len(v) for v in groups.values()),
        'engine_sha256': hashlib.sha256(Path(engine.__file__).read_bytes()).hexdigest(),
        'fixture_sha256': hashlib.sha256(Path(__file__).read_bytes()).hexdigest(),
        'groups': groups,
    }


if __name__ == '__main__':
    import elliott_mtf
    print(json.dumps(run_all_checks(elliott_mtf), ensure_ascii=False, indent=2))
