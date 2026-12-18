# Ivory Quant: Astra Local Intraday Desk & Quant Research Suite

&lt;img alt=&quot;Astra Local Intraday Desk and Quant Strategies Banner&quot; src=&quot;assets/banner.png&quot; width=&quot;100%&quot;&gt;

An event-gated local intraday US equity index, futures, and options-gamma trading monitor (`astra_live_daemon.py`) paired with 10 public institutional data-feed bots (`bots/`) and 14 published quantitative strategy backtesters (`strategies/`).

Built to run **locally on your machine from a single terminal command**, the live daemon combines deterministic Python market-structure math (1-minute `ES=F`/`NQ=F`/`SPY`/`QQQ`/`IWM` bars, session VWAP, Initial Balance, VIX term structure, 20-expiry Black-Scholes Net GEX, and Top-6 Open-Interest strike ladders) with **OpenAI `gpt-6.3-astra`** reasoning—opening a real-time localhost dashboard (`http://127.0.0.1:8765`) with live streaming thinking summaries, macOS desktop alerts, forward-markout PnL auditing, and a side-by-side interactive Astra desk chat.

## What Makes This Architecture Different

- **Single-Command Local Web Dashboard (`--web`):** Launches both the background 1-minute market/options scanner and a responsive localhost trading UI (`127.0.0.1:8765`) using Python's standard library (`ThreadingHTTPServer` + Server-Sent Events)—zero Flask, FastAPI, Node, or external frontend dependencies required.
- **Event-Gated API Efficiency (~85% Lower Token Spend):** Python scans `1m` price, VWAP, IB30/IB60, VIX ratios, and 20-expiry option walls locally every 60 seconds at **$0 API cost**, calling `gpt-6.3-astra` **only** when a quantitative state trigger or session checkpoint fires (or when you click **Run Astra Check Now** / ask a chat question).
- **Calibrated Confidence (`0–100`), Never Unconstrained LLM Guesses:** Python computes a transparent `0–100` Base Confluence Score across four `0–25` pillars first; Astra receives strict JSON Schema boundaries and can adjust that score by at most **`-15` to `+10` points** to flag cross-asset conflicts or gamma traps.
- **Automatic 15m & 60m Forward-Markout Auditing:** Every directional or pin call is stored in a local SQLite WAL ledger (`out/live_daemon/astra_signals.db`) and automatically graded 15 minutes and 60 minutes later in basis points so you can verify whether `75+` confidence alerts actually win.
- **Hardened Local Security:** Strictly read-only public feeds (zero brokerage order execution or private trading keys), zero tools exposed to the LLM (`tools=[]` for prompt-injection immunity), strict `127.0.0.1` loopback binding with per-launch cryptographic CSRF tokens (`X-Astra-Token`), and injection-safe macOS `osascript` notifications.

## 1. Prerequisites & Clean Installation

### System Requirements

- **Python `3.10+`** (`3.11` or `3.12` recommended so `scipy`, `lxml`, and `curl_cffi` install cleanly from prebuilt wheels).
- **Git** installed on your command line.
- **OpenAI API Key (`OPENAI_API_KEY`)** with Responses API access (`gpt-6.3-astra` default, or override via `--model`) for live AI reasoning and interactive chat. *Not required for `--dry-run` mode, the 10 data bots, or the 14 backtesters.*
- **Optional — SEC Contact String (`SEC_USER_AGENT`):** Required only when running `bots/sec-13f-tracker/bot.py` or `bots/insider-buys/bot.py`, formatted as `"First Last email@domain.com"`.

### Step-by-Step Setup (macOS / Linux)

Always install into an isolated local `.venv` rather than running global `pip` installs:

```bash
# 1. Clone the repository and enter the project root
git clone <YOUR_REPO_URL> ivory-quant
cd ivory-quant

# 2. Create and activate an isolated Python virtual environment
python3 -m venv .venv
source .venv/bin/activate

# 3. Upgrade pip and install all required packages (live daemon + bots + backtesters)
python -m pip install --upgrade pip
python -m pip install -r strategies/requirements.txt -r bots/requirements.txt -r astra/requirements.txt

# 4. Restrict local cache directories to your OS user account
mkdir -p bots/.cache strategies/.cache out/live_daemon
chmod 700 bots/.cache strategies/.cache out/live_daemon
```

