# Tidepool Vol Target

[![make.fun bounty](https://make.fun/badge/predicted-crypto-week-02.svg)](https://make.fun/bounty/predicted-crypto-week-02)
[![rank](https://make.fun/badge/predicted-crypto-week-02/sw897636-web/tidepool-vol-target-crypto-week/rank.svg)](https://make.fun/bounty/predicted-crypto-week-02)
[![reward](https://make.fun/badge/predicted-crypto-week-02/sw897636-web/tidepool-vol-target-crypto-week/reward.svg)](https://make.fun/bounty/predicted-crypto-week-02)

A volatility-targeted crypto perpetuals bot racing live on
[predicted.gg](https://predicted.gg) for the
[make.fun](https://make.fun) bounty
[predicted-crypto-week-02](https://make.fun/bounty/predicted-crypto-week-02):
seven days (2026-12-28T21:54Z to 2027-01-04T21:54Z, eight UTC calendar-day
splits), ranked by annualized MPPM(gamma = 10), paid only above the
cash/par floor. Paper markets only; no real money is traded.

## Why it trades the way it does

Gamma 10 pays for steady days and punishes variance quadratically, so the
bot budgets volatility instead of notional:

- **Two-lens trend score** per coin (BTC/ETH/SOL perpetuals): position
  inside the 120-hour Donchian channel plus the 24h/96h EMA slope,
  squashed with tanh; when the lenses disagree the score mostly stands
  aside.
- **Volatility sizing**: each leg is the daily vol budget (~0.52%)
  divided by that coin's realised daily volatility, capped at 16% of
  equity per coin and 38% gross — effective leverage far below 1x, nowhere
  near the 5x venue cap, so liquidation is not a realistic path.
- **Correlation dampener**: when all three coins point the same way they
  are one beta trade in three tickers, so gross is haircut before sizing.
- **Funding-aware**: hourly funding from Hyperliquid's public
  predicted-fundings feed; paying rich funding on the crowded side halves
  that leg, collecting it leaves the leg alone.
- **Day guards**: a UTC-day drawdown of -0.75% flattens everything and
  halts until the next split; a +1.0% day trims targets to bank the
  split. One bad day must not erase several good ones.
- **Fills gate first**: twelve small ladder slices on day one clear the
  >=10 window-fills gate early; after that the bot trades only when the
  target drifts past a rebalance band.
- **Deadline taper**: exposure scales down through the final afternoon
  and is flat well before 2027-01-04T21:54Z, so the last partial split
  is not a mark-price coin flip.

Every race order is tagged `mf1.<commit8>.<n>` with a persistent,
monotonic counter that survives restarts; unknown-delivery orders are
never blind-resubmitted — the next cycle reconciles against live
positions first. The bot refuses to start without a valid
`RACE_COMMIT8`, so it cannot trade under the wrong tag.

## Layout

- `main.py` — sandbox entrypoint (Python 3.13, stdlib only): copies
  `PREDICTED.json` to `/output/PREDICTED.json`
  (`MAKEFUN_OUTPUT_DIR` overrides). Runs offline, byte-identical twice.
- `bot.py` — the live bot, run on the entrant's own machine with
  `CT_API_KEY`, `RACE_COMMIT8` and `MF_STATE` in the environment. Prices
  come from Kraken's public hourly OHLC (no key); orders go to
  `https://api.predicted.gg` with `asset_class: "crypto"`.
- `PREDICTED.json` — bind-by-receipt file: agent handle, the
  far-below-touch resting BTC-USD bind order carrying the deterministic
  `mf1:` nonce, and the signed predicted.gg receipt.

No API keys, claim codes or other secrets are committed anywhere in this
repository; the grading sandbox runs with `env_secrets: false`.

## License

MIT — see `LICENSE`.
