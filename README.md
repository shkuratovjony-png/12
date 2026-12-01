# Andreev multiscale research, version 2

This is an isolated historical research project. It reads public Bybit market data only. It does not import any trading bot, inspect account credentials, place orders, or change live/demo strategies.

The primary model is **G2**: parent impulse and its 50–61.8% retracement zone; a nested child impulse and confirmed second wave; structural stop; 50% reduction at the earlier parent extreme; remaining position trails confirmed child structure after the partial exit. G1 and G3 are predefined diagnostic variants, not an optimization contest. The exact causal specification is in `andreev_protocol_v2.md` and `elliott_mtf.py`.

A directional-change detector uses previous ATR20 and simultaneous fixed degrees 1/2/4. These degrees form one hierarchy; they are not selected using later returns. The old nine-consecutive-pivot pattern and mandatory narrow ABC equality are not used. Wave labels remain a mechanical interpretation of a discretionary interview, not an exact reproduction of the author's trades. Historical Coinglass maps are unavailable; prior extrema are an explicit price proxy.

## Verification

Python 3.10+ standard library only, no dependencies or network needed for tests:

```sh
python test_fixtures.py
python -m unittest -v test_multicoin_research.py
```

The checks cover known-at timing, frozen directional-change thresholds, prefix causality, funding timestamps, partial cashflows, adverse gaps, stop-first execution, net risk sizing, public API pagination, and export integrity. Market data is mocked in adapter tests.

## Offline pilot

```sh
python run_local_pilot.py --h1-data /absolute/path/to/h1_csv --m1-data /absolute/path/to/minute_data --output /absolute/path/to/pilot_results
```

H1 input: `*USDT_60.csv` columns `time,open,high,low,close,volume,turnover`. M1 input: `BTCUSDT/*.csv.gz` and optional `ETHUSDT/*.csv.gz`, columns `time_ms,open,high,low,close,volume,turnover`. The pilot remains a fixed local subset and must not be called a scan of the whole market. It separates development, validation, retrospective comparison, and ETH replication. June–November were already viewed under the old baseline; they are not a pristine holdout.

## Public market research service

```sh
python multicoin_research.py
```

`PORT` is the only environment variable read. The public HTTP interface exposes `/health`, `/status`, a progress page at `/`, and a fixed whitelist of generated downloads. It never accepts orders or arbitrary code/SQL/path requests.

The worker freezes the returned universe from all paginated Trading/Delivering/Closed USDT linear perpetual instruments, without a symbol-count or current-turnover cap. It first processes November 2026, then October and September, with ten preceding days for warmup. Each month is a separate shared 1,000 USDT portfolio, with month-end closure; these are not a continuous six-month account. The full frozen current universe is scanned; symbols outside the historical listing window or with incomplete data remain explicit exclusions. Current instrument metadata is not proof of a complete historical delisted universe.

Both LONG and mirrored SHORT are tested. H4/H1 is a larger-timeframe adaptation; the separate local 7m/M1 replication does not recreate absent 30-second data. The three models keep the same capital, target risk 1% per entry, aggregate initial risk 1.5%, aggregate entry nominal at most x1, maximum three positions, and daily pause on new entries after 1.5% loss. Fees 0.055% and adverse slippage 0.035% per fill are modeling assumptions. No real-money orders are sent.

Actual funding records are requested only for symbols with entry events. Partial/missing or off-grid funding data triggers a whole-stage **before-funding** result, clearly marked. Empty returned funding history and a successful API response do not prove archival schedule completeness. Funding uses observed bar-opening prices as an explicit execution approximation. Current tick/lot metadata is retained, while replay without verified historical filters is labeled unrounded.

Gaps, partial exits, and late pivots are handled causally. A forced `data_end` exit for an ended feed is a censoring convention, not a discovered strategy exit; its contribution is reported separately. Drawdown is sampled at candle closes and does not bound intrabar drawdown. A positive retrospective result alone is not evidence of stable future returns.

Checkpoints, raw candle/funding caches, immutable signal records, input/code hashes and result files are written under `/tmp/andreev_mtf_v2`. The generated bundle includes the raw inputs and SHA-256 manifest. HTTP progress refreshes every 30 seconds while its page is open. Local files are ephemeral on a free Render service and should be exported after the run.

## Continuous account comparison

After all three monthly jobs finish, download `research_bundle.zip` and run:

```sh
python run_cached_quarter.py --bundle /absolute/path/to/research_bundle.zip --output /absolute/path/to/quarter_results
python -m unittest -v test_cached_quarter.py
```

This verifies the source hashes, merges raw H1 candles using identical timestamp and IEEE754 overlap checks, and regenerates every signal. Cached monthly events are not reused. Conflicting or internally gapped histories are excluded before calculating returns. The continuous September–November portfolio starts once with 1,000 USDT and carries positions across month boundaries; monthly figures use marked equity. The November 22–30 slice also carries existing positions. All these primary comparisons are before funding, because the monthly funding downloads cover only the monthly signal symbols and can miss newly generated continuous signals.

The comparison separately reruns the independent monthly accounts with the same before-funding convention. Ten days of monthly warmup can miss older parent waves; the continuous history reduces this November cold-start effect without eliminating the August left edge. The universe is all returned USDT linear perpetual contracts, including contracts on traditional assets; it is not a crypto-only universe. Universe size, eligible monthly raw histories, and valid merged histories are different counts and must be reported separately. A one-trade profit concentration or a favorable diagnostic variant is not evidence that the primary method is robust.