### Step-by-Step Setup (Windows PowerShell)

```powershell
# 1. Clone the repository and enter the project root
git clone <YOUR_REPO_URL> ivory-quant
Set-Location ivory-quant

# 2. Create and activate an isolated Python virtual environment
python -m venv .venv
.\.venv\Scripts\Activate.ps1

# 3. Upgrade pip and install all required packages
python -m pip install --upgrade pip
python -m pip install -r strategies/requirements.txt -r bots/requirements.txt -r astra/requirements.txt
```

## 2. Running the Live Intraday Daemon & Web Dashboard (`astra_live_daemon.py`)

Make sure your virtual environment is active (`source .venv/bin/activate` on macOS/Linux or `.\.venv\Scripts\Activate.ps1` on Windows) from the root of `ivory-quant`.

### Step A — Verify Everything Free in Dry-Run Mode ($0 API Cost)

Before spending a cent of OpenAI credits, test the live Yahoo Finance `1m` feed, 20-expiry Net GEX strike ladders, SQLite database setup, macOS audio/banner permission, and browser dashboard at **$0.00 API cost**:

```bash
# Test macOS Notification Center banner + chime once and print a terminal HUD snapshot
python astra_live_daemon.py --dry-run --once --force-notify-test

# Launch the full interactive browser dashboard + chat UI in local $0 dry-run mode
python astra_live_daemon.py --web --dry-run
```

*(macOS tip: The first time `--force-notify-test` runs, allow notifications for Terminal / iTerm / VS Code in **System Settings -> Notifications** so `75+` confidence banners and `"Glass"` audio alerts chime during market hours.)*

### Step B — Launch the Full Live Web Dashboard on One Terminal Line (Recommended)

This single command starts the 1-minute background poller, 5-minute 20-expiry options GEX scanner, event trigger gate, macOS desktop alerts, and interactive browser UI—automatically opening `http://127.0.0.1:8765`:

```bash
# macOS / Linux (using a scrubbed environment so unrelated shell secrets are never inherited)
env -i \
  PATH="$VIRTUAL_ENV/bin:/usr/bin:/bin" \
  HOME="$HOME" \
  OPENAI_API_KEY="sk-your-openai-api-key" \
  python astra_live_daemon.py --web --model gpt-6.3-astra --effort high
```

```powershell
# Windows PowerShell
$env:OPENAI_API_KEY = "sk-your-openai-api-key"
python astra_live_daemon.py --web --model gpt-6.3-astra --effort high
```

Because 100% of timers, triggers, SQLite markouts, and macOS notifications run inside the Python background thread (not browser JavaScript), **you can minimize or close the browser tab behind your charting platform all day** without stalling a single scan or missing a desktop alert. Reopen `http://127.0.0.1:8765` anytime to pick right back up.

### Step C — Alternative Terminal-Only Modes (CLI HUD, `--chat`, `--ask`, `--report`)

If you prefer staying strictly in the terminal (or running a two-terminal workflow), every capability works without `--web`:

```bash
# Headless terminal HUD table + macOS 75+ desktop alerts
OPENAI_API_KEY="sk-..." python astra_live_daemon.py --model gpt-6.3-astra --effort high

# Interactive multi-turn terminal REPL (shares the daemon's live SQLite WAL snapshot automatically)
# Supports /hud, /refresh, /effort <low|medium|high|xhigh>, /cost, /report, /reset, /quit
OPENAI_API_KEY="sk-..." python astra_live_daemon.py --chat --effort medium

# One-shot live question from any terminal tab
OPENAI_API_KEY="sk-..." python astra_live_daemon.py --ask "ES pulled back to VWAP—where is my invalidation stop and first scale-out target?"

# Audit realized 15-minute & 60-minute forward-markout hit rates and exact daily API dollar spend
python astra_live_daemon.py --report
```

### Complete CLI Flag Reference (`astra_live_daemon.py`)

