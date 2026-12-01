#!/usr/bin/env python3
"""Isolated, read-only Bybit research adapter. No bot/account/order imports.

Only public GET requests are allowed. Importing this module does not start a
worker or make requests. Run directly to start a status HTTP server plus one
paced research worker. All checkpoints stay in /tmp/andreev_mtf_v2.
"""
from __future__ import annotations

import copy
import csv
import gzip
import hashlib
import html
import importlib
import io
import json
import math
import os
import re
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
import zipfile
from dataclasses import asdict, is_dataclass
from datetime import datetime, timezone
from email.utils import parsedate_to_datetime
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

HERE = Path(__file__).resolve().parent
CHECKPOINT = Path('/tmp/andreev_mtf_v2')
BASE = 'https://api.bybit.com/v5/market/'
ENDPOINTS = frozenset(('instruments-info', 'kline', 'funding/history'))
HOUR = 3_600_000
DAY = 24 * HOUR
STATUSES = ('Trading', 'Delivering', 'Closed')
VARIANTS = ('G2', 'G1', 'G3')  # G2 is primary; the other two are prespecified sensitivity.
PERIODS = (
    ('2026-11', '2026-11-01T00:00:00Z', '2026-12-01T00:00:00Z'),
    ('2026-10', '2026-10-01T00:00:00Z', '2026-11-01T00:00:00Z'),
    ('2026-09', '2026-09-01T00:00:00Z', '2026-10-01T00:00:00Z'),
)
STAGES = ('20', '50', '100', 'final')
PROTOCOL = {
    'version': 'andreev_mtf_v2', 'primary_variant': 'G2',
    'variants': list(VARIANTS), 'base_minutes': 60, 'parent_minutes': 240,
    'child_minutes': 60, 'directions': [1, -1], 'warmup_days': 10,
    'periods': [{'month': m, 'start_inclusive_utc': a, 'end_exclusive_utc': b}
                for m, a, b in PERIODS],
    'period_accounts': 'independent 1000 USDT accounts; forced month-end exit',
    'universe': 'all returned USDT LinearPerpetual instruments; no symbol/turnover cap',
    'requested_instrument_statuses': list(STATUSES),
    'ordering': 'fixed lexicographic symbol order; no PnL-based selection',
    'ranking_at_execution': 'engine uses only previous completed 24h turnover',
    'universe_limitation': 'current status API is not a complete historical listing archive',
    'instrument_filters': 'current metadata for manifest only, not historical tick/lot rules',
    'funding': 'actual public funding records only; no assumed 8h schedule; all-or-none per stage',
    'fees_and_slippage': 'engine Config, frozen and exported per variant',
    'request_pacing_seconds': 1.0, 'single_worker': True,
    'checkpoint_counts': [20, 50, 100, 'final'],
    'method_limitations': 'mechanical multiscale adaptation; not verified replication of discretionary trades',
}


def utc_now():
    return datetime.now(timezone.utc).isoformat()


def ms(text):
    return int(datetime.fromisoformat(text.replace('Z', '+00:00')).timestamp() * 1000)


def iso(value):
    return datetime.fromtimestamp(value / 1000, timezone.utc).isoformat()


def finite(value):
    """Strict JSON-compatible data; undefined numeric statistics become null."""
    if is_dataclass(value):
        value = asdict(value)
    if isinstance(value, dict):
        return {str(k): finite(v) for k, v in value.items()}
    if isinstance(value, (list, tuple)):
        return [finite(v) for v in value]
    if isinstance(value, float) and not math.isfinite(value):
        return None
    if value is None or isinstance(value, (str, bool, int, float)):
        return value
    if isinstance(value, Path):
        return str(value)
    raise TypeError('Unsupported export type: ' + type(value).__name__)


def json_bytes(value):
    return json.dumps(finite(value), ensure_ascii=False, sort_keys=True,
                      separators=(',', ':'), allow_nan=False).encode('utf-8')


def digest(value):
    return hashlib.sha256(json_bytes(value)).hexdigest()


def atomic_bytes(path, data):
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_name(path.name + '.part')
    temporary.write_bytes(data)
    temporary.replace(path)


def save_json(path, value):
    atomic_bytes(path, json_bytes(value))


def save_gzip(path, value):
    atomic_bytes(path, gzip.compress(json_bytes(value), mtime=0))


def read_json(path, compressed=False):
    raw = path.read_bytes()
    return json.loads(gzip.decompress(raw) if compressed else raw)


def csv_bytes(rows):
    rows = finite(rows)
    if not isinstance(rows, list):
        raise TypeError('CSV export requires a list of row dictionaries')
    keys = list(dict.fromkeys(k for row in rows for k in row))
    out = io.StringIO(newline='')
    writer = csv.DictWriter(out, fieldnames=keys or ['no_rows'])
    writer.writeheader()
    for row in rows:
        writer.writerow({k: (json_bytes(v).decode() if isinstance(v, (dict, list)) else v)
                         for k, v in row.items()})
    return out.getvalue().encode('utf-8')


