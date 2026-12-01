"""Small deterministic adapter checks. All public requests are mocked."""
import io
import contextlib
import tempfile
import unittest
import urllib.error
import zipfile
from types import SimpleNamespace
from pathlib import Path

import multicoin_research as adapter


def instrument(symbol, status='Trading'):
    return {'symbol': symbol, 'status': status, 'settleCoin': 'USDT',
            'contractType': 'LinearPerpetual', 'launchTime': '0', 'deliveryTime': '0',
            'priceFilter': {'tickSize': '0.01'}, 'lotSizeFilter': {'qtyStep': '0.1'}}


def kline(t):
    return [str(t), '100', '102', '99', '101', '10', '1000']


class FakeClient:
    def __init__(self, function):
        self.function = function
        self.calls = []

    def get(self, endpoint, **params):
        self.calls.append((endpoint, params))
        return self.function(endpoint, params)


class Response:
    def __init__(self, raw):
        self.raw = raw

    def __enter__(self):
        return self

    def __exit__(self, *args):
        return False

    def read(self):
        return self.raw


class AdapterChecks(unittest.TestCase):
    def test_universe_pagination_and_statuses_without_1000_cap(self):
        def respond(endpoint, query):
            self.assertEqual(endpoint, 'instruments-info')
            self.assertEqual(query['limit'], 1000)
            status = query['status']
            if status == 'Trading':
                if not query.get('cursor'):
                    return {'list': [instrument('X' + str(i) + 'USDT') for i in range(1000)],
                            'nextPageCursor': 'second'}
                return {'list': [instrument('X1000USDT')], 'nextPageCursor': ''}
            return {'list': [instrument(status.upper() + 'USDT', status)]}
        snapshot = adapter.instrument_snapshot(FakeClient(respond))
        self.assertEqual(snapshot['count'], 1003)
        self.assertFalse(snapshot['historical_universe_complete'])
        self.assertEqual([x['symbol'] for x in snapshot['instruments']],
                         sorted(x['symbol'] for x in snapshot['instruments']))

    def test_unsupported_historical_status_remains_explicit_gap(self):
        def respond(endpoint, query):
            if query['status'] == 'Delivering':
                raise adapter.PublicAPIError(10001, 'unsupported status')
            return {'list': [instrument('BTCUSDT')] if query['status'] == 'Trading' else []}
        snapshot = adapter.instrument_snapshot(FakeClient(respond))
        self.assertFalse(snapshot['status_coverage']['Delivering']['query_succeeded'])
        self.assertIn('omit past delisted', snapshot['survivorship_gap'])

    def test_backward_kline_pagination_end_exclusive(self):
        start, end = 0, 1300 * adapter.HOUR
        def respond(endpoint, query):
            self.assertEqual(endpoint, 'kline')
            self.assertEqual(query['limit'], 1000)
            pool = [kline(t) for t in range(start, end + adapter.HOUR, adapter.HOUR)
                    if query['start'] <= t <= query['end']]
            return {'list': pool[::-1][:query['limit']]}
        client = FakeClient(respond)
        rows = adapter.fetch_klines(client, 'BTCUSDT', start, end)
        self.assertEqual(len(rows), 1300)
        self.assertEqual(rows[-1][0], end - adapter.HOUR)
        self.assertEqual(len(client.calls), 2)
        self.assertEqual(client.calls[0][1]['end'], end - 1)
        self.assertLess(client.calls[1][1]['end'], client.calls[0][1]['end'])

    def test_launch_and_delivery_align_to_complete_bars(self):
        meta = {'launch_time_ms': adapter.HOUR + adapter.HOUR // 2,
                'delivery_time_ms': 4 * adapter.HOUR + adapter.HOUR // 2}
        self.assertEqual(adapter.aligned_window(meta, 0, 10 * adapter.HOUR),
                         (2 * adapter.HOUR, 4 * adapter.HOUR))

    def test_ohlc_gap_and_misalignment_are_rejected(self):
        good = [[0, 100, 102, 99, 101, 1000],
                [adapter.HOUR, 101, 103, 100, 102, 1000]]
        self.assertEqual(len(adapter.validate_bars(good, 0, 2 * adapter.HOUR)), 2)
        with self.assertRaises(adapter.ResearchError):
            adapter.validate_bars(good[:1], 0, 2 * adapter.HOUR)
        bad = [row[:] for row in good]
        bad[0][2] = 98
        with self.assertRaises(adapter.ResearchError):
            adapter.validate_bars(bad, 0, 2 * adapter.HOUR)
        bad = [row[:] for row in good]
        bad[1][0] += 1
        with self.assertRaises(adapter.ResearchError):
            adapter.validate_bars(bad, 0, 2 * adapter.HOUR)

    def test_funding_paginates_at_200_without_assuming_8h(self):
        start, end = 0, 251 * adapter.HOUR
        points = list(range(start, end, adapter.HOUR))
        def respond(endpoint, query):
            self.assertEqual(endpoint, 'funding/history')
            self.assertEqual(query['limit'], 200)
            return {'list': [{'fundingRateTimestamp': str(t), 'fundingRate': '0.0001'}
                             for t in points[::-1] if query['startTime'] <= t <= query['endTime']][:200]}
        client = FakeClient(respond)
        records = adapter.fetch_funding(client, 'BTCUSDT', start, end)
        self.assertEqual(len(records), 251)
        self.assertEqual(len(client.calls), 2)
        self.assertEqual(list(records), points)

    def test_429_honors_retry_after_globally(self):
        with tempfile.TemporaryDirectory() as tmp:
            status = adapter.Status(Path(tmp))
            attempts, elapsed, waits = [], [0.0], []
            def sleep(seconds):
                waits.append(seconds)
                elapsed[0] += seconds
            def opener(request, timeout):
                attempts.append(request)
                if len(attempts) == 1:
                    raise urllib.error.HTTPError(request.full_url, 429, 'limited',
                                                 {'Retry-After': '120'}, io.BytesIO(b'limited'))
                return Response(b'{"retCode":0,"result":{"list":[]}}')
            client = adapter.PublicBybit(status, opener=opener,
                                          clock=lambda: elapsed[0], sleeper=sleep)
            self.assertEqual(client.get('kline', symbol='BTCUSDT'), {'list': []})
            self.assertIn(120.0, waits)
            self.assertEqual(len(attempts), 2)
            self.assertTrue(all(r.get_method() == 'GET' for r in attempts))

    def test_region_403_is_permanent_and_endpoint_allowlist_is_strict(self):
        with tempfile.TemporaryDirectory() as tmp:
            status = adapter.Status(Path(tmp))
            calls = []
            def opener(request, timeout):
                calls.append(request)
                raise urllib.error.HTTPError(request.full_url, 403, 'blocked', {},
                                             io.BytesIO(b'access blocked from your country'))
            client = adapter.PublicBybit(status, opener=opener, sleeper=lambda _: None)
            with self.assertRaises(adapter.PermanentAccessError):
                client.get('instruments-info')
            self.assertEqual(len(calls), 1)
            with self.assertRaises(ValueError):
                client.get('../order/create')
            self.assertEqual(len(calls), 1)

    def test_downloads_cannot_name_arbitrary_paths(self):
        whitelist = adapter.download_whitelist(Path('/tmp/adapter-unit'))
        self.assertNotIn('../../etc/passwd', whitelist)
        self.assertNotIn('/etc/passwd', whitelist)
        self.assertIn('2026-11_20_G2_trades.csv', whitelist)

    def test_empty_prefix_is_skipped_without_calling_replay(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            class Engine:
                Config = staticmethod(lambda **kwargs: kwargs)
                @staticmethod
                def replay(*args, **kwargs):
                    raise AssertionError('Empty data must never run replay')
            worker = adapter.Worker(adapter.Status(root), root=root, engine=Engine())
            worker.manifest['engine_sha256'] = 'test-engine'
            worker.manifest['periods']['2026-11'] = {'stages': {}}
            with contextlib.redirect_stdout(io.StringIO()):
                worker.run_stage('2026-11', '20', {}, {}, {}, {}, 20, 100,
                                 0, adapter.HOUR, {}, [{'symbol': 'XUSDT', 'reason': 'inactive'}])
            result = adapter.read_json(root / 'results/2026-11/20/G2/summary.json')
            self.assertEqual(result['status'], 'skipped_no_eligible_data')
            self.assertIsNone(result['return_pct'])
            self.assertIsNone(result['final_equity'])

    def test_bundle_contains_cached_inputs_events_funding_and_hashes(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            worker = adapter.Worker(adapter.Status(root), root=root)
            worker.manifest['engine_sha256'] = 'test-engine'
            for directory in ('cache', 'events', 'funding_cache'):
                adapter.save_gzip(root / directory / '2026-11/BTCUSDT.json.gz', {'test': directory})
            worker.bundle()
            manifest = adapter.read_json(root / 'bundle_manifest.json')
            hashed = {r['path'] for r in manifest['files']}
            with zipfile.ZipFile(root / 'research_bundle.zip') as archive:
                for directory in ('cache', 'events', 'funding_cache'):
                    name = directory + '/2026-11/BTCUSDT.json.gz'
                    self.assertIn(name, archive.namelist())
                    self.assertIn(name, hashed)

    def test_missing_own_funding_bar_uses_explicit_whole_stage_fallback(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            captured = []
            class Engine:
                Config = staticmethod(lambda **kwargs: kwargs)
                @staticmethod
                def replay(*args, **kwargs):
                    captured.append(kwargs['funding_by_symbol'])
                    return {'summary': {'return_pct': 0}, 'trades': [], 'fills': [],
                            'equity': [], 'monthly': [], 'diagnostics': {}}
            worker = adapter.Worker(adapter.Status(root), root=root, engine=Engine())
            worker.manifest['engine_sha256'] = 'test-engine'
            worker.manifest['periods']['2026-11'] = {'stages': {}}
            frames = {'XUSDT': [SimpleNamespace(t=0)]}
            events = {'XUSDT': [{'kind': 'entry', 'entry_time': 0}]}
            funnel = {'1': {'setups': 2}}
            with contextlib.redirect_stdout(io.StringIO()):
                worker.run_stage('2026-11', '20', frames, events,
                                 {'XUSDT': {1000: 0.0001}}, {}, 20, 100,
                                 0, adapter.HOUR, funnel, [])
            self.assertEqual(captured, [None, None, None])
            stage = worker.manifest['periods']['2026-11']['stages']['20']['stage']
            self.assertEqual(stage['funding_mode'], 'before_funding_all_or_none_fallback')
            self.assertEqual(stage['funding_fallback_reason'], 'funding timestamp has no own observed bar')
            self.assertEqual(stage['funding_missing_symbols'], ['XUSDT'])
            funnel['1']['setups'] = 999
            self.assertEqual(stage['funnel']['1']['setups'], 2)


if __name__ == '__main__':
    unittest.main()