| Flag | Default | What It Controls |
| :--- | :--- | :--- |
| `--web` | `off` | Starts the single-command localhost web dashboard & live chat server (`127.0.0.1`) |
| `--port INT` | `8765` | Localhost port used by `--web` (`http://127.0.0.1:8765`) |
| `--no-browser` | `off` | Prevents `--web` from auto-opening a browser tab on launch |
| `--model NAME` | `gpt-6.3-astra` | OpenAI Responses API model ID (override with e.g. `gpt-6.2-sol` or `gpt-6.1-terra` if desired) |
| `--effort LEVEL` | `high` | Reasoning effort for background trigger checks (`low`, `medium`, `high`, `xhigh`, `default`) |
| `--interval SEC` | `60` | Fast local `1m` price, VWAP, IB, and VIX scan interval in seconds (minimum `10`) |
| `--options-refresh-mins MIN` | `5` | Minutes between 20-expiry `SPY`/`QQQ`/`IWM` option-chain & Net GEX refreshes |
| `--cooldown-mins MIN` | `10` | Per-trigger-type cooldown window so repeated tests of the same level do not spam the API |
| `--alert-threshold INT` | `75` | Minimum final confidence (`0–100`) required to fire a macOS desktop banner & chime |
| `--chat` | `off` | Launches the interactive multi-turn `astra>` terminal chat REPL |
| `--ask "QUESTION"` | `""` | Answers a single live-market question in the terminal and exits |
| `--dry-run` | `off` | Runs live market & options polling + 4-pillar scoring with deterministic local synthesis ($0 API cost) |
| `--once` | `off` | Runs a single terminal scan cycle and exits |
| `--force-notify-test` | `off` | Fires an immediate test macOS Notification Center banner & sound on startup |
| `--report` | `off` | Prints the SQLite `15m`/`60m` forward-markout accuracy table and daily API spend ledger |

## 3. Complete Web Dashboard UI Feature Guide

The `--web` interface is split into a **Top Command & Telemetry Bar**, a **Left Market-Structure & Signal Workspace**, and a **Right Interactive Astra Desk Chat**. Every element updates live over Server-Sent Events (`SSE`) without page reloads.

### A. Top Command & Telemetry Bar

1. **Live Pulse Dot & Mode Badge (Top Left):**
   - **Glowing Green Dot:** Background daemon is healthy and waiting between 60-second local scans (`IDLE`).
   - **Pulsing Amber Dot:** Daemon is actively pulling market/options chains (`POLL_1M` / `OPTIONS_GEX`) or streaming an OpenAI reasoning call (`ASTRA_THINKING`).
   - **Mode Badge:** Shows active model and effort (`gpt-6.3-astra · high`) or `DRY-RUN ($0)`.
2. **`VIX` & Term-Structure Regime Badge:**
   - Displays spot `^VIX` alongside the **`VIX / VIX3M`** (30-day vs. 3-month implied volatility) ratio and color-coded regime:
     - **Green (`FULL_CONTANGO`, both `VIX9D/VIX <= 1.0` and `VIX/VIX3M < 1.0`):** Normal institutional carry/hedging regime; pullbacks tend to be orderly and positive-gamma strike pins hold more reliably.
     - **Amber (`FRONT_ELEVATED_CONTANGO`, `VIX9D > VIX` while `VIX < VIX3M`):** Near-term event caution (such as CPI/FOMC/OPEX morning) without broader 3-month panic.
     - **Red (`BACKWARDATION_STRESS`, `VIX/VIX3M >= 1.0`):** Near-term fear exceeds 3-month vol; expect wider ranges, fast liquidity air pockets, and weaker gamma pins.
3. **`>=75 Win 15m / 60m` Forward-Markout Badge:**
   - Live rolling accuracy scorecard pulled from SQLite showing the realized hit percentage and average signed basis-point move (`+bps` = profitable move in called direction) 15 minutes and 60 minutes after every high-confidence (`>= 75`) recommendation.
4. **`Today Spend` Meter:**
   - Real-time cumulative daily OpenAI API cost calculated directly from `resp.usage` token receipts (`$8.00/1M` uncached input, `$0.40/1M` cached input, `$40.00/1M` output including reasoning tokens). Typical event-gated usage runs **$1.10–$2.70 per trading day** at `high` effort (or **$0.60–$1.45/day** at `medium`).
