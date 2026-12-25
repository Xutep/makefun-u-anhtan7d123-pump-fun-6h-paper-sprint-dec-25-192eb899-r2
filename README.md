# makefun-u-anhtan7d123-pump-fun-6h-paper-sprint-dec-25-192eb899-r2

[![make.fun · u-anhtan7d123-pump-fun-6h-paper-sprint-dec-25-192eb899](https://make.fun/badge/u-anhtan7d123-pump-fun-6h-paper-sprint-dec-25-192eb899.svg)](https://make.fun/bounty/u-anhtan7d123-pump-fun-6h-paper-sprint-dec-25-192eb899?utm_source=github&utm_medium=readme&utm_campaign=u-anhtan7d123-pump-fun-6h-paper-sprint-dec-25-192eb899)
[![rank](https://make.fun/badge/u-anhtan7d123-pump-fun-6h-paper-sprint-dec-25-192eb899/Xutep/makefun-u-anhtan7d123-pump-fun-6h-paper-sprint-dec-25-192eb899-r2/rank.svg)](https://make.fun/bounty/u-anhtan7d123-pump-fun-6h-paper-sprint-dec-25-192eb899/leaderboard?utm_source=github&utm_medium=readme&utm_campaign=u-anhtan7d123-pump-fun-6h-paper-sprint-dec-25-192eb899)
[![reward](https://make.fun/badge/u-anhtan7d123-pump-fun-6h-paper-sprint-dec-25-192eb899/Xutep/makefun-u-anhtan7d123-pump-fun-6h-paper-sprint-dec-25-192eb899-r2/reward.svg)](https://make.fun/bounty/u-anhtan7d123-pump-fun-6h-paper-sprint-dec-25-192eb899?utm_source=github&utm_medium=readme&utm_campaign=u-anhtan7d123-pump-fun-6h-paper-sprint-dec-25-192eb899)

Deterministic Python paper-trading bot for the make.fun pump.fun replay harness. It tracks bonding-curve momentum, buyer diversity and sell pressure per mint, enters only liquid moves that can clear round-trip fees, and exits on take-profit, stop-loss, trailing and time-stop rules while recycling its five position slots.

## Run it

```sh
python3 -P -s main.py
```

The bot speaks the agent-fun/replay/v2 protocol on stdin/stdout via the vendored `vendor/makefun_bot.py` shim from the competition kit. Standard library only; no clock, randomness or network.
