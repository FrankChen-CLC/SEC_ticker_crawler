# secdata

Fetch U.S. stock data from [SEC EDGAR](https://www.sec.gov/edgar) — one CLI,
sixteen pipelines, plain files. No database server, no API keys: give it a
ticker, get filings, XBRL facts, insider trades, Schedule 13G beneficial
ownership, holdings, proxy-statement intelligence, new S-1s, and enforcement
releases into JSONL you can grep, `pandas.read_json`, or load anywhere.

`secdata` is the extracted, sanitized open-source edition of the SEC EDGAR
pipelines that run daily in a production market-research stack (2026). All
private infrastructure (databases, ingest endpoints, hosts) was removed; the
request pacing, EDGAR endpoints, parsers, incremental/resume logic and the
field-level bug workarounds that encode real SEC quirks were preserved.

This repository ships **two** complementary packages:

- **`secdata`** (this manual) — the lightweight JSONL pipelines described above.
- **`sec_research`** — a structured local research archive on SQLite + Parquet
  (~70 subcommands: CompanyFacts, ownership history, Form Type FTD,
  correspondence threads, financing details, enforcement, taxonomy, …).
  Jump to [sec_research](#sec_research--structured-local-research-archive)
  below, or read [docs/SEC_RESEARCH.md](docs/SEC_RESEARCH.md).

## Pipelines

| Command | What it fetches | Key outputs (under `--out`, default `./out`) |
|---|---|---|
| `secdata filings` | Bulk filing index + documents for symbols or whole-market quarterly scans, filtered by form/date | `filings/manifest.jsonl`, `filings/docs/…` |
| `secdata reports` | 10-K / 10-Q / 20-F archive: index-first incremental refresh, or `--full` backfill | `reports/docs/TICKER/FORM/ACCN/primary-document.html`, `reports/manifest.jsonl` |
| `secdata xbrl` | Company Facts (XBRL) raw cache + normalized financial metrics with importance ranks (v6 lineage) | `xbrl/companyfacts/CIK##########.json`, `xbrl/metrics.jsonl` |
| `secdata prexbrl` | Pre-XBRL (SGML-era, pre-2009) complete submissions + deterministic evidence-linked metric extraction | `prexbrl/docs/…`, `prexbrl/metrics.jsonl`, `prexbrl/extractions/…` |
| `secdata holdings` | 13F-HR and N-PORT: bulk quarterly download, XML/legacy-table parsing, quarter/institution comparison | `holdings/holdings_13f.jsonl`, `holdings/holdings_nport.jsonl`, `holdings/compare_*.jsonl` |
| `secdata insider` | Form 4 daily incremental (EFTS search) or `--bulk` history; `--forms 3,5` adds initial/annual statements; full-fidelity trades with 10b5-1 / economic-reason classification | `insider/filings.jsonl`, `insider/trades.jsonl`, `insider/docs/…` |
| `secdata beneficial` | Schedule 13G / 13G-A beneficial-ownership cover pages per issuer — source-separated from Form 4 rows, narrative components reconciled only against the reported aggregate | `beneficial/beneficial_13g.jsonl`, `beneficial/beneficial_13g_persons.jsonl` |
| `secdata events` | 8-K download with press-release exhibits + item-code event indexing | `events/events.jsonl`, `events/docs/…` |
| `secdata proxy` | DEF 14A extraction → executive intelligence: comp tables (incl. hidden-layer SCT recovery), shareholder promises, capital actions, insider cluster events | `proxy/executives.jsonl`, `proxy/comp.jsonl`, `proxy/promises.jsonl`, `proxy/capital.jsonl`, `proxy/insiders.jsonl` |
| `secdata preipo` | S-1 / F-1 registration monitor: discover, track amendments, confirm IPOs | `preipo/all.jsonl`, `preipo/new.jsonl`, `preipo/docs/…` |
| `secdata enforcement` | SEC enforcement / litigation releases: listing sweep + full text | `enforcement/releases.jsonl`, `enforcement/docs/LR-####.txt` |
| `secdata delisted` | Historical CIK/ticker windows and delisting candidate universe from EDGAR indexes, submissions, and archived symbol directories; `daily` action refreshes new delistings + raw filing downloads | `delisted_universe/out/master_universe.csv`, `delisted_universe/out/delist_companies.csv`, `delisted_universe/out/tickers_all_merged.csv` |
| `secdata rigs` | Baker Hughes average active rig counts (North America / International / Worldwide) parsed from 10-K/10-Q native tables | `rigs/rigs.jsonl`, `rigs/rigs_status.jsonl` |
| `secdata newlistings` | Recent 8-A12B exchange-registration listings (new IPO tickers) via EDGAR full-text search | `newlistings/newlistings.jsonl` |
| `secdata buybacks` | Buyback/repurchase disclosures (8-K/6-K/10-K/10-Q/20-F/40-F/SC 13E4 sweep) + standard-concept repurchase facts | `buybacks/buyback_filings.jsonl`, `buybacks/buyback_disclosures.jsonl`, `buybacks/buyback_facts.jsonl` |
| `secdata coverage` | 13-module SEC disclosure gap suite (m01 universe → m13 delisted research): notes/segments, foreign issuers, financing, guidance, buybacks & corporate actions, enforcement risk, restatements, M&A, governance, subsidiaries, pre-IPO | `coverage/mNN/*.jsonl`, `coverage/audit_report.json` |

Every pipeline is also an importable module (`secdata.filings`,
`secdata.xbrl`, …) sharing one throttled, disk-cached HTTP client
(`secdata.client`) and one ticker→CIK resolver (`secdata.ticker`).

What else does SEC disclose per ticker? [docs/SEC_DATA_COVERAGE.md](docs/SEC_DATA_COVERAGE.md)
is a live-verified audit of the full EDGAR surface. Its highest-value gaps
are now covered — Schedule 13G stakes ship as `secdata beneficial`, Forms 3/5
as `secdata insider --forms 3,5` — and the `secdata coverage` suite measures
disclosure gaps per ticker. Still open: Schedule 13D stakes, Form 144 sale
notices, and the DERA bulk data library. The audit also lists the traps
(`SC 13D` facet renamed to `SCHEDULE 13D`, EFTS silent 10 000 ceiling, dead
foia paths).

## Install

```bash
git clone https://github.com/FrankChen-CLC/SEC_ticker_crawler.git secdata
cd secdata
python3 -m venv .venv && source .venv/bin/activate
pip install -e .
```

Python ≥ 3.9. The only runtime dependency is `requests` (a stdlib `urllib`
fallback keeps the client working without it).

## Configuration (required)

SEC's Fair Access policy requires every request to carry a User-Agent with
your contact information:

```bash
export SEC_EDGAR_UA="Your Name you@example.com"     # required
```

Optional environment knobs (see [.env.example](.env.example)):

| Variable | Default | Meaning |
|---|---|---|
| `SEC_EDGAR_SLEEP` | `0.15` | seconds between uncached requests (global throttle; keep × workers < 10 req/s) |
| `SEC_EDGAR_TIMEOUT` | `60` | per-request timeout |
| `SEC_EDGAR_RETRIES` | `4` | attempts on transient errors (429/503 back off exponentially) |
| `SEC_EDGAR_CACHE` | `~/.cache/secdata` | response cache dir (filings cached forever — they're immutable) |
| `SEC_EDGAR_OUT` | `out` | output root for every pipeline |
| `SEC_EDGAR_OFFLINE` | `0` | `1` = serve from cache only, never hit the network |
| `SEC_EDGAR_OVERRIDES` | – | JSON file mapping symbol→CIK for tickers SEC's map omits |
| `SEC_PROXY` | – | optional http(s) proxy if your hosting IP is rate-limited by SEC |

## Quick start

```bash
# AAPL recent 8-Ks (index + primary docs)
secdata filings AAPL --forms 8-K --include-amendments --docs primary

# 10-K/10-Q/20-F for your universe: daily incremental, index-first
secdata reports --days 3 --universe my_symbols.txt

# XBRL metrics for one company, or the daily cron-style refresh
secdata xbrl AAPL
secdata xbrl --all --daily

# Pre-XBRL history (2001-2006 filings), download + deterministic extraction
secdata prexbrl AAPL --before 2007-01-01

# 13F: parse a known filer, then compare two institutions
secdata holdings download --cik 1067983 --forms 13F-HR
secdata holdings compare --between 1067983 1067364

# Form 4: yesterday's insider trades, or bulk history
secdata insider --days-back 1 --resume
secdata insider --bulk --start-date 2024-01-01

# Schedule 13G/13G-A cover pages (beneficial ownership), newest filings first
secdata beneficial AAPL MSFT --max-forms 12

# 8-K event index (items → rows)
secdata events AAPL --document-scope press

# DEF 14A executive intelligence for one company
secdata proxy AAPL

# New S-1s / F-1s since the last run (cron-friendly, exit-code aware)
secdata preipo --days 3

# Enforcement releases with full texts
secdata enforcement --details

# Historical ticker and delisting universe (large, resumable workflow)
secdata delisted list
secdata delisted status
secdata delisted run
secdata delisted check

# Disclosure-gap suite: one module, everything, or an audit report
secdata coverage m06 --universe my_symbols.txt
secdata coverage run-all
secdata coverage audit
```

The delisted workflow needs SEC bulk archives and substantial disk space.
See [its setup and data caveats](docs/DELISTED_UNIVERSE.md) before a full run.

Re-runs are cheap: responses land in the disk cache, done-headers live in
`out/<pipeline>/checkpoint/`, and every pipeline resumes from where it
stopped. Add `--offline` to replay against the cache with zero network.

## Output conventions

```
out/
├── <pipeline>/
│   ├── *.jsonl                # one row-family per file, append/dedupe safe
│   ├── docs/…                 # raw filings mirroring EDGAR archive paths
│   └── checkpoint/            # done.txt, failed.txt, state.json (resumable)
```

Rows use the same field names as the production pipelines (e.g. Form 4
trades carry `transaction_code`, `primary_classification`,
`shares_owned_after`, `plan_status`, `evidence`…), so downstream code ported
from the original stack keeps working — minus the MySQL layer.

## Being polite to SEC

- one global throttle governs all threads (default 0.15 s ⇒ ≤ ~7 req/s);
- every response is cached forever unless you ask for freshness;
- 429/503 trigger exponential backoff; tiny HTTP-200 error pages are never
  cached;
- bulk modes shard work but share the throttle — if you raise `--workers`,
  raise `SEC_EDGAR_SLEEP` with them.

EDGAR data is public; `secdata` redistributes nothing — it stores what you
fetch locally. Review [SEC's disclaimers](https://www.sec.gov/edgar/searchedgar/accessing-edgar-data)
before republishing documents you download.

## Development

```bash
pip install -e ".[test]"
pytest -q              # 200+ offline tests — no network needed
```

[DESIGN.md](DESIGN.md) documents the module contract (each pipeline =
`COMMAND / HELP / add_arguments / run`) and the porting rules used to strip
infrastructure while preserving pipeline semantics. Tests are hermetic:
synthetic SEC fixtures + fake clients.

## sec_research — structured local research archive

`sec_research` is the second package in this repository: a self-contained,
local structured SEC research archive. Where `secdata` emits greppable JSONL,
`sec_research` maintains a SQLite database (with optional PyArrow/DuckDB
columnar paths) and exposes ~70 subcommands — CompanyFacts compaction,
ownership history, Form Type FTD, correspondence threads, financing details,
enforcement, depositary ratios, subsidiaries, taxonomy/dimension audits, and a
bulk acquisition pipeline.

```bash
pip install -e ".[columnar]"                       # adds pyarrow + duckdb
python -m sec_research --db runtime/research.sqlite init
python -m sec_research --help                      # ~70 subcommands
python -m unittest discover -s tests_research      # 398 offline tests
```

The database is local and explicit-acquisition only — not a deployed service.
Full command reference, data model, and acceptance status:
[docs/SEC_RESEARCH.md](docs/SEC_RESEARCH.md); automation notes:
[docs/AUTOMATION.md](docs/AUTOMATION.md).

## License

MIT — see [LICENSE](LICENSE).
