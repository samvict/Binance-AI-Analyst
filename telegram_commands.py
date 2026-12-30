#!/usr/bin/env python3
"""Answer lightweight Telegram commands from the latest saved Binance report."""
import html
import json
import os
import urllib.error
import time
import urllib.parse
import urllib.request
from pathlib import Path

TOKEN = os.environ["TELEGRAM_BOT_TOKEN"]
CHAT_ID = str(os.environ["TELEGRAM_CHAT_ID"])
STATE_PATH = Path("reports/bot_commands_state.json")
REPORT_PATH = Path("reports/latest.json")
JOURNAL_PATH = Path("reports/signal_journal.json")
BACKTEST_PATH = Path("reports/backtest_latest.json")
API = f"https://api.telegram.org/bot{TOKEN}/"


def api(method, params=None):
    data = urllib.parse.urlencode(params or {}).encode()
    request = urllib.request.Request(API + method, data=data, method="POST")
    # Polling and command registration are idempotent; retry transient network/5xx
    # failures so one Telegram edge reset cannot suppress the entire market report.
    retryable = method in {"getUpdates", "setMyCommands"}
    attempts = 3 if retryable else 1
    for attempt in range(attempts):
        try:
            with urllib.request.urlopen(request, timeout=15) as response:
                result = json.loads(response.read().decode("utf-8"))
            if not result.get("ok"):
                raise RuntimeError(f"Telegram API error: {method}")
            return result.get("result")
        except urllib.error.HTTPError as exc:
            if not retryable or (exc.code != 429 and exc.code < 500) or attempt + 1 >= attempts:
                raise
        except (urllib.error.URLError, TimeoutError, ConnectionError):
            if not retryable or attempt + 1 >= attempts:
                raise
        time.sleep(1.5 * (attempt + 1))
    raise RuntimeError(f"Telegram API request failed after retries: {method}")


def send(chat_id, message):
    api("sendMessage", {
        "chat_id": str(chat_id), "text": message,
        "parse_mode": "HTML", "disable_web_page_preview": "true",
    })


def safe(value):
    return html.escape(str(value))


def price(value):
    try:
        return f"{float(value):.8f}".rstrip("0").rstrip(".")
    except (TypeError, ValueError):
        return "—"


