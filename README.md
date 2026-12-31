# Binance Price Alert & Cycle Analysis Bot

Reads public market prices only. No Binance API key is required and it does not place orders.

## Auto Run (Windows)

1. Install Python 3.9 or newer, and make sure to tick **"Add python.exe to PATH"**.
2. Double-click `start.bat`. On the first run, it installs dependencies and walks you through connecting Telegram, then monitors continuously.
3. To run automatically at startup, double-click `autostart.bat`. Double-click it again to disable.

The bot checks signals every 5 minutes and only messages when the conclusion changes (for example, `HOLD -> BUY`). Every 12 hours it sends a short heartbeat message so you know it is alive. Your PC must stay awake and connected to the internet. Only open one bot window, or messages will be sent twice.

Each signal includes a button to open that coin's spot page on Binance. The bot does not place orders automatically. Send `/signal` to the bot to request the current conclusion anytime; it replies in about 15–30 seconds.

Your Telegram token is stored in `.env` — do not share this file with anyone.

## Manual Commands (Optional)

```text
python -m pip install -r requirements.txt
python bot.py setup
python bot.py watch
python bot.py signal
python bot.py posts
python bot.py compare
python bot.py analyze
