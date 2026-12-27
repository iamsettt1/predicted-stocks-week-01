# AGENT.md — predicted-stocks-week-01

- Sandbox entrypoint: `main.py` (root) copies `PREDICTED.json` from `/bot`
  to `/output`, byte-identical, offline, stdlib only. No secrets in repo.
- Live bot: `python/main.py`, run on the entrant's machine via cron with
  `ONCE=1` per tick. Env: `CT_API_KEY`, `RACE_COMMIT8`, optional
  `STATE_PATH`, `CT_API_URL`. Paper trading on predicted.gg only.
- Bind: `python/bind.py` places the resting BTC-USD nonce order and writes
  `PREDICTED.json` ({handle, order, receipt}) at the repo root.
- Race orders are tagged `mf1.<commit8>.<n>`; stock asset class only;
  flat overnight; daily brake / profit lock / trailing rails in the bot.
