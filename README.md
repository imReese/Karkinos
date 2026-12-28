<div align="center">

<h1>Karkinos</h1>

<p><strong>Local-first quantitative research and investing platform for China markets.</strong></p>

<p><em>Investing is a chronic condition. Here is your scalpel.</em></p>

<p>
  <a href="https://github.com/imReese/Karkinos/actions/workflows/ci.yml"><img alt="CI" src="https://github.com/imReese/Karkinos/actions/workflows/ci.yml/badge.svg?branch=main"></a>
  <a href="https://github.com/imReese/Karkinos/releases"><img alt="Latest Release" src="https://img.shields.io/github/v/release/imReese/Karkinos?display_name=tag"></a>
  <a href="pyproject.toml"><img alt="Python 3.12+" src="https://img.shields.io/badge/Python-3.12%2B-3776AB?logo=python&logoColor=white"></a>
  <a href="web/package.json"><img alt="Node.js 24.x" src="https://img.shields.io/badge/Node.js-24.x-5FA04E?logo=nodedotjs&logoColor=white"></a>
  <a href="LICENSE"><img alt="License" src="https://img.shields.io/github/license/imReese/Karkinos"></a>
</p>

<p>
  <a href="docs/README.md">Documentation</a> ·
  <a href="docs/ARCHITECTURE.md">Architecture</a> ·
  <a href="https://github.com/imReese/Karkinos/releases">Releases</a> ·
  <a href="README.zh.md">简体中文</a>
</p>

</div>

Karkinos connects point-in-time market data, reproducible research, portfolio construction,
risk, simulation, accounting, and attribution in one local-first workflow.

**Market data → point-in-time research → portfolio decisions → evaluation → continuous feedback.**

## Capabilities

- **Point-in-time data** — research inputs reflect information available at the modeled decision time.
- **Research** — backtesting, transaction-cost modeling, parameter exploration, out-of-sample evaluation, and robustness analysis.
- **Portfolio & risk** — published forecasts become portfolio targets, explicit risk decisions, and rebalance plans before execution.
- **Simulation & evaluation** — backtest, paper, and shadow workflows connect research expectations with later outcomes.
- **Accounting & attribution** — cash, positions, fees, returns, reconciliation, and outcome attribution remain explicit.
- **China-market semantics** — trading calendars, suspensions, price limits, lot rules, fees, and taxes are first-class concerns.
- **AI-assisted research** — optional AI can accelerate research iteration while deterministic code owns quantitative and financial results.
- **Application** — FastAPI backend, React / TypeScript interface, and a local-first runtime.

## Using Karkinos

| Method | Best for | Requirements |
| --- | --- | --- |
| **Source runtime** | Current source checkout or any locally available branch | Python 3.12+, Node.js 24.x, `uv`, Git, POSIX shell |
| **Docker Compose** | Isolated Web + API runtime | Docker / Docker Compose |
| **Python / pip from source** | Manual Python/API integration | Python 3.12+; Node.js 24.x for the Web UI |
| **Native release** | Verified packaged runtime | Currently macOS arm64 / x86_64 |

### Source runtime

Start the stable `main` branch (the default):

```bash
git clone https://github.com/imReese/Karkinos.git
cd Karkinos
./scripts/start_server.sh
```

Stable `main` serves the built Web UI and API at `http://127.0.0.1:8000`.

Start the current `dev` working tree:

```bash
git clone --branch dev https://github.com/imReese/Karkinos.git
cd Karkinos
uv sync --locked --extra server --extra dev
npm ci --prefix web
./scripts/start_server.sh dev
```

Development serves the Web UI with Vite HMR at `http://127.0.0.1:5173` and
the API with backend reload at `http://127.0.0.1:8000`.

Development state is isolated under `~/.karkinos/development/`:

```text
config/config.json   # created with safe defaults on first start
config/.env          # optional development credentials
data/                # development databases
logs/                # development logs
```

The launcher never copies existing account data or reads the repository's
`config.json` or `.env`. Existing development databases use the application's
normal migrations; a failed migration blocks startup. Set `KARKINOS_DEV_HOME`
for another development directory.

Stop the managed runtime:

```bash
./scripts/stop_server.sh
```

Branch selection, refresh, and single-runtime rules:
[scripts/README.md](scripts/README.md).

### Docker Compose

```bash
git clone --branch main --depth 1 https://github.com/imReese/Karkinos.git
cd Karkinos
cp config.example.json config.json
cp .env.example .env
docker compose up --build -d
```

Open `http://127.0.0.1:8000`.

Docker Compose keeps its database in the `karkinos-data` Docker volume and mounts `config.json` read-only into the container. Edit `.env` for optional TuShare, AI, or notification credentials before starting the service.

### Python / pip from source