5. **`Run Astra Check Now` vs. `Refresh Prices ($0)` Buttons:**
   - **`Run Astra Check Now` (Blue):** Forces an immediate 1m price + 20-expiry options refresh **and** wakes up Astra (`MANUAL_WEB_CHECK`) even if no automated threshold tripped—useful right before placing a discretionary trade.
   - **`Refresh Prices ($0)`:** Forces an immediate local price/VWAP/trigger scan without calling OpenAI unless a real quantitative trigger trips.

### B. Live Scanner & Active Thinking Monitor

- **Active Phase Bar:** Shows the exact step currently executing (`POLL_1M`, `BACKDROP`, `OPTIONS_GEX`, `ASTRA_THINKING`, `IDLE`, or `ERROR`) plus the Eastern Time timestamp of the latest completed snapshot.
- **Amber Active Thinking Drawer:** Whenever a trigger fires, this drawer expands automatically and streams `gpt-6.3-astra`'s live reasoning summary chunks (`response.reasoning_summary_text.delta`) as the model weighs VIX contango, ES vs. NQ divergence, VWAP acceptance, and GEX headroom. *(If an OpenAI API organization has not enabled reasoning summaries, the daemon automatically retries seamlessly at the requested reasoning effort and notes internal completion.)*

### C. Latest Astra Signal & 4-Pillar Quant Confluence Card

- **Hero Recommendation Header:**
  - **Focus Instrument & Action:** Picks the cleanest vehicle (`ES=F`, `NQ=F`, `SPY`, `QQQ`, or `IWM`) and classifies the setup into one of six actionable regimes:
    - `LONG_PULLBACK` / `SHORT_FADE`: Favored in positive Net GEX + contango environments (buy VWAP/support pullbacks or fade resistance walls rather than chasing breakouts).
    - `LONG_BREAKOUT` / `SHORT_BREAKDOWN`: Reserved for clean Initial Balance (`IB30`/`IB60`) range expansion backed by strong incremental options flow or negative Net GEX.
    - `PIN_MEAN_REVERT`: Expect two-sided chop anchored around a dominant balanced strike magnet.
    - `STAND_ASIDE`: Signals conflict sharply or price sits wedged right beneath an opposing wall with poor reward-to-risk.
  - **Confidence Badge (`CONFIDENCE X/100`):** Shows exact provenance—`Quant Base` (`0–100`) plus Astra's clamped `[-15, +10]` modifier. Turning `>= 75` highlights the card border green and dispatches a macOS desktop banner + audio chime.
- **Three Structured Execution Boxes:**
  - **Entry Zone:** Specific price/VWAP/pullback band to engage.
  - **Invalidation / Stop:** Exact structural price or wall breach that proves the setup wrong.
  - **Target Magnet / Wall:** First pin/intermediate scale-out rung followed by the outer wall target.
- **Rationale & Veto / Trap Check:** Concise numeric explanation followed by an explicit amber **Veto / Trap Check** naming what would invalidate the thesis (e.g., chasing into an overhead call wall or `VIX/VIX3M` flipping above `1.00`).
- **Four Deterministic `0–25` Confluence Progress Bars:**
  1. **`Vol Curve (0–25)`:** Scores `VIX/VIX3M` contango vs. backwardation, daily `^VIX` direction, and 5-minute `SPY` 30-day ATM IV compression or expansion.
  2. **`Options Flow (0–25)`:** Scores cumulative `SPY`/`QQQ` put-to-call volume (`pc_vol`) alongside **fresh 5-minute incremental call-to-put volume surges** (`delta_call_to_put`).
  3. **`Gamma / VWAP (0–25)`:** Scores live price acceptance above/below RTH session VWAP, `IB60` breakout/breakdown status, sign of 20-expiry Net GEX, and remaining `%` headroom before hitting an opposing Call or Put Wall.
  4. **`Macro / CFTC (0–25)`:** Scores FRED macro regime flags (yield curves, High-Yield OAS credit spreads, NFCI, Sahm rule, CPI, real Fed Funds) and weekly CFTC Leveraged Funds `ES`/`NQ` net positioning & short-covering momentum.

### D. Live Price, Session VWAP, IB60 & 20-Expiry Net GEX Table

Displays real-time 1-minute cross-asset alignment across **`ES=F`, `NQ=F`, `SPY`, `QQQ`, and `IWM`**:

