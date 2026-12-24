#!/usr/bin/env python3
"""Send a one-time Telegram connectivity test with the latest market snapshot."""
import json
import os
import urllib.parse
import urllib.request
from pathlib import Path

token = os.environ["TELEGRAM_BOT_TOKEN"]
chat_id = os.environ["TELEGRAM_CHAT_ID"]

report = json.loads(Path("reports/latest.json").read_text(encoding="utf-8"))
spot, futures = report["markets"]
def top_lines(market):
    return "\n".join(
        f"• {item['symbol']}: {item['change_pct']:+.2f}%"
        for item in market.get("gainers", [])[:3]
    ) or "Немає даних"

message = (
    "🟢 <b>Binance AI Analyst — тест успішний!</b>\n"
    "Telegram-підключення працює.\n\n"
    f"🕒 Звіт: {report['generated_at']}\n\n"
    "📈 <b>Spot — топ зростання за 24 год:</b>\n"
    f"{top_lines(spot)}\n\n"
    "📊 <b>USD-M Futures — топ зростання за 24 год:</b>\n"
    f"{top_lines(futures)}\n\n"
    "ℹ️ Це ринковий огляд, не рекомендація відкривати угоду."
)

url = f"https://api.telegram.org/bot{token}/sendMessage"
data = urllib.parse.urlencode({
    "chat_id": chat_id,
    "text": message,
    "parse_mode": "HTML",
    "disable_web_page_preview": "true",
}).encode()
request = urllib.request.Request(url, data=data, method="POST")
with urllib.request.urlopen(request, timeout=20) as response:
    result = json.loads(response.read().decode("utf-8"))
if not result.get("ok"):
    raise RuntimeError("Telegram API rejected the message")
print("Telegram test message sent.")