def log(marker, value):
    print(marker + ' ' + json_bytes(value).decode('utf-8'), flush=True)


class ResearchError(RuntimeError):
    pass


class PermanentAccessError(ResearchError):
    """Region/permission denial: stop rather than switch IP/host or bypass."""


class GlobalRequestError(ResearchError):
    """Global throttling/network retries exhausted: preserve progress and stop."""


class PublicAPIError(ResearchError):
    def __init__(self, code, message):
        self.code = code
        super().__init__('Bybit retCode=' + str(code) + ': ' + str(message)[:300])


class Status:
    def __init__(self, root=CHECKPOINT):
        self.root = root
        self.lock = threading.Lock()
        self.data = {
            'version': PROTOCOL['version'], 'phase': 'starting', 'complete': False,
            'started_at_utc': utc_now(), 'updated_at_utc': utc_now(),
            'period': None, 'processed_symbols': 0, 'total_symbols': 0,
            'downloaded_symbols': 0, 'excluded_symbols': 0, 'requests': 0,
            'completed_periods': [], 'latest_results': {}, 'errors': [],
            'protocol_sha256': digest(PROTOCOL), 'funding_mode': 'pending',
        }

    def update(self, **values):
        with self.lock:
            self.data.update(finite(values))
            self.data['updated_at_utc'] = utc_now()

    def snapshot(self):
        with self.lock:
            return copy.deepcopy(self.data)

    def persist(self):
        save_json(self.root / 'status.json', self.snapshot())


class PublicBybit:
    """One caller, fixed public GET allowlist, bounded retries and global cooldown."""
    def __init__(self, status, opener=None, clock=None, sleeper=None, stop=None):
        self.status = status
        self.opener = opener or urllib.request.urlopen
        self.clock = clock or time.monotonic
        self.sleeper = sleeper or time.sleep
        self.stop = stop or threading.Event()
        self.last_request = None
        self.request_count = 0

    def wait(self, seconds, reason):
        seconds = max(0.0, float(seconds))
        if seconds:
            self.status.update(phase='cooldown', cooldown_reason=reason,
                               cooldown_seconds=seconds,
                               retry_at_utc=iso(int(time.time() * 1000 + seconds * 1000)))
            self.status.persist()
            self.sleeper(seconds)
            self.status.update(phase='downloading', cooldown_reason=None,
                               cooldown_seconds=0, retry_at_utc=None)
        if self.stop.is_set():
            raise GlobalRequestError('Worker stopped')

    @staticmethod
    def retry_after(headers):
        value = headers.get('Retry-After', '') if headers else ''
        try:
            return max(60.0, float(value))
        except (TypeError, ValueError):
            try:
                stamp = parsedate_to_datetime(value)
                return max(60.0, stamp.timestamp() - time.time())
            except (TypeError, ValueError, OverflowError):
                return 60.0

    def get(self, endpoint, **params):
        if endpoint not in ENDPOINTS:
            raise ValueError('Endpoint outside public market allowlist')
        url = BASE + endpoint + '?' + urllib.parse.urlencode(params)
        last_error = None
        for attempt in range(3):
            if self.stop.is_set():
                raise GlobalRequestError('Worker stopped')
            if self.last_request is not None:
                pause = 1.0 - (self.clock() - self.last_request)
                if pause > 0:
                    self.sleeper(pause)
            self.last_request = self.clock()
            self.request_count += 1
            self.status.update(requests=self.request_count, current_endpoint=endpoint)
            request = urllib.request.Request(url, method='GET', headers={
                'User-Agent': 'Andreev-MTF-V2-Readonly-Research/2.0',
                'Accept': 'application/json',
            })
            try:
                with self.opener(request, timeout=30) as response:
                    payload = json.loads(response.read())
                code = int(payload.get('retCode', -1))
                if code == 10006:
                    last_error = GlobalRequestError('Bybit global rate limit 10006')
                    if attempt < 2:
                        self.wait(60 * (attempt + 1), 'Bybit retCode 10006')
                        continue
                    raise last_error
                if code != 0:
                    raise PublicAPIError(code, payload.get('retMsg', 'Unknown public API error'))
                result = payload.get('result')
                if not isinstance(result, dict):
                    raise ResearchError('Malformed API result')
                return result
            except urllib.error.HTTPError as exc:
                body = exc.read(8192).decode('utf-8', errors='replace').lower()
                exc.close()
                if exc.code == 403:
                    if any(x in body for x in ('too frequent', 'rate limit', 'access too frequently')):
                        last_error = GlobalRequestError('HTTP 403 frequent access')
                        if attempt < 2:
                            self.wait(600, 'HTTP 403 frequent access')
                            continue
                        raise last_error
                    raise PermanentAccessError('HTTP 403 access/region denied; no host/IP workaround')
                if exc.code == 429:
                    last_error = GlobalRequestError('HTTP 429 rate limit')
                    if attempt < 2:
                        self.wait(self.retry_after(exc.headers), 'HTTP 429 Retry-After')
                        continue
                    raise last_error
                if 500 <= exc.code < 600:
                    last_error = GlobalRequestError('Bybit HTTP ' + str(exc.code))
                else:
                    raise ResearchError('Bybit public HTTP ' + str(exc.code)) from exc
            except (urllib.error.URLError, TimeoutError, OSError, json.JSONDecodeError) as exc:
                last_error = GlobalRequestError('Public request failed: ' + type(exc).__name__)
            if attempt < 2:
                self.wait((5, 15)[attempt], str(last_error))
        raise last_error or GlobalRequestError('Public request retries exhausted')


