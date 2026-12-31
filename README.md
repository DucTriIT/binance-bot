# Binance Price Alert & Cycle Analysis Bot

Reads public market prices only. No Binance API key is required and it does not place orders.

## Auto Run (Windows)

1. Install Python 3.9 or newer, and make sure to tick **"Add python.exe to PATH"**.
2. Double-click `start.bat`. On the first run, it installs dependencies and walks you through connecting Telegram, then monitors continuously.
3. To run automatically at startup, double-click `autostart.bat`. Double-click it again to disable.

The bot checks signals every 5 minutes and only messages when the conclusion changes (for example, `HOLD -> BUY`). Every 12 hours it sends a short heartbeat message so you know it is alive. Your PC must stay awake and connected to the internet. Only open one bot window, or messages will be sent twice.

Each signal includes a button to open that coin's spot page on Binance. The bot does not place orders automatically. Send `/signal` to the bot to request the current conclusion anytime; it replies in about 15–30 seconds.

Your Telegram token is stored in `.env` — do not share this file with anyone.

## AI Post Rating (Experimental)

Double-click `setup-ai.bat` to sign in to Claude Code with a paid Claude plan. While `watch` runs, Claude labels each new influencer post as positive, negative, neutral or irrelevant. Usage counts toward your plan's limits.

The label is only written to the journal as a trial factor. It never changes a signal. Claude runs with all tools off and never receives the bot's keys. If it fails, the bot carries on and retries every hour. To turn it off, set `"enabled": false` under `"ai"` in `config.json`.

## Manual Commands (Optional)

```text
python -m pip install -r requirements.txt
python bot.py setup
python bot.py watch
python bot.py signal
python bot.py posts
python bot.py ai
python bot.py compare
python bot.py analyze
