#!/usr/bin/env python3
"""Send one-time Telegram alerts for newly confirmed Futures LONG/SHORT setups."""
import html
import json
import os
import urllib.parse
import urllib.request
from pathlib import Path

TOKEN = os.environ["TELEGRAM_BOT_TOKEN"]
CHAT_ID = os.environ["TELEGRAM_CHAT_ID"]
REPORT_PATH = Path("reports/latest.json")
STATE_PATH = Path("reports/alert_state.json")


def safe(value):
    return html.escape(str(value))


def fmt_price(value):
    number = float(value)
    return f"{number:.8f}".rstrip("0").rstrip(".")


report = json.loads(REPORT_PATH.read_text(encoding="utf-8"))
futures = next(
    (market for market in report.get("markets", [])
     if market.get("market") == "USD-M Futures"),
    {},
)
state = json.loads(STATE_PATH.read_text(encoding="utf-8")) if STATE_PATH.exists() else {}
sent = set(state.get("sent_alert_ids", []))
new_ids = []

for setup in futures.get("entry_setups", []):
    signal = setup.get("signal")
    if signal not in ("LONG", "SHORT") or not setup.get("candle_15m_closed"):
        continue

    alert_id = ":".join((
        str(setup.get("symbol", "")),
        str(signal),
        str(setup.get("candle_15m_open_time", "")),
    ))
    if alert_id in sent:
        continue

    direction_emoji = "🟢" if signal == "LONG" else "🔴"
    reasons = setup.get("reasons", [])
    reason_text = "\n".join(f"• {safe(reason)}" for reason in reasons[:3])
    funding = setup.get("funding_rate_pct")
    funding_text = f"{funding:+.5f}%" if funding is not None else "немає даних"
    oi = setup.get("open_interest_change_24h_pct")
    oi_text = f"{oi:+.3f}%" if oi is not None else "немає даних"

    message = (
        f"🚨 <b>ПІДТВЕРДЖЕНИЙ {signal} — {safe(setup.get('symbol'))}</b>\n"
        "Binance AI Analyst · USD-M Futures\n\n"
        f"💰 Поточна ціна: <b>{fmt_price(setup['price'])}</b>\n"
        f"🎯 Зона входу: <b>{fmt_price(setup['entry_zone_low'])} – "
        f"{fmt_price(setup['entry_zone_high'])}</b>\n"
        f"🛑 Stop Loss: <b>{fmt_price(setup['stop_loss'])}</b>\n"
        f"✅ Take Profit 1: <b>{fmt_price(setup['take_profit_1'])}</b>\n"
        f"✅ Take Profit 2: <b>{fmt_price(setup['take_profit_2'])}</b>\n"
        f"⚖️ Розрахунковий ризик: {setup['risk_pct']}% · R:R 1:1 / 1:2\n"
        f"🧭 Узгодженість: <b>{setup.get('confidence_score', '—')}/100</b> — {safe(setup.get('confidence_label', 'не оцінено'))}\n"
        f"📊 RSI 1h: {setup.get('rsi_1h', '—')} · Обсяг: "
        f"{setup.get('volume_vs_20h_avg', '—')}x від середнього\n"
        f"Funding: {funding_text} · OI 24h: {oi_text}\n\n"
        f"Підстави:\n{reason_text}\n\n"
        "⚠️ Сигнал сформовано за технічними правилами, не гарантує результату. "
        "Перевір ціну та ризик перед будь-яким рішенням."
    )

    url = f"https://api.telegram.org/bot{TOKEN}/sendMessage"
    data = urllib.parse.urlencode({
        "chat_id": CHAT_ID,
        "text": message,
        "parse_mode": "HTML",
        "disable_web_page_preview": "true",
    }).encode()
    request = urllib.request.Request(url, data=data, method="POST")
    with urllib.request.urlopen(request, timeout=20) as response:
        result = json.loads(response.read().decode("utf-8"))
    if not result.get("ok"):
        raise RuntimeError("Telegram API rejected a confirmed-signal alert")

    sent.add(alert_id)
    new_ids.append(alert_id)
    # Persist immediately after each accepted message so retries don't duplicate it.
    state["sent_alert_ids"] = sorted(sent)[-300:]
    STATE_PATH.parent.mkdir(exist_ok=True)
    STATE_PATH.write_text(json.dumps(state, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    print(f"Confirmed {signal} alert sent for {setup.get('symbol')}.")

if not new_ids:
    print("No new confirmed LONG/SHORT setups; no urgent alert sent.")