def instrument_snapshot(client):
    records, coverage = {}, {}
    for status in STATUSES:
        cursor, seen, count = '', set(), 0
        try:
            while True:
                query = {'category': 'linear', 'status': status, 'limit': 1000}
                if cursor:
                    query['cursor'] = cursor
                result = client.get('instruments-info', **query)
                rows = result.get('list', [])
                if not isinstance(rows, list):
                    raise ResearchError('Malformed instrument list')
                for item in rows:
                    symbol = item.get('symbol', '')
                    if (item.get('settleCoin') != 'USDT'
                            or item.get('contractType') != 'LinearPerpetual'
                            or item.get('status') not in STATUSES
                            or not re.fullmatch(r'[A-Z0-9_]+USDT', symbol)):
                        continue
                    count += 1
                    if symbol in records:
                        # Trading is queried first. Preserve one frozen record and note overlap.
                        continue
                    records[symbol] = {
                        'symbol': symbol, 'status': item.get('status'),
                        'launch_time_ms': int(item.get('launchTime') or 0),
                        'delivery_time_ms': int(item.get('deliveryTime') or 0),
                        'funding_interval_minutes_current': item.get('fundingInterval'),
                        'price_filter_current': item.get('priceFilter') or {},
                        'lot_size_filter_current': item.get('lotSizeFilter') or {},
                        'metadata_is_current_not_historical': True,
                    }
                following = result.get('nextPageCursor') or ''
                if not following:
                    break
                if following in seen:
                    raise ResearchError('Repeated instrument pagination cursor for ' + status)
                seen.add(following)
                cursor = following
            coverage[status] = {'query_succeeded': True, 'eligible_rows': count}
        except PublicAPIError as exc:
            # An unsupported historical status is a recorded coverage gap, not a 10-coin fallback.
            coverage[status] = {'query_succeeded': False, 'error': str(exc)}
            if status == 'Trading':
                raise
    if not records:
        raise ResearchError('No USDT perpetual instruments returned')
    return {
        'fetched_at_utc': utc_now(), 'protocol_sha256': digest(PROTOCOL),
        'source': BASE + 'instruments-info', 'count': len(records),
        'status_coverage': coverage,
        'historical_universe_complete': False,
        'survivorship_gap': ('Current API snapshot may omit past delisted instruments even if Closed '
                            'query succeeds; present listed/closed metadata is not an archival universe.'),
        'instruments': [records[s] for s in sorted(records)],
    }


