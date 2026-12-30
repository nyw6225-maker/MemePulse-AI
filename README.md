# MemePulse AI

Paper-trading simulator for pump.fun tokens. No wallet, no private keys, no real orders.

## Render (Web Service)
- Build: `pip install -r requirements.txt`
- Start: `python main.py`
- Environment: `TELEGRAM_BOT_TOKEN`, `TELEGRAM_CHAT_ID`
- Optional: `MIN_LIQUIDITY` (default 100000), `SOLANA_RPC_URL`

State is kept in memory and is lost on restart.