- **`ES-NQ RS` Badge (Card Top Right):** Session `%` change of `ES=F` minus `NQ=F`. Positive means broad S&P (`ES`/`SPY`) leads tech (`NQ`/`QQQ`)—favoring S&P on long pullbacks and Nasdaq on failed rallies (and vice versa when negative).
- **`Last`, `Day%`, `5m%`:** Latest 1-minute price, change vs. prior session close, and 5-minute momentum burst.
- **`VWAP` & `vsVWAP`:** True volume-weighted average price computed across Regular Trading Hours (`09:30–16:00 ET` 1-minute bars) and percentage distance above/below VWAP.
- **`IB60 Range`:** The 60-minute Initial Balance (`09:30–10:29 ET` low to high; displays `building` prior to `10:30 ET`). Sustained acceptance outside `IB60` marks trend-day extensions; rejection back inside favors VWAP/pin rotation.
- **`Pin | Next Floor/Wall | Outer Walls (pc_vol | Net GEX)`:**
  - **`Pin`:** Largest combined-OI strike within `+-1.5%` of spot.
  - **`Next`:** Nearest intermediate Top-6 support floor below and call resistance above spot (e.g., `700P/730C`).
  - **`Outer`:** Single largest `#1` put wall below and `#1` call wall above spot across all scanned expiries within 45 days (including quarter-end collars like `650P-750C`).
  - **`pcv` (`pc_vol`):** All-day put volume divided by call volume (`0.50` = 2:1 call buying; `> 1.15` = put-heavy hedging).
  - **`GEX` (`Net GEX` in `$M`):** Estimated aggregate Black-Scholes dealer gamma exposure (`+` Call GEX minus `-` Put GEX, in millions of dollars per 1% move). **Positive GEX (`+M`)** means dealer hedging dampens volatility (buying dips, selling rips); **Negative GEX (`-M`)** means dealer hedging amplifies directional breakouts and breakdowns.

### E. Top-6 High-OI Strike Ladders & Nearest-Expiry (0DTE / OPEX) Ratios (`SPY` · `QQQ` · `IWM`)

Each of the three side-by-side cards visualizes a ticker's six heaviest institutional open-interest strikes (within `+-15%` of spot across up to 20 expiries inside 45 days), **sorted like an elevator shaft from highest strike at the top to lowest strike at the bottom**:

- **Finding Spot Instantly on the Ladder:** Look at the `(+...%)` and `(-...%)` numbers beside each strike. Positive percentages sit **above** current price (overhead targets/resistance); negative percentages sit **below** current price (floors/support). **Current price sits right at the boundary where `+` flips to `-`.**
- **`0DTE (YYYY-MM-DD) pc_oi`:** Put-to-call open interest ratio on **today's/nearest expiring chain**. On calm or green expiration sessions, a high `0DTE pc_oi` (`> 1.3`) means large stacks of expiring out-of-the-money puts are decaying toward zero—forcing dealers to buy back short-stock/futures hedges intraday (charm/vanna tailwind).
- **`30d IV (+-pt)` & `25d Skew`:** 30-day ATM implied volatility (with 5-minute change in parentheses) and 30-day 25-delta risk-reversal skew (`25d Put IV - 25d Call IV`). Falling `30d IV` fuels steady upward index drift; rising `30d IV` warns of active protection bidding.
- **How to Read the Three `Role` Badges (`PIN` · `CALL` · `PUT`):**
  - **Green `PIN` (`0.65 <= Put/Call OI <= 1.55`):** Balanced two-sided straddle battleground. Pulls price toward it like a magnet when nearby, then creates sticky two-sided chop once price arrives.
  - **Amber `CALL` (Call OI dominates):** Heavy call-overwriting ceiling. High-probability scale-out / take-profit zone on rallies; avoid buying late breakouts directly underneath a major `CALL` rung unless volume and IV expand decisively through it.
  - **Red `PUT` (Put OI dominates):** Major put-protection floor while price holds above it, **or** a negative-gamma trapdoor if price breaks cleanly below it on expanding IV.

### F. Each Check: Reasoning, Triggers & 15m/60m Markout History + Pipeline Log