def build_reply(command, report, journal, args=None):
    args = args or []
    markets = report.get("markets", [])
    spot = next((m for m in markets if m.get("market") == "Spot"), {})
    futures = next((m for m in markets if m.get("market") == "USD-M Futures"), {})
    setups = [x for x in futures.get("entry_setups", []) if x.get("signal") in ("LONG", "SHORT")]
    if command in ("/start", "/help"):
        return (
            "🤖 <b>Binance AI Analyst — команди</b>\n"
            "/market — стан ринку Spot і Futures\n"
            "/top — найсильніші монети для спостереження\n"
            "/long — підтверджені LONG-сценарії\n"
            "/short — підтверджені SHORT-сценарії\n"
            "/watchlist або /early — ранні імпульси (WATCH)\n"
            "/best — найкращі можливості ринку\n"
            "/setups — поточні сценарії\n"
            "/performance — статистика результатів живих сигналів\n"
            "/backtest — історичний тест правил входу\n"
            "/methods — сигнали за різними методиками та індикаторами\n"
            "/macd — експериментальні MACD + EMA перетини з входом, SL і TP\n"
            "/explain SYMBOL — пояснення оцінки\n"
            "/risk SYMBOL ДЕПОЗИТ РИЗИК% [ПЛЕЧЕ] — розмір позиції\n"
            "/status — стан останнього сканування\n"
            "/onchain — Ethereum gas і великі перекази Etherscan\n"
            "/derivatives — агреговані OI, Funding і ліквідації ринку"
        )
    if command == "/market":
        return (
            "🌐 <b>Ринок Binance</b>\n"
            + "\n".join(
                f"<b>{safe(m.get('market'))}</b>: {m.get('pairs_count', 0)} пар; "
                f"🟢 {m.get('advancers', 0)} / 🔴 {m.get('decliners', 0)}; "
                f"середня зміна {m.get('average_change_pct', 0):+.2f}%"
                for m in (spot, futures)
            )
        )
    if command in ("/top", "/best"):
        rows = futures.get("market_opportunities", [])[:7]
        return "🏆 <b>TOP WATCH</b>\n" + ("\n".join(
            f"• {safe(x['symbol'])} — {safe(x['direction'])}, {x.get('score', 0)}/100"
            for x in rows
        ) if rows else "Поки немає кандидатів.")
    if command in ("/long", "/short"):
        direction = command[1:].upper()
        rows = [x for x in setups if x.get("signal") == direction]
        return f"🎯 <b>{direction} — підтверджені сценарії</b>\n" + ("\n".join(
            f"• <b>{safe(x['symbol'])}</b> | вхід {price(x.get('entry_zone_low'))}–"
            f"{price(x.get('entry_zone_high'))} | SL {price(x.get('stop_loss'))} | "
            f"TP1 {price(x.get('take_profit_1'))} | TP2 {price(x.get('take_profit_2'))} | "
            f"оцінка {x.get('confidence_score', '—')}/100"
            for x in rows[:7]
        ) if rows else "Немає підтвердженого сценарію. Не форсуємо вхід.")
    if command in ("/watchlist", "/early"):
        radar_data = report.get("early_impulse_radar", {})
        radar = radar_data.get("markets", {})
        rows = []
        for market_name in ("Spot", "USD-M Futures"):
            market_radar = radar.get(market_name, {})
            if market_radar.get("status") == "available":
                rows.extend(market_radar.get("candidates", []))
        rows.sort(key=lambda x: x.get("score", 0), reverse=True)
        lines = ["⚡ <b>Радар ранніх імпульсів — WATCH, 1m</b>"]
        for market_name in ("Spot", "USD-M Futures"):
            item = radar.get(market_name, {})
            status = item.get("status", "даних немає")
            source = item.get("data_source", "джерело не визначено")
            coverage = (
                f" · перевірено {item.get('universe_candidates', 0)}/"
                f"{item.get('universe_total', item.get('universe_candidates', 0))}"
                f" · свіжі {item.get('fresh_symbols', 0)}/{item.get('universe_candidates', 0)}"
            )
            provider_coverage = item.get("source_coverage", {})
            if provider_coverage and market_name == "USD-M Futures":
                coverage += (
                    f" · OKX {provider_coverage.get('OKX', 0)}"
                    f" / Bitget {provider_coverage.get('Bitget', 0)}"
                    f" / Gate {provider_coverage.get('Gate', 0)}"
                )
            lines.append(
                f"\n<b>{safe(market_name)}</b>: {safe(status)} · джерело: {safe(source)}{coverage}"
            )
            if status != "available":
                errors = item.get("errors", [])
                if errors:
                    lines.append("Причина: " + safe("; ".join(errors[:2])))
        if rows:
            lines.append("\n<b>Кандидати:</b>")
            lines.extend(
                f"• <b>{safe(x['symbol'])}</b> — {safe(x['direction'])}, {x['score']}/100; "
                f"3m {x['move_3m_pct']:+.3f}%; обсяг {x['volume_ratio_1m']:.2f}x; "
                + (f"вхід {x['forecast_levels']['entry']:g} | SL {x['forecast_levels']['stop_loss']:g} | "
                   f"TP1 {x['forecast_levels']['take_profit_1']:g} | TP2 {x['forecast_levels']['take_profit_2']:g}"
                   if x.get("forecast_levels") else "рівні не розраховані") + "; "
                f"{safe('Binance Spot' if x['market'] == 'Spot' else (' + '.join(x.get('data_sources', [])) or 'external Futures'))}"
                + (f"; джерела {x.get('source_count', 1)}; розбіжність {x.get('price_divergence_pct', '—')}%"
                   if x['market'] != 'Spot' else "")
                + (f"; OI 5m {x['oi_change_5m_avg_pct']:+.3f}% ({x.get('oi_source_count', 1)} дж.)"
                   if x.get("oi_change_5m_avg_pct") is not None else "")
                + (f"; Funding 8h {x['funding_rate_8h_avg_pct']:+.4f}% ({x.get('funding_source_count', 1)} дж.)"
                   if x.get("funding_rate_8h_avg_pct") is not None else "")
                + (f"; {safe(', '.join(x.get('tags', [])[:3]))}" if x.get("tags") else "")
                for x in rows[:10]
            )
        else:
            lines.append("\nНемає кандидатів на доступних свіжих даних.")
        lines.append("\n⚠️ WATCH-попередження, не торговий сигнал і не підтвердження входу.")
        return "\n".join(lines)
    if command in ("/stats", "/performance"):
        summary = journal.get("summary", {})
        return "📚 <b>Результати підтверджених сигналів</b>\n" + "\n".join(
            f"{h}: TP {summary.get(h, {}).get('wins', 0)} · "
            f"SL {summary.get(h, {}).get('stops', 0)} · "
            f"оцінено {summary.get(h, {}).get('evaluated', 0)} · "
            f"win rate {summary.get(h, {}).get('win_rate_pct', '—')}"
            for h in ("1h", "4h", "12h", "24h")
        )
    if command == "/backtest":
        if not BACKTEST_PATH.exists():
            return "🧪 Історичний тест ще не сформував звіт. Спробуйте пізніше."
        try:
            bt = json.loads(BACKTEST_PATH.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            return "Не вдалося прочитати звіт історичного тесту."
        wf = bt.get("walk_forward", {})
        oos = wf.get("out_of_sample", {})
        stress = wf.get("out_of_sample_double_cost_stress", {})
        allp = bt.get("all_period", {})
        def metric(data, key, suffix=""):
            value = data.get(key)
            return "—" if value is None else f"{value}{suffix}"
        return (
            "🧪 <b>Історичний тест core LONG/SHORT правил</b>\n"
            f"Період: {bt.get('lookback_days', '—')} днів · символів: {bt.get('symbols_requested', 0)}\n"
            f"Угод: {allp.get('trades', 0)} · win rate: {metric(allp, 'win_rate_pct', '%')}\n"
            f"Очікування: {metric(allp, 'expectancy_r', ' R')} · PF: {metric(allp, 'profit_factor')}\n"
            f"<b>Out-of-sample:</b> {oos.get('trades', 0)} угод · win rate {metric(oos, 'win_rate_pct', '%')} · "
            f"expectancy {metric(oos, 'expectancy_r', ' R')} · PF {metric(oos, 'profit_factor')}\n"
            f"Стрес 2x витрат: expectancy {metric(stress, 'expectancy_r', ' R')} · PF {metric(stress, 'profit_factor')}\n"
            f"Статус: {safe(wf.get('status', 'невідомо'))}\n"
            "Не є прогнозом прибутку: funding не врахований, вибірка обмежена, адаптивний рейтинг окремо не перевірений."
        )
    if command == "/macd":
        rows = futures.get("macd_ema_setups", [])
        lines = ["🧪 <b>MACD + EMA Cross — експериментальні WATCH-сценарії</b>",
                 "Таймфрейм: 1h · EMA 9/21 · MACD 12/26/9 · лише закриті свічки."]
        for item in rows[:10]:
            lines.append(
                f"\n<b>{safe(item['symbol'])} — {safe(item['direction'])}</b> · "
                f"Вхід {price(item['entry'])} · SL {price(item['stop_loss'])} · "
                f"TP1 {price(item['take_profit_1'])} · TP2 {price(item['take_profit_2'])}"
            )
            lines.append(
                f"Ризик {item.get('risk_pct', '—')}% · R:R 1:1.5 / 1:2.5 · "
                f"обсяг {item.get('volume_ratio', '—')}x · EMA9 {price(item.get('ema9'))} / "
                f"EMA21 {price(item.get('ema21'))}"
            )
        if not rows:
            lines.append("Свіжих перетинів із підтвердженням MACD та обсягом зараз немає. Нові входи не форсуємо.")
        lines.append("\n⚠️ Експериментальний WATCH, не підтверджений сигнал. Не впливає на основні правила бота.")
        return "\n".join(lines)
    if command == "/methods":
        rows = futures.get("strategy_opportunities", [])[:8]
        if not rows:
            return (
                "🧭 <b>Мультистратегічний аналіз</b>\n"
                "Наразі немає узгоджених сигналів від щонайменше трьох незалежних методик. "
                "Це не означає, що ринок не рухається — просто підтвердження недостатнє."
            )
        labels = {
            "trend": "Тренд EMA/ADX/MACD",
            "momentum": "Momentum RSI/Stochastic/MACD",
            "breakout": "Пробій Donchian",
            "mean_reversion": "Bollinger/RSI reversal",
            "ichimoku": "Ichimoku",
            "volume_flow": "VWAP/OBV/Volume",
            "price_action": "Price Action/Fibonacci",
        }
        lines = ["🧭 <b>Незалежні методики — WATCH</b>"]
        for item in rows:
            lines.append(
                f"\n<b>{safe(item['symbol'])} — {safe(item['direction'])}</b> · "
                f"{item['independent_votes']} голосів · рейтинг {item['score']}/100 "
                f"(LONG {item['long_votes']} / SHORT {item['short_votes']})"
            )
            families = item.get("families", {})
            for key, vote in families.items():
                if vote.get("direction") in ("LONG", "SHORT"):
                    lines.append(
                        f"• {safe(labels.get(key, key))}: {safe(vote['direction'])} — "
                        f"{safe(vote.get('evidence', ''))}"
                    )
            if item.get("conflicts"):
                lines.append("Конфлікти: " + safe(", ".join(item["conflicts"])))
            levels = item.get("indicators", {})
            lines.append(
                f"RSI {levels.get('rsi_14', '—')} · ADX {levels.get('adx_14_approx', '—')} · "
                f"ATR {levels.get('atr_pct', '—')}% · обсяг {levels.get('volume_ratio', '—')}x"
            )
        lines.append(
            "\nWATCH, не наказ на відкриття угоди. Потрібне окреме підтвердження молодшого ТФ; "
            "рейтинг не є ймовірністю прибутку."
        )
        return "\n".join(lines)
    if command == "/setups":
        rows = futures.get("entry_setups", [])[:10]
        return "🎯 <b>Поточні сценарії Futures</b>\n" + ("\n".join(
            f"• <b>{safe(x.get('symbol'))}</b> — {safe(x.get('signal'))}; "
            f"вхід {price(x.get('entry_zone_low'))}–{price(x.get('entry_zone_high'))}; "
            f"SL {price(x.get('stop_loss'))}; TP1 {price(x.get('take_profit_1'))}; "
            f"TP2 {price(x.get('take_profit_2'))}; рейтинг {x.get('confidence_score', '—')}/100"
            for x in rows
        ) if rows else "Немає сценаріїв, що проходять поточні фільтри.")
    if command == "/explain":
        if not args:
            return "Вкажіть монету: /explain BTCUSDT"
        symbol = args[0].upper()
        setup = next((x for x in futures.get("entry_setups", []) if x.get("symbol") == symbol), None)
        opportunity = next((x for x in futures.get("market_opportunities", []) if x.get("symbol") == symbol), None)
        impulse = next((x for x in futures.get("early_impulses", []) if x.get("symbol") == symbol), None)
        ind = next((x for x in futures.get("technical_indicators", []) if x.get("symbol") == symbol), None)
        if not any((setup, opportunity, impulse, ind)):
            return f"Для {safe(symbol)} немає свіжих технічних даних у поточному кеші."
        lines = [f"🔎 <b>Пояснення {safe(symbol)}</b>"]
        if setup:
            lines += [
                f"Сценарій: {safe(setup.get('signal'))} ({safe(setup.get('status'))})",
                f"Рейтинг: {setup.get('confidence_score', '—')}/100; базова оцінка {setup.get('base_technical_score', '—')}",
                "Підстави: " + safe("; ".join(setup.get("reasons", []))),
            ]
        if opportunity:
            lines.append(f"Рейтинг WATCH: {opportunity.get('score')}/100; напрямок {safe(opportunity.get('direction'))}; 1h {safe(opportunity.get('trend_1h'))}; 4h {safe(opportunity.get('trend_4h'))}.")
            factors = opportunity.get("adaptive_score_adjustments", {})
            if factors:
                lines.append("Коригування: " + safe(", ".join(f"{k} {v:+d}" for k, v in factors.items())))
        if impulse:
            lines.append(f"Ранній імпульс: {impulse.get('score')}/100; " + safe(", ".join(impulse.get("tags", []))))
        if ind:
            lines.append(f"RSI 1h {ind.get('rsi_14')}; обсяг {ind.get('volume_vs_20h_avg')}x; тренд {safe(ind.get('trend'))}; вік індикатора {ind.get('indicator_age_minutes', '—')} хв.")
        lines.append("Оцінка — технічний рейтинг, не ймовірність прибутку.")
        return "\n".join(lines)
    if command == "/risk":
        if len(args) < 3:
            return "Формат: /risk BTCUSDT 1000 1 3\nДепозит у USDT, ризик у %, плече необов'язкове (за замовчуванням 1x)."
        symbol = args[0].upper()
        try:
            deposit, risk_pct = float(args[1]), float(args[2])
            leverage = float(args[3]) if len(args) > 3 else 1.0
            if deposit <= 0 or not 0 < risk_pct <= 5 or leverage < 1 or leverage > 125:
                raise ValueError()
        except ValueError:
            return "Перевір параметри: депозит > 0, ризик 0–5%, плече 1–125."
        setup = next((x for x in setups if x.get("symbol") == symbol), None)
        if not setup:
            return f"Немає підтвердженого сценарію для {safe(symbol)}. Розрахунок не виконано."
        entry, stop = float(setup.get("entry_reference", 0)), float(setup.get("stop_loss", 0))
        distance = abs(entry - stop)
        if not entry or not distance:
            return "Неможливо розрахувати розмір позиції: немає коректних entry/SL."
        risk_usdt = deposit * risk_pct / 100
        quantity = risk_usdt / distance
        notional = quantity * entry
        margin = notional / leverage
        return (
            f"🧮 <b>Розрахунок ризику — {safe(symbol)}</b>\n"
            f"Депозит: {deposit:.2f} USDT · ризик: {risk_pct:.2f}% = {risk_usdt:.2f} USDT\n"
            f"Entry: {price(entry)} · SL: {price(stop)} · відстань: {distance:.8f}\n"
            f"Розмір позиції: {quantity:.8f} {safe(symbol.replace('USDT', ''))}\n"
            f"Номінал: {notional:.2f} USDT · орієнтовна маржа при {leverage:g}x: {margin:.2f} USDT\n"
            "Без комісій, прослизання та funding; плече змінює маржу, а не грошовий ризик за заданим SL."
        )
    if command == "/onchain":
        item = report.get("onchain_ethereum", {})
        lines = ["⛓ <b>Ethereum On-chain Radar · Etherscan</b>"]
        lines.append(f"Статус: {safe(item.get('status', 'даних немає'))}")
        lines.append(f"Адреси під наглядом: {item.get('watch_addresses_count', 0)}")
        gas = item.get("gas", {})
        if gas:
            lines.append(
                f"Gas Gwei: safe {gas.get('safe_gwei', '—')} · "
                f"standard {gas.get('propose_gwei', '—')} · fast {gas.get('fast_gwei', '—')} · "
                f"base fee {gas.get('base_fee_gwei', '—')}"
            )
        transfers = item.get("large_transfers", [])
        if transfers:
            lines.append("<b>Великі перекази за останні 24h:</b>")
            lines.extend(
                f"• {safe(x.get('label'))}: {safe(x.get('direction'))} "
                f"{x.get('value_eth', 0):,.1f} ETH · {x.get('age_minutes', '—')} хв"
                for x in transfers[:10]
            )
        else:
            lines.append("Великих переказів у налаштованих адресах немає.")
        if item.get("message"):
            lines.append(safe(item["message"]))
        if item.get("errors"):
            lines.append("Помилки: " + safe("; ".join(item["errors"][:3])))
        return "\n".join(lines)
    if command == "/derivatives":
        lines = ["🌐 <b>Агрегований деривативний контекст</b>"]
        item = report.get("marketlight", {})
        lines.append("<b>Marketlight</b>")
        lines.append(f"Статус: {safe(item.get('status', 'даних немає'))}")
        if item.get("status") in ("available", "cached", "partial"):
            lines.append(
                f"Heatmap: {'свіжий' if item.get('heatmap_fresh') else 'застарілий/немає'} · "
                f"Funding: {'свіжий' if item.get('funding_fresh') else 'застарілий/немає'} · "
                f"активів: {item.get('market', {}).get('assets_count', 0)}"
            )
            funding = item.get("funding", {})
            if funding.get("oi_weighted_8h_pct") is not None:
                lines.append(
                    f"Funding OI-weighted 8h: {funding['oi_weighted_8h_pct']:+.4f}% · "
                    f"OI: {funding.get('oi_usd', 0):,.0f} USD"
                )
            liq = item.get("liquidations", {})
            if liq.get("long_usd") is not None and liq.get("short_usd") is not None:
                lines.append(
                    f"Ліквідації 24h: LONG {liq['long_usd']:,.0f} USD · "
                    f"SHORT {liq['short_usd']:,.0f} USD"
                )
            fear = item.get("fear_greed", {})
            if fear.get("value") is not None:
                lines.append(f"Fear & Greed: {fear['value']:.1f}/100 ({safe(fear.get('label', '—'))})")
            if item.get("errors"):
                lines.append("Marketlight: " + safe("; ".join(item["errors"][:2])))
        else:
            lines.append("Marketlight тимчасово недоступний.")

        cb = report.get("coinboss", {})
        lines.append("<b>CoinBoss · незалежний агрегатор</b>")
        lines.append(f"Статус: {safe(cb.get('status', 'даних немає'))}")
        if cb.get("status") in ("available", "cached", "partial"):
            oi = cb.get("oi", {})
            age = cb.get("server_time_ages_seconds", {}).get("oi")
            fresh = cb.get("fresh", {}).get("oi", False)
            lines.append(
                f"OI: {oi.get('coins_count', 0)} монет · "
                f"оновлення відповіді {age if age is not None else '—'} с · "
                f"{'свіжа відповідь' if fresh else 'перевірити свіжість'}"
            )
            leaders = oi.get("top", [])[:5]
            if leaders:
                lines.append("<b>Найбільший агрегований OI:</b>")
                lines.extend(
                    f"• {safe(x['coin'])}: {x['oi_usd']:,.0f} USD · {x.get('exchange_count', 0)} бірж"
                    for x in leaders
                )
            windows = cb.get("liquidations", {}).get("windows", {})
            for window in ("1h", "4h", "24h"):
                value = windows.get(window, {})
                if value.get("total_usd") is not None:
                    lines.append(
                        f"Ліквідації {window}: {value.get('total_usd', 0):,.0f} USD "
                        f"(LONG {value.get('long_usd', 0):,.0f} / SHORT {value.get('short_usd', 0):,.0f})"
                    )
            leaders = cb.get("liquidations", {}).get("coins_1h", [])[:3]
            if leaders:
                lines.append("Топ ліквідацій 1h: " + " · ".join(
                    f"{safe(x['coin'])} {x.get('total_usd', 0):,.0f} USD" for x in leaders
                ))
            funding = cb.get("funding", {})
            lines.append(
                f"Funding: {funding.get('coins_count', 0)} монет; сирі ставки не змішуємо "
                "через різну тривалість інтервалів."
            )
            if cb.get("errors"):
                lines.append("CoinBoss: " + safe("; ".join(cb["errors"][:3])))
        else:
            lines.append("CoinBoss тимчасово недоступний.")
        lines.append("Обидва джерела — контекст, не команди на вхід; не змінюють LONG/SHORT.")
        return "\n".join(lines)
    if command == "/status":
        generated = report.get("generated_at", "невідомо")
        lines = [f"🕒 Останній звіт: {safe(generated)}"]
        for m in (spot, futures):
            deep = m.get("deep_scan", {})
            lines.append(
                f"{safe(m.get('market'))}: {m.get('pairs_count', 0)} пар; "
                f"пакет {deep.get('batch_number', 0)}/{deep.get('batch_count', 0)}; "
                f"кеш індикаторів {deep.get('cached_fresh_pairs', 0)}"
            )
        lines.append(f"Ліквідації: {safe(futures.get('liquidations_status', 'немає даних'))}")
        return "\n".join(lines)
    return "Не знаю такої команди. Надішліть /help."


def main():
    Path("reports").mkdir(exist_ok=True)
    state = json.loads(STATE_PATH.read_text(encoding="utf-8")) if STATE_PATH.exists() else {"offset": 0}
    offset = int(state.get("offset", 0))
    report = json.loads(REPORT_PATH.read_text(encoding="utf-8")) if REPORT_PATH.exists() else {}
    journal = json.loads(JOURNAL_PATH.read_text(encoding="utf-8")) if JOURNAL_PATH.exists() else {}
    api("setMyCommands", {"commands": json.dumps([
        {"command": "market", "description": "Стан ринку Spot і Futures"},
        {"command": "top", "description": "TOP монет для спостереження"},
        {"command": "long", "description": "Підтверджені LONG-сценарії"},
        {"command": "short", "description": "Підтверджені SHORT-сценарії"},
        {"command": "watchlist", "description": "Ранні імпульси WATCH"},
        {"command": "best", "description": "Найкращі можливості ринку"},
        {"command": "early", "description": "Ранні імпульси WATCH"},
        {"command": "setups", "description": "Поточні сценарії входу"},
        {"command": "performance", "description": "Статистика результатів живих сигналів"},
        {"command": "backtest", "description": "Історичний тест правил входу"},
        {"command": "methods", "description": "Сигнали різних методик та індикаторів"},
        {"command": "macd", "description": "Експериментальні MACD + EMA сценарії"},
        {"command": "explain", "description": "Пояснення оцінки монети"},
        {"command": "risk", "description": "Розрахунок розміру позиції"},
        {"command": "stats", "description": "Статистика TP/SL"},
        {"command": "status", "description": "Стан сканування"},
        {"command": "onchain", "description": "Ethereum gas та великі перекази"},
        {"command": "derivatives", "description": "Агреговані OI, Funding і ліквідації"},
        {"command": "help", "description": "Список команд"},
    ])})
    updates = api("getUpdates", {"offset": offset, "timeout": 0, "allowed_updates": json.dumps(["message"])})
    processed = 0
    for update in updates:
        offset = max(offset, int(update["update_id"]) + 1)
        message = update.get("message", {})
        chat = message.get("chat", {})
        if str(chat.get("id", "")) != CHAT_ID:
            continue
        text = (message.get("text") or "").strip().split()
        if not text:
            continue
        command = text[0].split("@")[0].lower()
        args = text[1:]
        if command in {"/start", "/help", "/market", "/top", "/best", "/long", "/short",
                       "/watchlist", "/early", "/setups", "/stats", "/performance",
                       "/explain", "/risk", "/status", "/backtest", "/methods", "/macd", "/onchain", "/derivatives"}:
            send(chat["id"], build_reply(command, report, journal, args))
            processed += 1
    state["offset"] = offset
    state["updated_at"] = report.get("generated_at")
    STATE_PATH.write_text(json.dumps(state, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    print(f"Telegram commands polled; replies sent: {processed}; next offset: {offset}")


if __name__ == "__main__":
    main()
