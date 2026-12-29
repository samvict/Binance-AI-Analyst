#!/usr/bin/env python3
"""Deduplicated Telegram alerts for fresh early-impulse WATCH states."""
import html
import json
import os
import time
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path

TOKEN = os.environ.get("TELEGRAM_BOT_TOKEN")
CHAT_ID = os.environ.get("TELEGRAM_CHAT_ID")
REPORT = Path("reports/latest.json")
STATE = Path("reports/early_impulse_alert_state.json")


def send(text):
    url = f"https://api.telegram.org/bot{TOKEN}/sendMessage"
    data = urllib.parse.urlencode({
        "chat_id": CHAT_ID, "text": text, "parse_mode": "HTML",
        "disable_web_page_preview": "true",
    }).encode()
    request = urllib.request.Request(url, data=data, method="POST")
    for attempt in range(3):
        try:
            with urllib.request.urlopen(request, timeout=25) as response:
                result = json.loads(response.read().decode("utf-8"))
            if not result.get("ok"):
                raise RuntimeError("Telegram rejected early-impulse alert")
            return
        except urllib.error.URLError as exc:
            if attempt == 2 or not isinstance(exc.reason, (ConnectionResetError, TimeoutError, OSError)):
                raise
            time.sleep(2 ** (attempt + 1))


def main():
    if not TOKEN or not CHAT_ID:
        print("Telegram early-impulse alerts skipped: credentials are not configured.")
        return
    report = json.loads(REPORT.read_text(encoding="utf-8"))
    radar = report.get("early_impulse_radar", {})
    if radar.get("status") != "available":
        print("Early-impulse alerts skipped: fresh 1m data unavailable.")
        return
    state = json.loads(STATE.read_text(encoding="utf-8")) if STATE.exists() else {}
    sent = state.get("sent", {})
    now = int(time.time())
    candidates = []
    for market_name, market in radar.get("markets", {}).items():
        if market.get("status") != "available":
            continue
        for item in market.get("candidates", []):
            if item.get("status") not in ("IMPULSE_BUILDING", "IMPULSE_CONFIRMED"):
                continue
            key = f"{item['market']}:{item['symbol']}:{item['direction']}"
            previous = sent.get(key, {})
            candle_time = int(item.get("candle_close_time", 0))
            # One alert per fresh 1m candle; repeat only after 20 minutes or a higher score.
            if candle_time <= int(previous.get("candle_close_time", 0)):
                continue
            if now - int(previous.get("sent_at", 0)) < 1200 and int(item["score"]) <= int(previous.get("score", 0)):
                continue
            candidates.append((item["score"], key, item))
    candidates.sort(key=lambda x: x[0], reverse=True)
    sent_now = 0
    for score, key, item in candidates[:8]:
        direction = "🟢 LONG WATCH" if item["direction"] == "LONG" else "🔴 SHORT WATCH"
        if item["market"] == "Spot":
            source_label = "Binance Spot"
        else:
            providers = item.get("data_sources", [])
            source_label = " + ".join(providers) if providers else "Зовнішні Futures-дані"
            source_label += " — крос-біржове WATCH-підтвердження, не Binance-native"
        tags = "\n".join("• " + html.escape(x) for x in item.get("tags", [])[:5])
        positioning_parts = []
        if item.get("oi_change_5m_avg_pct") is not None:
            positioning_parts.append(
                f"OI 5m {item['oi_change_5m_avg_pct']:+.3f}% ({item.get('oi_source_count', 1)} дж.)"
            )
        if item.get("funding_rate_8h_avg_pct") is not None:
            positioning_parts.append(
                f"Funding 8h {item['funding_rate_8h_avg_pct']:+.4f}% "
                f"({item.get('funding_source_count', 1)} дж.)"
            )
        positioning_line = (
            "Деривативи: " + " · ".join(positioning_parts) + "\\n"
            if positioning_parts else ""
        )
        confirmation_line = (
            f"Підтвердження: {item.get('source_count', 1)} джерела; розбіжність ціни "
            f"{item.get('price_divergence_pct', '—')}%\n"
            if item["market"] != "Spot" else ""
        )
        message = (
            f"⚡ <b>РАННІЙ ІМПУЛЬС — {html.escape(item['symbol'])}</b>\n"
            f"Джерело: {html.escape(source_label)}\n"
            f"{direction} · <b>{html.escape(item['label'])}</b>\n"
            + positioning_line
            + f"Оцінка: <b>{score}/100</b>\n"
            f"Ціна: <b>{item['price']}</b>\n"
            f"Рух 3 хв: {item['move_3m_pct']:+.3f}% · 5 хв: {item['move_5m_pct']:+.3f}%\n"
            f"Обсяг 1m: <b>{item['volume_ratio_1m']}x</b> · пробій 15m: "
            f"{'так' if item['breakout_15m'] else 'ще ні'}\n"
            + confirmation_line
            + f"{tags}\n\n"
            + "⚠️ Це раннє WATCH-попередження, не підтверджений торговий сигнал і не команда на вхід. "
              "Дочекайся окремого підтвердження за правилами торгового сценарію."
        )
        send(message)
        sent[key] = {
            "candle_close_time": int(item["candle_close_time"]),
            "sent_at": now, "score": int(score),
        }
        sent_now += 1
        time.sleep(0.35)
    state["sent"] = sent
    STATE.parent.mkdir(exist_ok=True)
    STATE.write_text(json.dumps(state, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    print(f"Early-impulse Telegram alerts sent: {sent_now}")


if __name__ == "__main__":
    main()