- **Check History List:** Logs every triggered Astra evaluation in reverse chronological order with timestamp, symbol, action, entry price, confidence score, and live **`15m: +X.Xbp` / `60m: +Y.Ybp`** forward-markout results once 15 and 60 minutes elapse (`LONG` wins on `+bps`, `SHORT` wins on price drops converted to `+bps`, and `PIN_MEAN_REVERT` wins when price remains pinned within `+-25 bps`). Click **"View active thinking & trigger breakdown"** on any card to inspect the exact triggers and Astra reasoning summary from that moment.
- **Automated Trigger Glossary:**
  - `STARTUP_BASELINE`: Initial baseline evaluation on daemon launch.
  - `CHECKPOINT_PRE_OPEN_BELL` (`09:25 ET`), `CHECKPOINT_IB30_LOCK` (`10:00 ET`), `CHECKPOINT_IB60_LOCK` (`10:30 ET`), `CHECKPOINT_MIDDAY_GAMMA_CHECK` (`12:30 ET`), `CHECKPOINT_FINAL_HOUR_UNPIN` (`15:00 ET`).
  - `<SYM>_TESTING_PIN / CALL_WALL / PUT_WALL` & `<SYM>_AT_TOP6_STRIKE_<K>`: Spot moved within `0.15%` of a primary or intermediate Top-6 OI strike rung.
  - `<SYM>_IB30_BREAKOUT_UP / BREAKDOWN` & `<SYM>_IB60_BREAKOUT_UP / BREAKDOWN`: Price cleared the 30-minute or 60-minute Initial Balance range by `>= 0.10%`.
  - `VIX_5M_MOVE` & `VIX_CURVE_FLIP`: `^VIX` moved `>= 3.0%` in 5 minutes or `VIX/VIX3M` flipped between contango and backwardation.
  - `<SYM>_FLOW_SURGE` & `<SYM>_ATM_IV_SHIFT`: 5-minute incremental option volume exceeded `50,000` contracts with `>= 2.2:1` directional skew, or 30-day ATM IV shifted `>= 0.50` vol points.
- **Step-by-Step Pipeline Telemetry Log:** Bottom audit feed showing every 60-second local scan stage and explicitly confirming `gate closed ($0 API spent)` on quiet minutes.

### G. Right Pane — Interactive "Ask Astra" Live Trading Chat

- **Shared Zero-Lag RAM Context:** Every question you ask reads the daemon's live in-memory snapshot in `< 1 ms` (never stalled by background 20-expiry options downloads) and retains multi-turn conversation continuity via `previous_response_id`.
- **Per-Question Effort Selector:** Defaults to **`Medium (~$0.07/question)`** for fast 2–4 second interactive Q&A while letting you switch to **`High (~$0.14)`** or **`XHigh (~$0.30)`** for deeper multi-asset scenario analysis, or **`Low (~$0.04)`** for quick level checks.
- **Quick-Prompt Chips & Streaming Active Thinking:** One-click chips fire common desk checks (*"Cleanest ES entry & stop?"*, *"ES vs NQ strength?"*, *"Where does the gamma pin break?"*, *"Stand aside or trade?"*). Each reply streams an amber **Active Thinking** block live above the text answer and stamps an exact token-and-dollar receipt underneath.
- **`Reset` Button:** Clears `previous_response_id` to start a fresh, compact context thread whenever you switch topics or afternoon regimes.

## 4. Running the Standalone Data Bots (`bots/`)

All 10 public data bots run standalone inside `.venv` with zero API keys and save dated CSV reports to `bots/out/`:

```bash
python bots/macro-regime/bot.py
python bots/vix-term-structure/bot.py
python bots/cftc-hedge-fund-positioning/bot.py
python bots/options-positioning/bot.py --tickers SPY,QQQ,IWM --max-days 45 --max-expiries 20
python bots/short-volume/bot.py --tickers SPY,QQQ,IWM,NVDA,TSLA,AAPL
python bots/earnings-calendar-drift/bot.py --tickers NVDA,AAPL,MSFT,AMZN,GOOGL,META,TSLA
python bots/factor-monitor/bot.py --no-aqr
python bots/crypto-funding-oi/bot.py

# Pass SEC_USER_AGENT inline ONLY for the two SEC EDGAR bots so your email is not sent to non-SEC sites:
SEC_USER_AGENT="First Last you@domain.com" python bots/sec-13f-tracker/bot.py --funds "Citadel Advisors,Renaissance" --top 10
SEC_USER_AGENT="First Last you@domain.com" python bots/insider-buys/bot.py --days 2 --max-filings 200 --min-dollars 100000
```

