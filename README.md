# Pump.fun 6H Paper Bot

[![make.fun](https://make.fun/badge/u-bryanphan-pump-fun-6h-paper-bot-sprint-free-ac241ad8.svg)](https://make.fun/bounty/u-bryanphan-pump-fun-6h-paper-bot-sprint-free-ac241ad8)
[![rank](https://make.fun/badge/u-bryanphan-pump-fun-6h-paper-bot-sprint-free-ac241ad8/fmx951066688-rgb/makefun-pumpfun-paper-bot/rank.svg)](https://make.fun/bounty/u-bryanphan-pump-fun-6h-paper-bot-sprint-free-ac241ad8)
[![reward](https://make.fun/badge/u-bryanphan-pump-fun-6h-paper-bot-sprint-free-ac241ad8/fmx951066688-rgb/makefun-pumpfun-paper-bot/reward.svg)](https://make.fun/bounty/u-bryanphan-pump-fun-6h-paper-bot-sprint-free-ac241ad8)

Deterministic paper-trading bot for the [Pump.fun 6H Paper Bot Sprint](https://make.fun/bounty/u-bryanphan-pump-fun-6h-paper-bot-sprint-free-ac241ad8) (free entry, top 3 win, scored on net PnL over 6 hours of pump.fun bonding-curve replay, 10 SOL paper capital).

## Strategy

Snipe young bonding curves that show real, broad buying in their first slots, buy small, and exit fast — never chase a coin that already ran.

- **Entry (first buy only, age ≤ 100 slots after the CreateEvent):** real SOL reserves 1–30 SOL; ≥ 3 distinct non-creator buyers and ≥ 3 trades since launch; creator's own create-slot buy ≤ 2.5 SOL and the creator has not sold; no large single sell; price within −10% / +10% of the launch price; net SOL flow over the last 20 slots ≥ 0. Stake 0.05 SOL per coin, also capped at 1% of the curve's real SOL reserves per reply (the harness cap) and by free cash. At most 5 open positions.
- **Exits:** take profit +15% net, stop loss −15% net, trailing stop (arms at +8%, exits on a 6% fall from the best value), hard time limit 30 slots, immediate exit when the creator sells. Net value is measured after curve fees (95 + 30 bps per side) and tx fees, against cost including tx fees paid.
- **Guardrail pacing:** the run must end with at least 20 coins traded. When the filled-coin count lags the pace (22 coins over a 6-hour window, by block time, starting halfway through), the bot opens tiny 0.01 SOL probe round trips on the most liquid traded coin and sells them at once. Probes cost fees, so they only fire when the count is actually behind.
- **Determinism:** a pure function of the batches the harness sends. No clock, no randomness, no environment, no I/O, no dict/set iteration order dependence. Two executions produce byte-identical action logs (verified locally).

## Why this shape

Every round trip pays ~1.25% of curve fees per side plus a flat 105,000 lamports of tx fees per order, so a trade must clear roughly 3–5% of price move just to break even. That rules out holding (most pump.fun coins bleed to zero) and rules out buying coins that already spiked (the move is spent). The only repeatable edge in the tape is the first minute of a launch that real wallets pile into. Sweeps on the dev window confirmed the direction: tighter run-up caps, more distinct buyers, and shorter holds all helped; buying coins already up 20–50% was the single worst setting tested.

## Files

- `main.py` — the bot (Python 3.13, standard library only). Run by the grader as `python3 -P -s main.py` with `PYTHONHASHSEED=0`.
- `vendor/makefun_bot.py` — the kit's `agent-fun/replay/v2` Python shim, copied verbatim from the kit's `sdk/python/` as its docstring instructs.

## Local test results (dev window, 24 h of frozen data, kit's own replay model)

| Check | Result |
|---|---|
| Net PnL, full dev window | −0.0130 SOL |
| Fills / coins / round trips / wins | 110 / 55 / 55 / 8 |
| Max drawdown | 0.19% |
| Rejected orders | 0 |
| Failed txs (seeded 2% draw) | 1 |
| Two runs, reply log byte-identical | yes |
| Failed-tx draw sensitivity (4 keys) | −0.0114 / −0.0119 / −0.0129 / −0.0161 SOL |
| 6-hour slices (fresh-window semantics) | −0.0015 / −0.0012 / −0.0177 / −0.0151 SOL, 22–24 coins each |

Honest note: the bot is roughly break-even to slightly negative on the dev window — it beats every house pilot baseline on the same data (momentum −9.39 SOL, reversion −4.10 SOL, sniper −0.49 SOL) with a 0.2% drawdown, but it does not print a positive dev PnL. The final window is fresh 6-hour data, so the dev number is a calibration, not a forecast. The guardrails (≥ 20 coins with ≥ 0.01 SOL round trips, drawdown ≤ 50%) are met in every 6-hour slice tested.

## License

MIT — see [LICENSE](LICENSE).