Karkinos is installable as a Python package from this repository. The PyPI project named `karkinos` is unrelated to this repository, so **do not use `pip install karkinos`**.

```bash
python -m pip install ".[server]"
```

For the Web UI:

```bash
npm ci --prefix web
npm --prefix web run build
```

Then create local configuration and start from the repository root:

```bash
cp config.example.json config.json
cp .env.example .env
python -m server
```

Open `http://127.0.0.1:8000`. The default writable data directory is `data/store`.

### Native releases

Stable releases publish verified native archives and container images. Native archives are currently built for **macOS arm64** and **macOS x86_64**. See [Releases](https://github.com/imReese/Karkinos/releases) for available artifacts.

The standalone `bootstrap_installer.sh` asset is for the managed release/update handoff flow, not a generic cross-platform package manager. Linux and Windows users should currently prefer Docker or a source-based runtime.

### Configuration

For a local backtest, `uv run --locked python -m tools.run_backtest` uses the
configured initial cash. Add `--capital-grid` to compare CNY 16,000, 50,000,
100,000, 200,000 and 500,000, or pass your own amounts, for example
`--capital-grid 30000 80000 150000`. The command loads bars once and starts
each run with a fresh strategy and an empty portfolio. The grid uses next-bar
close fills, 10 bp slippage per side and a 1% per-bar volume cap. For the
stress case, add `--slippage-bps 25`. Explicit `--slippage-bps 10` or
`--slippage-bps 25` also enables that cap for a single configured balance.
With neither flag the original execution defaults apply. These options keep
the configured strategy and data. They do not load private research archives
or change account settings or recommendations.

The default `market_data.source_policy` is **`free_cn_research_v1`**. The data worker automatically captures one daily-bar source and persists its quality result; this alone does not publish a Dataset or establish historical point-in-time availability. The separate `market_data.verification_source_policy` defaults to the same versioned policy and applies only to explicit two-source research verification. Its preferred pair is BaoStock and Tencent daily bars through the AKShare SDK: these are different upstreams, while `tencent` and `akshare_tencent` share the Tencent upstream and cannot count as two sources. For a fixed research interval, `POST /api/backtest/datasets/verified-jobs` enqueues checks for verified, closed SSE sessions and returns each job's `source_policy_id`; `GET /api/backtest/datasets/verified-jobs/{job_id}` reports its status and policy. After those jobs succeed, `POST /api/backtest/datasets/verified-interval` freezes their exact job IDs into one verification-bound Dataset. Backtests, comparisons, and parameter sweeps bind its `dataset_id` explicitly. Cross-source agreement does not establish historical point-in-time availability or total returns, and does not grant strategy promotion. Existing Dataset IDs and replay semantics remain unchanged. TuShare and TDX are optional enhancement sources. AI providers, notifications, fees, server settings, paths, and environment-variable precedence are documented in the [configuration guide](docs/guides/configuration.md).

For verified stock history, the planner separates Shanghai/Shenzhen, current
Beijing 920 codes and older Beijing codes. Single-session 920 batches have at
most 20 symbols. Range jobs can resume partial requests across budget windows.
With TuShare configured, the default
920 route checks TuShare against Eastmoney first. A second eligible pair uses
TuShare and the Beijing Stock Exchange's native daily series. Both native
responses are replayed. Prices and share counts must agree exactly. An integer
TuShare amount can match the integer part of the exchange amount in yuan.
A conflicting pair stops publication. Neither routing nor an outage converts
a missing observation into a suspension.

The market evidence view separates successful failover, budget waits, unresolved
requests and data conflicts. Three consecutive transport failures lower an
endpoint's priority temporarily. History requests also back off. The native
exchange endpoint has local limits of 30 requests per minute and 480 per
Shanghai day, including at most 20 per minute and 400 per day for background
history. These are workspace ceilings. Upstream availability is independent.

### Start a continuing research observation

1. Open a saved dual-MA, ETF-rotation or Formula report in Backtest, or its candidate in AI Research.
2. Choose separate warmup data for a new observation. The panel reads the frozen strategy's exact stock/ETF basket and minimum history; select a matching verified Dataset, or submit two-source jobs for a recent interval ending at the latest closed session and publish it when all jobs succeed.
3. Start the observation, freezing the strategy, warmup Dataset, horizon and target limits. The historical report is preserved; strategy state is recomputed from the new warmup history. Separately create a paper book to freeze cash, costs, benchmark and optional health rules.
4. Enable data preparation, automatic advance and paper settlement separately in the observation panel. Keep the service and data worker running.
5. Inspect modeled net performance, benchmark-relative return, drawdown and costs in the same panel. Missing data waits; targets missed before the next opening are never backfilled. Use outcomes to decide whether to continue, pause or start a new research experiment.

The paper book shows cumulative reviews after 5, 10 and 20 settled sessions
from the first accepted target. Waiting days do not count. Each review uses
only the book through that date, with fees and slippage already included.
A missing book reference leaves excess return unavailable. These reviews
carry no qualification or account authority. An optional early drawdown
rule can pause new targets while the book continues settling positions.

Before confirming a simulation, check the available sessions. Unknown
calendar years use weekdays only as an estimate. The reviewed opening is
checked again before a final test is reserved. An existing reservation never
moves. Final admission still requires at least 60 observations, the required
blocks and the frozen comparator, uncertainty and risk checks.

Independent simulation defaults to one candidate. A frozen comparator profile
can specify up to five predeclared manual backtest IDs. Each source needs its
own verified manual reservation before the shared opening. Use the same seed,
scope, costs and checkpoint. Every reservation counts toward the existing
family test and error budgets. Candidate books advance independently within
that window. Configuring IDs alone does not start a book or publish a strategy.

Legacy fixed-basket preparation preserves the frozen input prefix and appends subsequent verified sessions in batches of at most 366 calendar days, within the observation's frozen instrument and row budgets. New full-scope formula observations instead compose dated, complete market shards within explicit session and row budgets; provider batch size does not restrict their research universe. Completed batches remain available across restart; provider budgets and revocation checks still apply. A newly selected warmup Dataset is a new forward experiment, not verification or replacement of the old report's historical inputs. ETF paper results currently use price-only returns. Observation evidence does not grant account qualification or publication authority.

Account recommendation publication has a separate, default-off standing grant in
AI Research. Review its account and market scope, tested capital, actual fee
coverage, statistical budget, checkpoint, risk limits and expiry before enabling
it. A passing full-scope final evaluation and current account qualification may
then publish or replace only its designated recommendation source automatically,
without another confirmation for each candidate. The grant also starts and resumes
the frozen forward book with coordinated data preparation, targets and settlement;
missing inputs wait, and missed prospective targets cannot be created afterward.
Revoking or expiring the grant makes its sources unusable without restoring an
older strategy; it grants no broker, order or trade authority.

The current formula portfolio permits at most four positions. New entries are
sized within 25% per symbol and 97% gross exposure; held positions retain their
actual share quantities until an exit signal. Grant risk limits bound **observed**
book exposure and drawdown, including modeled costs and price movements.
The proposed per-symbol observed limit defaults to 30%, while the target remains
25%. Limits below the fixed target policy are rejected. Proposed capital is also
capped by the actual reviewed fee notional envelope. Infeasible checkpoints,
insufficient bootstrap resolution and samples beyond the supported observation
budget block authorization; these defaults are not guarantees of profitability.

### Account selection and daily review

Manual sources share cash and holding slots with other candidates. Pending exits
still occupy slots and supply no cash. Manual buys reserve whole lots and costs.
An unchanged-price round trip above 2% of notional skips the entry. This screen
uses configured fees and assumes 5 bps of slippage each way. Grant-bound sources
retain their reviewed execution assumptions.

On verified trading days, open **Overview → Daily diagnostics** for a
read-only rehearsal of the next session. The local scheduler checks closed
inputs from 16:30 Shanghai time and revisits them from 21:30 for fund NAVs.
Blocked inputs or outstanding evening NAVs can be checked again after 15
minutes until midnight. Only diagnostic summaries are recorded. These runs
do not contact quote providers or consume the morning attempt. Same-day
account confirmation, live quotes and pre-trade risk remain mandatory.

An exit ticket may appear while new buys are still blocked. The morning
ticket, daily history and evening preview distinguish incomplete screening
from a completed scan with no buys. In Daily diagnostics, expand **Suspension
checks** to compare pending market-wide checks with gaps in the buy universe.
**Full-market research history** separates the latest session from older gaps
and distinguishes missing prices, unverified status, conflicts and verified halts.
Later evidence does not add trades to a published morning decision.

If a frozen selection changes, expand the day in **Decision** to inspect
the changed inputs, selected and excluded stocks, and source signals.
Up to eight examples per category accompany the totals. Earlier records
without a pre-freeze snapshot retain their original explanation.

**Overview** compares the dated signal close, morning ticket limit and latest
post-publication quote. The percentage uses the original limit as its baseline.
A quote inside the limit does not establish a fill. Manual review expires five
minutes after the oldest eligible quote. New quotes leave the morning ticket intact.

Check **Notifications** before the session. The default `console` channel writes
only to the local log. For phone alerts, choose Telegram or WeChat in the service
configuration, set the credentials shown in Settings, restart the service and
confirm a test message on the device. Provider acceptance cannot prove delivery.
An observed return inside the original limit generates a local alert at most
once per ticket per day. [Opt in separately](docs/guides/configuration.md#个人通知)
for at most one external intraday reminder per trading day. Sampled prices
may miss brief moves between polls and never confirm execution.

Decision displays a verified publication while account and risk checks run.
Only a matching current review can offer manual confirmation. If the next
year's calendar is unavailable, the log retains the verified dates and
outcomes from the previous year. Cross-year targets wait for verification.

Open **Decision → Daily decision history and review** for frozen quotes and
separate next-open observations at 1, 5 and 20 sessions. The matched reference
averages stocks trading at both endpoints on the same feed. Close drawdown
requires a complete path. Cost scenarios use current fees and, where no reserved
quantity was recorded, one lot. Blocked observations never enter formal hit rates.
During trading hours, the scheduler tracks formal tickets outside the watchlist
in a separate batch until the close. These observations leave the watchlist and
strategy inputs unchanged. Starting at 16:00 Shanghai time, a check each quarter
hour saves one review when all ticket closing marks can be verified that day.
The hypothetical difference at the original limits includes estimated ticket
fees. Daily details show current fill links. Missing links leave execution unknown.

Use **Report action** on a published ticket to record a full or partial fill
or explain why you skipped it. Enter cumulative shares, average price and total
fees for that day. Leave unknown fees blank. A matching trade in the latest 20
staged imports can prefill quantity and price after manual selection. Check
the account and trade before confirming. These suggestions require a passing
import and a timestamp after publication in the same trading session.
Corrections append a review bound to the ticket and current evidence. A
self-report never creates a fill or changes the ledger. A linked fill takes
precedence. The comparison at the verified close includes the effect of
unfilled shares and shows a net difference only with complete costs.

Expand a formal ticket to see the first quote visible after publication, the
last fresh observation known five minutes later, and the first price within
the original limit. The quote feed must match the verified decision freeze
or the later verified poll used to set the ticket price. Source time, successful
fetch completion and local insertion must all precede each cutoff. Morning
samples stop at 11:30 Shanghai time. Intervals between qualifying observations
do not prove continuous availability, an order or a fill. The daily phone
receipt reports only a recorded send attempt and never asserts delivery.

**Strategy scorecard** covers the last 40 verified sessions. It separates
observed tickets from pending and unavailable outcomes. The modeled buy payoff
ratio divides the mean gain by the absolute mean loss. Overlapping ticket
windows cannot be compounded into portfolio returns. Only paired quotes enter
timing rates. Linked fill price improvement uses actual filled quantities and
excludes fees. The separate modeled limit-to-close difference uses planned
quantities and estimated fees.

Select **Sequence starts** to count the first ticket in each run of consecutive
sessions with the same strategy, symbol, side and target weight. A linked full
fill also starts a new run on the next recommendation. The second observation
is a continuation and later observations are reminders. Missing target weights
stay unclassified. These groups describe the visible window only.
**Research questions** uses observed starts for matched-market selection,
frozen-quote versus next-open timing, price rises after the sell-day close and
gross gains lost to modeled costs. Open a draft to inspect the sample, cutoff
and proposed prospective test. Creating a task requires human confirmation.
The review never changes the active strategy.

**Compare rankings** compares liquidity with 20-session risk-adjusted momentum
under identical book constraints. This measures hypothetical new entries against
available cash, excluding dividends and actual fill constraints. As soon as
the next opening prices are verified, the comparison checks each fixed basket
against the original budget including costs. If either basket exceeds the
budget the day is excluded from paired returns at both horizons.
With a complete matched pool, the cash comparison adds CNY 1,000 or 3,000 to
both cash and equity and repeats the liquidity allocation with unchanged board,
lot and holding constraints. It never releases expected sale proceeds or changes
the account. Pairwise correlations use 20 daily returns of the selected entries.
Historical backtests keep their recorded clocks. Independent final admission requires a
positive net return in addition to the existing benchmark and risk checks.

## Development

Changes integrate on `dev`. Start the source runtime with
`./scripts/start_server.sh dev` after installing the locked dependencies above.
For contribution workflow, tests, migration rules, and engineering constraints,
see [CONTRIBUTING.md](CONTRIBUTING.md) and [docs/ENGINEERING.md](docs/ENGINEERING.md).

## Resources

**Product** — [Goal](docs/GOAL.md) · [Architecture](docs/ARCHITECTURE.md) · [Plan](docs/PLAN.md)
**Engineering** — [Engineering](docs/ENGINEERING.md) · [Guides](docs/guides/) · [Contributing](CONTRIBUTING.md)
**Project** — [Releases](https://github.com/imReese/Karkinos/releases) · [Security](SECURITY.md) · [MIT License](LICENSE)

---

<div align="center">
<sub>Python · FastAPI · SQLite · React · TypeScript · Vite · Docker</sub><br>
<sub>Karkinos is research and investing software, not investment advice or a guarantee of returns.</sub>
</div>