*(Note: `crypto-funding-oi/bot.py` queries public Binance, Bybit, and OKX perp endpoints via `ccxt`, which return `HTTP 451`/`403` on US residential IPs.)*

## 5. Running & Customizing the 14 Academic Strategy Backtesters (`strategies/`)

Each folder in `strategies/` implements a published institutional or academic paper on free Yahoo Finance, FRED, and Kenneth French datasets, writing target weights/signals to `strategies/out/<name>_positions.csv`. Almost all accept `--start YYYY-MM-DD`, `--universe TICKER1,TICKER2,...`, and `--cost-bps FLOAT` (pass `--help` to any script to see all flags):

```bash
# Multi-asset risk parity & trend-following ETF backtests
python strategies/bridgewater-all-weather/strategy.py --start 2015-01-01 --target-vol 0.10 --cost-bps 5
python strategies/bollerslev-variance-risk-premium/strategy.py --start 2010-01-01 --horizon 63
python strategies/aqr-tsmom/strategy.py --start 2018-01-01 --universe SPY,QQQ,TLT,GLD,USO,BTC-USD --lookback 3
python strategies/aqr-century-trend/strategy.py --start 2015-01-01 --target-vol 0.10
python strategies/turtle-trading/strategy.py --start 2018-01-01 --max-gross 1.5
python strategies/thorp-kelly-sizing/strategy.py --start 2015-01-01 --fraction 0.25 --max-lev 1.0 --bet 0.55,1.0

# Cross-sectional equity, stat-arb, pairs, carry, and execution models
python strategies/pairs-trading-gatev/strategy.py --start 2020-01-01 --pairs 5 --same-sector
python strategies/avellaneda-lee-stat-arb/strategy.py --start 2018-01-01
python strategies/aqr-momentum-rank/strategy.py
python strategies/aqr-betting-against-beta/strategy.py
python strategies/aqr-carry-currency/strategy.py
python strategies/fama-french-factors/strategy.py --universe AAPL,MSFT,NVDA,JPM,XOM
python strategies/worldquant-101-alphas/run.py --only 1,6,12,101
python strategies/almgren-chriss-execution/strategy.py --universe SPY --days 5 --steps 20

# Original overnight batch research harness (dry-run requires no API key)
python astra/agent.py --dry-run
```

## 6. Repository Structure & Data Hygiene

```text
ivory-quant/
├── astra_live_daemon.py              Single-command intraday monitor, --web UI, GEX ladders & live Astra chat
├── AGENTS.md                         Reference rules for the batch overnight Astra research runner
├── astra/                            Overnight batch API runner (agent.py) and Codex wrappers
├── bots/                             10 standalone public data-feed bots (FRED, Cboe, CFTC, SEC, FINRA, Yahoo)
├── strategies/                       14 academic/fund strategy backtesters + shared _lib/ engine
├── skills/                           10 reference desk SKILL.md specifications
└── out/                              Git-ignored local runtime outputs (auto-created on startup)
    └── live_daemon/astra_signals.db  Local SQLite WAL signal, forward-markout & API spend database
```

All runtime caches and databases (`bots/.cache/`, `bots/out/`, `strategies/.cache/`, `strategies/out/`, `out/`, and `.venv/`) are git-ignored and safe to delete at any time; `astra_live_daemon.py` and the standalone scripts recreate them automatically on launch.

## License & Disclaimer

MIT License (see [LICENSE](https://www.google.com/search?q=LICENSE)), building upon the open-source strategies and data bots originally compiled by `Carm1ne6/ivory-quant` (with WorldQuant 101 Formulaic Alphas formulas attributed to Z. Kakushadze / WorldQuant LLC per `arXiv:1601.00991`). For educational and quantitative market-structure research only—nothing produced by these scripts or models constitutes financial or investment advice, and no script places live brokerage orders.