def aligned_window(item, start, end):
    launch = int(item.get('launch_time_ms') or 0)
    delivery = int(item.get('delivery_time_ms') or 0)
    clipped_start = max(start, ((launch + HOUR - 1) // HOUR) * HOUR) if launch else start
    clipped_end = min(end, (delivery // HOUR) * HOUR) if delivery else end
    return clipped_start, clipped_end


def validate_bars(rows, start, end):
    if start % HOUR or end % HOUR or end <= start:
        raise ResearchError('Invalid aligned candle window')
    converted, seen = [], set()
    for row in rows:
        if len(row) != 6:
            raise ResearchError('Unexpected canonical candle columns')
        t = int(row[0])
        values = [float(x) for x in row[1:]]
        if t in seen or t % HOUR or not start <= t < end:
            raise ResearchError('Duplicate/misaligned/out-of-window candle')
        seen.add(t)
        if not all(math.isfinite(x) for x in values):
            raise ResearchError('Nonfinite candle')
        o, h, l, c, turnover = values
        if min(o, h, l, c) <= 0 or h < max(o, l, c) or l > min(o, h, c) or turnover < 0:
            raise ResearchError('Invalid OHLC/turnover')
        converted.append([t, o, h, l, c, turnover])
    converted.sort(key=lambda x: x[0])
    expected = (end - start) // HOUR
    if len(converted) != expected:
        raise ResearchError('Incomplete candles: ' + str(len(converted)) + '/' + str(expected))
    if any(row[0] != start + i * HOUR for i, row in enumerate(converted)):
        raise ResearchError('Candle timestamp gap')
    return converted


def fetch_klines(client, symbol, start, end):
    """Backward pagination, exact end-exclusive range, full bars only."""
    if start % HOUR or end % HOUR:
        raise ResearchError('Kline bounds must align with complete H1 bars')
    found, cursor = {}, end - 1
    while cursor >= start:
        result = client.get('kline', category='linear', symbol=symbol, interval='60',
                            start=start, end=cursor, limit=1000)
        raw = result.get('list', [])
        if not isinstance(raw, list):
            raise ResearchError('Malformed kline list')
        if not raw:
            break
        earliest = None
        for item in raw:
            if len(item) < 7:
                raise ResearchError('Malformed kline row')
            t = int(item[0])
            earliest = t if earliest is None else min(earliest, t)
            if start <= t < end:
                row = [t, *(float(item[i]) for i in (1, 2, 3, 4, 6))]
                if t in found and found[t] != row:
                    raise ResearchError('Conflicting duplicate kline')
                found[t] = row
        if earliest is None or earliest > cursor:
            raise ResearchError('Kline pagination failed to advance')
        if earliest <= start:
            break
        cursor = earliest - 1
    return validate_bars(list(found.values()), start, end)


def fetch_funding(client, symbol, start, end):
    found, cursor = {}, end - 1
    while cursor >= start:
        result = client.get('funding/history', category='linear', symbol=symbol,
                            startTime=start, endTime=cursor, limit=200)
        rows = result.get('list', [])
        if not isinstance(rows, list):
            raise ResearchError('Malformed funding list')
        if not rows:
            break
        earliest = None
        for item in rows:
            stamp = int(item['fundingRateTimestamp'])
            rate = float(item['fundingRate'])
            if not math.isfinite(rate):
                raise ResearchError('Nonfinite funding rate')
            earliest = stamp if earliest is None else min(earliest, stamp)
            if start <= stamp < end:
                if stamp in found and found[stamp] != rate:
                    raise ResearchError('Conflicting funding timestamps')
                found[stamp] = rate
        if earliest is None or earliest > cursor:
            raise ResearchError('Funding pagination failed to advance')
        if earliest <= start:
            break
        if len(rows) < 200:
            break  # Documented page limit; the shorter final page exhausts this range.
        cursor = earliest - 1
    return dict(sorted(found.items()))


def add_counts(destination, source):
    """Aggregate only engine's diagnostics.counts, not snapshot dates/prices."""
    for key, value in source.items():
        if isinstance(value, dict):
            add_counts(destination.setdefault(key, {}), value)
        elif isinstance(value, (int, float)) and not isinstance(value, bool) and math.isfinite(value):
            destination[key] = destination.get(key, 0) + value


def download_whitelist(root=CHECKPOINT):
    known = {name: root / name for name in
             ('protocol.json', 'universe.json', 'manifest.json', 'status.json',
              'bundle_manifest.json', 'research_bundle.zip')}
    for month, _, _ in PERIODS:
        known[month + '_funding.json'] = root / 'funding' / (month + '.json')
        for stage in STAGES:
            for variant in VARIANTS:
                for filename in ('summary.json', 'diagnostics.json', 'trades.csv', 'fills.csv',
                                 'equity.csv', 'monthly.csv', 'stage.json'):
                    key = month + '_' + stage + '_' + variant + '_' + filename
                    known[key] = root / 'results' / month / stage / variant / filename
    return known


class Worker:
    def __init__(self, status, root=CHECKPOINT, client=None, engine=None):
        self.status, self.root = status, root
        self.client = client or PublicBybit(status)
        self.engine = engine
        self.manifest = {'protocol_sha256': digest(PROTOCOL), 'periods': {}}

    def persist(self):
        save_json(self.root / 'manifest.json', self.manifest)
        self.status.persist()

    def cache_bars(self, month, item, start, end):
        symbol = item['symbol']
        path = self.root / 'cache' / month / (symbol + '.json.gz')
        if path.exists():
            cached = read_json(path, True)
            if cached.get('start_inclusive_ms') == start and cached.get('end_exclusive_ms') == end:
                rows = validate_bars(cached['bars'], start, end)
                if digest(rows) != cached['input_sha256']:
                    raise ResearchError('Cached candle hash mismatch')
                return rows, cached, True
        rows = fetch_klines(self.client, symbol, start, end)
        cached = {
            'symbol': symbol, 'category': 'linear', 'interval': '60',
            'source': BASE + 'kline', 'fetched_at_utc': utc_now(),
            'start_inclusive_ms': start, 'end_exclusive_ms': end,
            'input_sha256': digest(rows), 'bars': rows,
        }
        save_gzip(path, cached)
        return rows, cached, False

    def cache_funding(self, month, symbol, start, end):
        path = self.root / 'funding_cache' / month / (symbol + '.json.gz')
        if path.exists():
            cached = read_json(path, True)
            if cached.get('start_inclusive_ms') == start and cached.get('end_exclusive_ms') == end:
                records = {int(k): float(v) for k, v in cached['records'].items()}
                if (any(not start <= k < end or not math.isfinite(v) for k, v in records.items())
                        or digest(records) != cached['input_sha256']):
                    raise ResearchError('Cached funding validation/hash failed')
                return dict(sorted(records.items())), cached
        records = fetch_funding(self.client, symbol, start, end)
        cached = {
            'symbol': symbol, 'source': BASE + 'funding/history', 'fetched_at_utc': utc_now(),
            'start_inclusive_ms': start, 'end_exclusive_ms': end,
            'input_sha256': digest(records), 'records': records,
            'api_range_paginated': True, 'historical_schedule_completeness_proven': False,
            'empty_history_may_be_valid': not records,
        }
        save_gzip(path, cached)
        return records, cached

    def run_stage(self, month, label, frames, events, funding, funding_failures,
                  processed, total, start, end, funnel, exclusions):
        required = {s for s, evs in events.items() if any(
            x.get('kind') == 'entry' and start <= int(x['entry_time']) < end for x in evs)}
        alignment_failures = {}
        for symbol in sorted(required & set(funding)):
            observed = {bar.t for bar in frames[symbol] if start <= bar.t < end}
            absent = [stamp for stamp in funding[symbol] if start <= stamp < end and stamp not in observed]
            if absent:
                alignment_failures[symbol] = {'missing_bar_count': len(absent),
                                              'example_timestamps_ms': absent[:10]}
        missing = sorted((required - set(funding)) | set(alignment_failures))
        applied = bool(frames) and not missing
        funding_mode = ('not_applicable_no_eligible_data' if not frames else
                        'not_applicable_no_entry_events' if not required else
                        'after_retrieved_funding_records_schedule_unverified' if applied
                        else 'before_funding_all_or_none_fallback')
        actual_funding = {s: funding[s] for s in required} if applied else None
        stage = {
            'month': month, 'stage': label, 'complete': label == 'final',
            'service_complete': False, 'processed_symbols': processed, 'total_symbols': total,
            'downloaded_symbols': len(frames), 'excluded_symbols': len(exclusions),
            'exclusions_by_reason': dict(__import__('collections').Counter(x['reason'] for x in exclusions)),
            'funnel': funnel, 'entry_event_symbols': len(required),
            'funding_mode': funding_mode, 'funding_missing_symbols': missing,
            'funding_failures': {s: funding_failures[s] for s in missing if s in funding_failures},
            'funding_alignment_failures': alignment_failures,
            'funding_fallback_reason': ('funding timestamp has no own observed bar'
                                         if alignment_failures else
                                         'funding retrieval failed for required symbols' if missing else None),
            'funding_records': sum(len(v) for v in (actual_funding or {}).values()),
            'funding_records_retrieved': sum(len(funding[s]) for s in required & set(funding)),
            'historical_funding_schedule_completeness_proven': False,
            'historical_universe_complete': False, 'independent_month_account': True,
            'forced_month_end_close': True, 'start_inclusive_utc': iso(start),
            'end_exclusive_utc': iso(end),
            'protocol_sha256': self.manifest['protocol_sha256'],
            'engine_sha256': self.manifest['engine_sha256'],
        }
        # A pilot stage must remain an immutable snapshot as later symbols arrive.
        stage = finite(stage)
        summaries = {}
        for variant in VARIANTS:
            cfg = self.engine.Config(variant=variant)
            if frames:
                result = self.engine.replay(frames, events, cfg, start, end,
                                            base_minutes=60, funding_by_symbol=actual_funding)
            else:
                result = {'summary': {
                    'status': 'skipped_no_eligible_data',
                    'initial_equity': None, 'final_equity': None, 'return_pct': None,
                    'reason': 'No eligible candle coverage in this processed symbol prefix',
                }, 'diagnostics': {'skipped_no_eligible_data': True},
                    'trades': [], 'fills': [], 'equity': [], 'monthly': []}
            result = finite(result)
            folder = self.root / 'results' / month / label / variant
            folder.mkdir(parents=True, exist_ok=True)
            summary = result.get('summary', {})
            summary.update({'adapter_context': stage, 'engine_config': finite(cfg)})
            save_json(folder / 'summary.json', summary)
            save_json(folder / 'diagnostics.json', result.get('diagnostics', {}))
            save_json(folder / 'stage.json', stage)
            for key in ('trades', 'fills', 'equity', 'monthly'):
                atomic_bytes(folder / (key + '.csv'), csv_bytes(result.get(key, [])))
            summaries[variant] = summary
            log('ANDREEV_V2_RESULT', {'month': month, 'stage': label, 'variant': variant,
                'complete': label == 'final', 'service_complete': False,
                'processed_symbols': processed, 'total_symbols': total,
                'downloaded_symbols': len(frames), 'excluded_symbols': len(exclusions),
                'funding_mode': funding_mode, 'funding_records': stage['funding_records'],
                'funnel': funnel, 'summary': result.get('summary', {})})
        self.status.update(phase='downloading' if label != 'final' else 'period_complete',
                           latest_results=summaries, funding_mode=funding_mode,
                           latest_stage=label, period=month, complete=False)
        self.manifest['periods'][month]['stages'][label] = {
            'stage': stage, 'variants': {k: v for k, v in summaries.items()}}
        self.persist()

    def run_period(self, period, universe):
        month, start_text, end_text = period
        start, end = ms(start_text), ms(end_text)
        warmup = start - 10 * DAY
        frames, events, funding, failures, exclusions, funnel = {}, {}, {}, {}, [], {}
        instruments = universe['instruments']
        period_manifest = {
            'start_inclusive_ms': start, 'end_exclusive_ms': end, 'warmup_start_ms': warmup,
            'symbols': {}, 'exclusions': exclusions, 'stages': {}, 'complete': False,
        }
        self.manifest['periods'][month] = period_manifest
        self.status.update(phase='downloading', period=month, processed_symbols=0,
                           total_symbols=len(instruments), downloaded_symbols=0, excluded_symbols=0)
        self.persist()
        for index, item in enumerate(instruments, 1):
            symbol = item['symbol']
            a, b = aligned_window(item, warmup, end)
            try:
                if b <= max(a, start):
                    raise ResearchError('not_active_in_test_month')
                rows, raw_meta, cached = self.cache_bars(month, item, a, b)
                bars = [self.engine.Bar(*row) for row in rows]
                combined, per_direction = [], {}
                for direction in (1, -1):
                    evs, diagnostics = self.engine.generate_signals(
                        bars, parent_minutes=240, child_minutes=60, direction=direction)
                    combined.extend(evs)
                    per_direction[str(direction)] = diagnostics
                    add_counts(funnel.setdefault(str(direction), {}), diagnostics.get('counts', {}))
                combined.sort(key=lambda x: (int(x.get('entry_time', x.get('effective_at', x.get('known_at', 0)))),
                                              x.get('kind', ''), str(x.get('setup_id', ''))))
                frames[symbol], events[symbol] = bars, combined
                entry_count = sum(x.get('kind') == 'entry' and start <= int(x['entry_time']) < end
                                  for x in combined)
                event_meta = {
                    'symbol': symbol, 'input_sha256': raw_meta['input_sha256'],
                    'engine_sha256': self.manifest['engine_sha256'],
                    'protocol_sha256': self.manifest['protocol_sha256'],
                    'events_sha256': digest(combined), 'events': combined,
                    'diagnostics': per_direction,
                }
                save_gzip(self.root / 'events' / month / (symbol + '.json.gz'), event_meta)
                period_manifest['symbols'][symbol] = {
                    'bars': len(bars), 'first_bar_utc': iso(rows[0][0]),
                    'last_bar_utc': iso(rows[-1][0]), 'input_sha256': raw_meta['input_sha256'],
                    'events_sha256': event_meta['events_sha256'], 'cache_used': cached,
                    'entry_events_in_month': entry_count, 'events': len(combined),
                    'clipped_start_utc': iso(a), 'clipped_end_exclusive_utc': iso(b),
                    'launch_time_ms': item['launch_time_ms'], 'delivery_time_ms': item['delivery_time_ms'],
                    'warmup_shortened_for_listing': a > warmup,
                }
                if entry_count:
                    try:
                        funding[symbol], fm = self.cache_funding(month, symbol, start, end)
                        period_manifest['symbols'][symbol]['funding'] = {k: v for k, v in fm.items()
                                                                          if k != 'records'}
                    except (PermanentAccessError, GlobalRequestError):
                        raise
                    except (ResearchError, KeyError, ValueError, TypeError) as exc:
                        failures[symbol] = str(exc)[:350]
                        period_manifest['symbols'][symbol]['funding_error'] = failures[symbol]
            except (PermanentAccessError, GlobalRequestError):
                self.persist()
                raise
            except (ResearchError, KeyError, ValueError, TypeError, AssertionError) as exc:
                # Input problems remain visible and do not silently become a smaller fixed universe.
                frames.pop(symbol, None)
                events.pop(symbol, None)
                reason = str(exc)[:350]
                exclusions.append({'symbol': symbol, 'reason': reason,
                                   'requested_start_ms': a, 'requested_end_exclusive_ms': b})
            self.status.update(processed_symbols=index, downloaded_symbols=len(frames),
                               excluded_symbols=len(exclusions), current_symbol=symbol)
            if index % 10 == 0 or index == len(instruments):
                self.persist()
                log('ANDREEV_V2_PROGRESS', {
                    'period': month, 'complete': False, 'processed_symbols': index,
                    'total_symbols': len(instruments), 'downloaded_symbols': len(frames),
                    'excluded_symbols': len(exclusions), 'funnel': funnel,
                    'protocol_sha256': self.manifest['protocol_sha256'],
                    'engine_sha256': self.manifest['engine_sha256'],
                })
            if index in (20, 50, 100) and index != len(instruments):
                self.run_stage(month, str(index), frames, events, funding, failures,
                               index, len(instruments), start, end, funnel, exclusions)
        save_json(self.root / 'funding' / (month + '.json'), {
            'records': funding, 'failures': failures, 'schedule_completeness_proven': False})
        self.run_stage(month, 'final', frames, events, funding, failures,
                       len(instruments), len(instruments), start, end, funnel, exclusions)
        period_manifest['complete'] = True
        self.persist()

    def bundle(self):
        target = self.root / 'research_bundle.zip'
        temporary = target.with_name(target.name + '.part')
        files = {}
        for key, path in download_whitelist(self.root).items():
            if key not in (target.name, 'bundle_manifest.json') and path.is_file():
                files[key] = path
        for directory in ('cache', 'events', 'funding_cache'):
            parent = self.root / directory
            if parent.is_dir():
                for path in sorted(parent.rglob('*')):
                    if (path.is_file() and path.suffix != '.part'
                            and path.resolve().is_relative_to(self.root.resolve())):
                        files[path.relative_to(self.root).as_posix()] = path
        for name in ('multicoin_research.py', 'elliott_mtf.py', 'test_multicoin_research.py'):
            path = HERE / name
            if path.is_file():
                files['source/' + name] = path
        file_manifest = []
        for name, path in sorted(files.items()):
            hasher = hashlib.sha256()
            with path.open('rb') as source:
                while block := source.read(1024 * 1024):
                    hasher.update(block)
            file_manifest.append({'path': name, 'size_bytes': path.stat().st_size,
                                  'sha256': hasher.hexdigest()})
        save_json(self.root / 'bundle_manifest.json', {
            'created_at_utc': utc_now(), 'protocol_sha256': self.manifest['protocol_sha256'],
            'engine_sha256': self.manifest.get('engine_sha256'),
            'files': file_manifest, 'manifest_self_hash_excluded': True,
        })
        files['bundle_manifest.json'] = self.root / 'bundle_manifest.json'
        with zipfile.ZipFile(temporary, 'w', zipfile.ZIP_DEFLATED, compresslevel=6) as archive:
            for name, path in sorted(files.items()):
                archive.write(path, name)
        temporary.replace(target)

    def run(self):
        try:
            self.root.mkdir(parents=True, exist_ok=True)
            self.engine = self.engine or importlib.import_module('elliott_mtf')
            engine_path = Path(self.engine.__file__)
            self.manifest['engine_sha256'] = hashlib.sha256(engine_path.read_bytes()).hexdigest()
            self.manifest['adapter_sha256'] = hashlib.sha256(Path(__file__).read_bytes()).hexdigest()
            configs = {variant: finite(self.engine.Config(variant=variant)) for variant in VARIANTS}
            save_json(self.root / 'protocol.json', {
                'protocol': PROTOCOL, 'protocol_sha256': self.manifest['protocol_sha256'],
                'engine_sha256': self.manifest['engine_sha256'],
                'adapter_sha256': self.manifest['adapter_sha256'], 'engine_configs': configs,
            })
            snapshot_path = self.root / 'universe.json'
            if snapshot_path.exists():
                universe = read_json(snapshot_path)
                if universe.get('protocol_sha256') != digest(PROTOCOL):
                    raise ResearchError('Existing universe belongs to a different frozen protocol')
            else:
                universe = instrument_snapshot(self.client)
                save_json(snapshot_path, universe)
            self.manifest['universe_sha256'] = digest(universe)
            self.manifest['universe_count'] = universe['count']
            self.manifest['universe_coverage'] = {k: v for k, v in universe.items() if k != 'instruments'}
            self.status.update(engine_sha256=self.manifest['engine_sha256'],
                               universe_sha256=self.manifest['universe_sha256'],
                               total_symbols=universe['count'], historical_universe_complete=False)
            for period in PERIODS:
                self.run_period(period, universe)
                completed = self.status.snapshot()['completed_periods'] + [period[0]]
                self.status.update(completed_periods=completed)
                self.persist()
                self.bundle()
            self.status.update(phase='complete', complete=True, current_symbol=None)
            self.manifest['complete'] = True
            self.manifest['completed_at_utc'] = utc_now()
            self.persist()
            self.bundle()
            log('ANDREEV_V2_RESULT', {'stage': 'service_complete', 'complete': True,
                                     'periods': [p[0] for p in PERIODS],
                                     'universe_count': universe['count'],
                                     'protocol_sha256': self.manifest['protocol_sha256'],
                                     'engine_sha256': self.manifest['engine_sha256']})
        except Exception as exc:
            phase = 'access_denied' if isinstance(exc, PermanentAccessError) else 'stopped_with_checkpoint'
            self.status.update(phase=phase, complete=False,
                               errors=[{'type': type(exc).__name__, 'message': str(exc)[:700]}])
            self.persist()
            log('ANDREEV_V2_RESULT', {'stage': phase, 'complete': False,
                                     'error_type': type(exc).__name__, 'error': str(exc)[:700]})


def make_handler(status, root=CHECKPOINT):
    known = download_whitelist(root)

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, fmt, *args):
            return  # Quiet health/browser polling; research progress has explicit markers.

        def send(self, code, body, content_type='application/json; charset=utf-8'):
            self.send_response(code)
            self.send_header('Content-Type', content_type)
            self.send_header('Content-Length', str(len(body)))
            self.send_header('Cache-Control', 'no-store')
            self.end_headers()
            self.wfile.write(body)

        def do_GET(self):
            parsed = urllib.parse.urlsplit(self.path)
            if parsed.path == '/health':
                self.send(200, b'{"ok":true,"service":"andreev_mtf_v2"}')
            elif parsed.path == '/status':
                self.send(200, json_bytes(status.snapshot()))
            elif parsed.path == '/':
                snapshot = status.snapshot()
                links = ''.join('<li><a href="/download?file=' + urllib.parse.quote(key) + '">'
                                + html.escape(key) + '</a></li>' for key, path in known.items() if path.is_file())
                page = ('<!doctype html><html lang="ru"><meta charset="utf-8">'
                        '<meta http-equiv="refresh" content="30"><title>Andreev research</title>'
                        '<style>body{font:16px system-ui;max-width:1000px;margin:35px auto;padding:16px}'
                        'pre{white-space:pre-wrap;overflow-wrap:anywhere;background:#f3f4f6;padding:16px}'
                        'li{margin:6px 0}</style><h1>Исследование стратегии</h1>'
                        '<p>Прогресс обновляется раз в 30 секунд, пока страница открыта. '
                        'Каждый месяц — независимый расчёт с 1 000 USDT. G2 — основной вариант. '
                        'Это механическая адаптация; полнота исторической вселенной не подтверждена.</p>'
                        '<pre>' + html.escape(json.dumps(snapshot, ensure_ascii=False, indent=2))
                        + '</pre><h2>Файлы</h2><ul>' + links + '</ul></html>')
                self.send(200, page.encode('utf-8'), 'text/html; charset=utf-8')
            elif parsed.path == '/download':
                query = urllib.parse.parse_qs(parsed.query, keep_blank_values=True)
                if set(query) != {'file'} or len(query['file']) != 1:
                    self.send(400, b'{"error":"one whitelisted file parameter required"}')
                    return
                name = query['file'][0]
                path = known.get(name)
                if path is None or not path.is_file() or not path.resolve().is_relative_to(root.resolve()):
                    self.send(404, b'{"error":"unknown or unfinished file"}')
                    return
                self.send_response(200)
                content_type = 'application/zip' if path.suffix == '.zip' else (
                    'text/csv; charset=utf-8' if path.suffix == '.csv' else 'application/json; charset=utf-8')
                self.send_header('Content-Type', content_type)
                self.send_header('Content-Disposition', 'attachment; filename="' + name + '"')
                self.send_header('Content-Length', str(path.stat().st_size))
                self.end_headers()
                with path.open('rb') as f:
                    while chunk := f.read(128 * 1024):
                        self.wfile.write(chunk)
            else:
                self.send(404, b'{"error":"not found"}')

    return Handler


def main():
    status = Status()
    worker = Worker(status)
    # PORT is the only environment value read. No account secrets/config are consumed.
    port = int(os.environ.get('PORT', '10000'))
    server = ThreadingHTTPServer(('0.0.0.0', port), make_handler(status))
    thread = threading.Thread(target=worker.run, name='andreev-readonly-research', daemon=True)
    thread.start()
    print('ANDREEV_V2_SERVER ' + json_bytes({'port': port, 'checkpoint': str(CHECKPOINT)}).decode(), flush=True)
    server.serve_forever()


if __name__ == '__main__':
    main()
