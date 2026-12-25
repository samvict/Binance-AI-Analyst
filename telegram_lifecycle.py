#!/usr/bin/env python3
"""Notify Telegram when an observed signal lifecycle status changes."""
import html
import json
import os
import urllib.parse
import urllib.request
from pathlib import Path

TOKEN = os.environ["TELEGRAM_BOT_TOKEN"]
CHAT_ID = os.environ["TELEGRAM_CHAT_ID"]
JOURNAL = Path("reports/signal_journal.json")
STATE = Path("reports/lifecycle_alert_state.json")


def send(message):
    data = urllib.parse.urlencode({
        "chat_id": CHAT_ID, "text": message, "parse_mode": "HTML",
        "disable_web_page_preview": "true",
    }).encode()
    request = urllib.request.Request(
        f"https://api.telegram.org/bot{TOKEN}/sendMessage", data=data, method="POST"
    )
    with urllib.request.urlopen(request, timeout=20) as response:
        result = json.loads(response.read().decode("utf-8"))
    if not result.get("ok"):
        raise RuntimeError("Telegram rejected lifecycle notification")


def main():
    journal = json.loads(JOURNAL.read_text(encoding="utf-8")) if JOURNAL.exists() else {}
    state = json.loads(STATE.read_text(encoding="utf-8")) if STATE.exists() else {}
    sent = set(state.get("sent_events", []))
    labels = {
        "TP1_PRICE_TOUCHED": "ціна спостерігається на рівні TP1",
        "TP2_PRICE_TOUCHED": "ціна спостерігається на рівні TP2",
        "SL_PRICE_TOUCHED": "ціна спостерігається на рівні Stop Loss",
        "THESIS_WEAKENED": "технічна теза ослабла: ціна перетнула EMA200",
        "ACTIVE": "ціна повернулась у межі початкового сценарію",
    }
    count = 0
    for event in journal.get("lifecycle_changes", []):
        event_id = f"{event.get('id')}:{event.get('to')}"
        if event_id in sent:
            continue
        status = event.get("to", "")
        symbol = html.escape(str(event.get("symbol", "")))
        direction = html.escape(str(event.get("direction", "")))
        price = float(event.get("price", 0) or 0)
        message = (
            f"🔔 <b>Оновлення сценарію {direction} — {symbol}</b>\n"
            f"{html.escape(labels.get(status, status))}\n"
            f"Остання спостережена ціна: <b>{price:.8f}</b>\n"
            "Це перевірка останньої доступної ціни, а не підтвердження виконання ордера. "
            "Перевір свічки та ліквідність вручну."
        )
        send(message)
        sent.add(event_id)
        count += 1
    state["sent_events"] = sorted(sent)[-1000:]
    STATE.write_text(json.dumps(state, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    print(f"Lifecycle notifications sent: {count}")


if __name__ == "__main__":
    main()
