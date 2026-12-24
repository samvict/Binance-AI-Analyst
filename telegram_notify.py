#!/usr/bin/env python3
"""Send the freshly generated Binance market scan to the configured Telegram chat."""
import html
import json
import os
import urllib.parse
import urllib.request
from pathlib import Path

token = os.environ["TELEGRAM_BOT_TOKEN"]
chat_id = os.environ["TELEGRAM_CHAT_ID"]
report = json.loads(Path("reports/latest.json").read_text(encoding="utf-8"))
markets = report.get("markets", [])
if len(markets) < 2:
    raise RuntimeError("Market report must contain Spot and USD-M Futures")

def safe(value):
    return html.escape(str(value))

def market_summary(market):
    lines = [
        f"<b>{safe(market.get('market', 'Market'))}</b>",
        f"Пари: {market.get('pairs_count', 0)} | 🟢 {market.get('advancers', 0)} / 🔴 {market.get('decliners', 0)}",
        f"Середня зміна: {market.get('average_change_pct', 0):+.2f}%"
    ]
    gainers = market.get("gainers", [])[:3]
    losers = market.get("losers", [])[:3]
    if gainers:
        lines.append("Зростання: " + ", ".join(
            f"{safe(x['symbol'])} {x['change_pct']:+.2f}%" for x in gainers
        ))
    if losers:
        lines.append("Падіння: " + ", ".join(
            f"{safe(x['symbol'])} {x['change_pct']:+.2f}%" for x in losers
        ))
    return "\n".join(lines)

def fmt_price(value):
    number = float(value)
    return f"{number:.8f}".rstrip("0").rstrip(".")

spot, futures = markets[0], markets[1]
setups = futures.get("entry_setups", [])
setup_lines = []
for item in setups[:5]:
    setup_lines.extend([
        f"<b>{safe(item['symbol'])} — {safe(item['signal'])}</b>",
        f"Вхід: {fmt_price(item['entry_zone_low'])}–{fmt_price(item['entry_zone_high'])}",
        f"SL: {fmt_price(item['stop_loss'])} | TP1: {fmt_price(item['take_profit_1'])} | TP2: {fmt_price(item['take_profit_2'])}",
        f"Ризик: {item['risk_pct']}% | R:R {safe(item['risk_reward_tp1'])}/{safe(item['risk_reward_tp2'])}",
        f"Узгодженість: {item.get('confidence_score', '—')}/100 — {safe(item.get('confidence_label', 'не оцінено'))}",
        safe(item.get("status", "")),
    ])

message = (
    "🤖 <b>Binance AI Analyst — новий звіт</b>\n"
    f"🕒 {safe(report.get('generated_at', 'час невідомий'))}\n\n"
    f"{market_summary(spot)}\n\n"
    f"{market_summary(futures)}\n\n"
    "🎯 <b>Сценарії Futures</b>\n"
    + ("\n".join(setup_lines) if setup_lines else
       "Немає підтвердженого якісного сценарію. Зараз — без входу.")
    + "\n\nℹ️ Це автоматичний технічний огляд, не гарантія результату. "
      "OI у звіті може бути із затримкою; незакрита 15m-свічка позначається WATCH."
)
if len(message) > 3900:
    message = message[:3850] + "\n\n…Звіт скорочено."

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
    raise RuntimeError("Telegram API rejected the market report")
print("Telegram market report sent successfully.")
