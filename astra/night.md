# Night run

You are the Astra desk. Read AGENTS.md first. Then do one full night run, alone, without asking questions. If a question comes up, pick the safer answer and note it in the memo.

The date of today is given above this prompt. Use it for the folder `out/astra/<date>/`.

## Steps

1. Create `out/astra/<date>/progress.md`. If it already exists, read it and continue from the first open line. Do not repeat finished steps.
2. Read `skills/head-of-desk/SKILL.md` for the rules and the order.
3. Run the 10 bots in the order of AGENTS.md. Save the full output of each in `out/astra/<date>/<name>.txt`. After each one update `progress.md`.
4. Run the 12 strategies, then `thorp-kelly-sizing`. Do the same.
5. For each strategy read its SKILL.md once and find its pass test: the years it was tuned on and the years it was not. If the output does not show the unseen years, say "no unseen-year test in the output" and do not mark it as passed.
6. Run `almgren-chriss-execution` only if the paper book has an order above 1% of a ticker's daily volume.
7. Write `out/astra/<date>/memo.md` and stop.

## What the memo contains

Use these headings, in this order. Keep it short. Every number is copied from a file of today and names the file.

1. **Regime.** From `macro-regime`, `vix-term-structure` and `cftc-hedge-fund-positioning`: the regime count, the red flags, contango or backwardation, and what the leveraged funds hold.
2. **What the funds bought.** From `sec-13f-tracker` and `insider-buys`: the biggest new and added positions, and the biggest insider buys.
3. **Strategies run today.** One line per strategy: its key numbers (return, volatility, drawdown, Sharpe, whatever its output prints), the verdict PASS or KILL, and the reason for a KILL.
4. **Paper book proposal.** Only from strategies that passed. Size every position with `thorp-kelly-sizing`. Cap the total like `bridgewater-all-weather` does: no leverage, and no single position above the 0.5% risk limit. If nothing passed, write "no trades".
5. **What failed.** Every bot, strategy or data source that failed, with the error in one line.
6. **What to check by hand.** At most five items for the human, the ones where the data was thin, stale or in conflict.

Paper only. No live orders. No promises about performance.
