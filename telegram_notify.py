#!/usr/bin/env python3
"""Send the freshly generated Binance market scan to the configured Telegram chat."""
import html
import json
import os
import ssl
import time
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path

token = os.environ["TELEGRAM_BOT_TOKEN"]
chat_id = os.environ["TELEGRAM_CHAT_ID"]
report = json.loads(Path("reports/latest.json").read_text(encoding="utf-8"))
journal_path = Path("reports/signal_journal.json")
journal = json.loads(journal_path.read_text(encoding="utf-8")) if journal_path.exists() else {}
markets = report.get("markets", [])
if len(markets) < 2:
    raise RuntimeError("Market report must contain Spot and USD-M Futures")

def safe(value):
    return html.escape(str(value))

def market_summary(market):
    lines = [
        f"<b>{safe(market.get('market', 'Market'))}</b>",
        f"Пари USDT у скануванні: {market.get('pairs_count', 0)} | 🟢 {market.get('advancers', 0)} / 🔴 {market.get('decliners', 0)}",
        f"Поглиблений аналіз: {market.get('deep_scan', {}).get('batch_size', len(market.get('technical_indicators', [])))} із {market.get('deep_scan', {}).get('total_pairs', market.get('pairs_count', 0))} пар; пакет {market.get('deep_scan', {}).get('batch_number', 0)}/{market.get('deep_scan', {}).get('batch_count', 0)}",
        f"Середня зміна: {market.get('average_change_pct', 0):+.2f}%"
    ]
    audit = market.get("universe_audit", {})
    universe_count = int(audit.get("universe_pairs", market.get("pairs_count", 0)) or 0)
    ticker_count = int(audit.get("ticker_pairs", market.get("ticker_pairs_count", 0)) or 0)
    price_count = int(audit.get("price_coverage_count", market.get("scannable_pairs_count", ticker_count)) or 0)
    coverage = audit.get("coverage_pct")
    if universe_count:
        coverage_text = f"{float(coverage):.1f}%" if coverage is not None else "не визначено"
        lines.append(f"Повні 24h котирування: {ticker_count}/{universe_count} ({coverage_text})")
        if price_count:
            lines.append(f"Ціна доступна для аналізу: {price_count}/{universe_count}")
        if ticker_count < universe_count:
            lines.append("⚠️ Для частини пар доступна лише ціна mark price; 24h зміна й обсяг можуть бути відсутні.")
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


def score_factors_text(item):
    labels = {
        "4h_confluence": "4h",
        "btc_regime": "BTC",
        "market_breadth": "ширина ринку",
        "open_interest": "OI",
        "funding_positioning": "Funding",
        "historical_edge": "історія",
        "learned_factor_feedback": "адаптація за статистикою",
    }
    factors = item.get("adaptive_score_adjustments", {})
    visible = [
        f"{labels.get(key, key)} {value:+d}"
        for key, value in factors.items() if value
    ]
    history = item.get("historical_performance", {})
    if history.get("sample", 0):
        visible.append(f"історія {history['sample']} угод")
    elif history.get("source") == "insufficient_history":
        visible.append("історичних даних поки мало")
    return " · ".join(visible) if visible else "без додаткових коригувань"

spot, futures = markets[0], markets[1]
setups = futures.get("entry_setups", [])
setup_lines = []
for item in setups[:5]:
    setup_lines.extend([
        f"<b>{safe(item['symbol'])} — {safe(item['signal'])}</b>",
        f"Вхід: {fmt_price(item['entry_zone_low'])}–{fmt_price(item['entry_zone_high'])}",
        f"SL: {fmt_price(item['stop_loss'])} | TP1: {fmt_price(item['take_profit_1'])} | TP2: {fmt_price(item['take_profit_2'])}",
        f"Ризик: {item['risk_pct']}% | R:R {safe(item['risk_reward_tp1'])}/{safe(item['risk_reward_tp2'])}",
        f"Адаптивний рейтинг: {item.get('confidence_score', '—')}/100 — {safe(item.get('confidence_label', 'не оцінено'))}",
        f"Фактори: {safe(score_factors_text(item))}",
        safe(item.get("status", "")),
    ])


def build_forecast(futures_market):
    """Create a concise, rule-based 1-4h outlook from the current scan."""
    indicators = {x.get("symbol"): x for x in futures_market.get("technical_indicators", [])}
    btc = indicators.get("BTCUSDT")
    eth = indicators.get("ETHUSDT")
    sol = indicators.get("SOLUSDT")
    adv = int(futures_market.get("advancers", 0))
    dec = int(futures_market.get("decliners", 0))
    avg = float(futures_market.get("average_change_pct", 0))
    lines = ["🧭 <b>Мій сценарний прогноз на 1–4 години</b>"]

    if adv > dec * 1.5 and avg > 0:
        lines.append("Ринок: перевага покупців, короткостроковий фон позитивний.")
    elif dec > adv * 1.5 and avg < 0:
        lines.append("Ринок: перевага продавців, короткостроковий фон негативний.")
    else:
        lines.append("Ринок: змішаний стан; краще чекати підтвердження напрямку.")

    if btc:
        price, e20, e50, e200 = (float(btc.get(k, 0)) for k in ("close", "ema_20", "ema_50", "ema_200"))
        hist = float(btc.get("macd_histogram", 0))
        rsi = float(btc.get("rsi_14", 50))
        vol = float(btc.get("volume_vs_20h_avg", 0))
        if price > e20 > e50 > e200:
            if hist > 0:
                lines.append(f"BTC: бичача структура; MACD підтверджує рух. Поки вище EMA20 ({fmt_price(e20)}), перевага сценарію продовження зростання.")
            else:
                lines.append(f"BTC: структура ще бичача, але MACD послабився. Базовий сценарій — консолідація/відкат; EMA20 {fmt_price(e20)} та EMA50 {fmt_price(e50)} — контрольні рівні, не готові точки входу.")
        elif price < e20 < e50 < e200:
            lines.append(f"BTC: ведмежа структура; опір для відскоку — EMA20 {fmt_price(e20)}.")
        else:
            lines.append(f"BTC: змішаний сигнал; ціна {fmt_price(price)}, RSI {rsi:.1f}, обсяг {vol:.2f}x. Чекаємо чіткого закріплення над/під EMA20.")
        if rsi >= 75:
            lines.append("BTC RSI у зоні перегріву — не варто переслідувати різкий рух.")

        four_hour = btc.get("multi_timeframe", {}).get("4h", {})
        if four_hour.get("status") == "available":
            lines.append(
                f"BTC 4h: {four_hour.get('trend', 'mixed')}; "
                f"RSI {four_hour.get('rsi_14', '—')}; "
                f"EMA20 {fmt_price(four_hour.get('ema_20', 0))}."
            )
        structure = btc.get("market_structure", {})
        if structure.get("status") == "available":
            lines.append(
                f"BTC рівні 48h: підтримка {fmt_price(structure['support_48h'])}; "
                f"опір {fmt_price(structure['resistance_48h'])}."
            )


    for symbol, item in (("ETH", eth), ("SOL", sol)):
        if not item:
            continue
        price, e20, e50, e200 = (float(item.get(k, 0)) for k in ("close", "ema_20", "ema_50", "ema_200"))
        hist = float(item.get("macd_histogram", 0))
        rsi = float(item.get("rsi_14", 50))
        vol = float(item.get("volume_vs_20h_avg", 0))
        aligned_up = price > e20 > e50 > e200
        aligned_down = price < e20 < e50 < e200
        if aligned_up and hist > 0 and 45 <= rsi <= 68:
            view = "помірно бичачий; цікавий на відкаті до EMA20"
        elif aligned_up:
            view = "позитивна структура, але імпульс/обсяг ще потребує підтвердження"
        elif aligned_down:
            view = "ведмежий; не поспішати з LONG"
        else:
            view = "змішаний; чекати підтвердження"
        lines.append(f"{symbol}: {view} (EMA20 {fmt_price(e20)}, обсяг {vol:.2f}x).")

    setups = futures_market.get("entry_setups", [])
    confirmed = [x for x in setups if x.get("signal") in ("LONG", "SHORT")]
    if confirmed:
        lines.append("Підтверджені сценарії є нижче в блоці точок входу.")
    else:
        lines.append("Зараз немає підтвердженої точки входу за нашими правилами — прогноз не є сигналом відкривати угоду.")
    lines.append("Умови перегляду сценарію: закриття 15m у напрямку руху та зростання обсягу; при втраті ключових EMA бичачий сценарій слабшає.")
    return "\n".join(lines)


opportunities = futures.get("market_opportunities", [])
opportunity_lines = []
for item in opportunities[:5]:
    tags = []
    if item.get("breakout"):
        tags.append("пробій 24h")
    if item.get("breakdown"):
        tags.append("пробій вниз 24h")
    opportunity_lines.append(
        f"• <b>{safe(item['symbol'])}</b> — {safe(item['direction'])}, "
        f"{item['score']}/100 ({safe(item.get('score_label', 'адаптивний рейтинг'))}) | "
        f"1h: {safe(item.get('trend_1h'))}, 4h: {safe(item.get('trend_4h'))}, "
        f"RSI {item.get('rsi_1h', '—')} | {safe(score_factors_text(item))}"
        + (f" | {safe(', '.join(tags))}" if tags else "")
    )

proximity_lines = []
for item in futures.get("technical_indicators", []):
    watch = item.get("support_resistance_watch", {})
    for level in watch.get("levels", []):
        proximity_lines.append(
            f"• <b>{safe(item['symbol'])}</b> — "
            f"{'підтримка' if level.get('type') == 'support' else 'опір'} "
            f"{fmt_price(level.get('price', 0))}; ціна {fmt_price(item.get('last_price', item.get('close', 0)))}; "
            f"відстань {level.get('distance_pct', 0):.3f}% "
            f"(1D рівень / 4H підтвердження / 1H контроль)"
        )
structure_lines = []
for item in futures.get("technical_indicators", []):
    st = item.get("market_structure", {})
    if st.get("status") == "available":
        structure_lines.append(
            f"• {safe(item['symbol'])}: підтримка {fmt_price(st['support_48h'])}, "
            f"опір {fmt_price(st['resistance_48h'])}"
        )

performance_lines = ["📚 <b>Статистика підтверджених сигналів</b>"]
performance = journal.get("summary", {})
for horizon in ("1h", "4h", "12h", "24h"):
    item = performance.get(horizon, {})
    evaluated = int(item.get("evaluated", 0))
    rate = item.get("win_rate_pct")
    rate_text = f"{rate:.1f}%" if rate is not None else "ще немає вибірки"
    performance_lines.append(
        f"{horizon}: TP1/TP2 {item.get('wins', 0)} · SL {item.get('stops', 0)} "
        f"· відкриті {item.get('open', 0)} · результативність {rate_text} "
        f"(оцінено {evaluated})"
    )
performance_lines.append("Лише підтверджені сигнали; оцінка може затримуватися до публікації архівних свічок Binance.")

marketlight = report.get("marketlight", {})
marketlight_lines = ["🌐 <b>Marketlight · агрегований деривативний контекст</b>"]
if marketlight.get("status") in ("available", "cached", "partial"):
    marketlight_lines.append(
        f"Статус: {safe(marketlight.get('status'))} · активів: "
        f"{marketlight.get('market', {}).get('assets_count', 0)} · "
        f"heatmap: {'свіжий' if marketlight.get('heatmap_fresh') else 'застарілий/немає'} · "
        f"Funding: {'свіжий' if marketlight.get('funding_fresh') else 'застарілий/немає'}"
    )
    funding = marketlight.get("funding", {})
    if funding.get("oi_weighted_8h_pct") is not None:
        marketlight_lines.append(
            f"Funding ринку, OI-weighted 8h: {funding['oi_weighted_8h_pct']:+.4f}% · "
            f"OI сукупно: {funding.get('oi_usd', 0):,.0f} USD · "
            f"позитивний/негативний: {funding.get('positive_coins', '—')}/"
            f"{funding.get('negative_coins', '—')} монет"
        )
    liq = marketlight.get("liquidations", {})
    if liq.get("long_usd") is not None and liq.get("short_usd") is not None:
        marketlight_lines.append(
            f"Ліквідації 24h (усі агреговані біржі): LONG {liq['long_usd']:,.0f} USD · "
            f"SHORT {liq['short_usd']:,.0f} USD"
        )
    fg = marketlight.get("fear_greed", {})
    if fg.get("value") is not None:
        marketlight_lines.append(
            f"Fear & Greed: {fg['value']:.1f}/100 ({safe(fg.get('label', '—'))})"
        )
    leaders = liq.get("by_symbol", [])[:3]
    if leaders:
        marketlight_lines.append("Найбільші ліквідації: " + " · ".join(
            f"{safe(x['symbol'])} {x.get('total_usd', 0):,.0f} USD" for x in leaders
        ))
    if marketlight.get("errors"):
        marketlight_lines.append("Частина джерел недоступна: " + safe("; ".join(marketlight["errors"][:2])))
else:
    marketlight_lines.append("Джерело тимчасово недоступне; основні сигнали не змінюються.")
marketlight_lines.append("Джерело: Marketlight, агреговані дані CC BY 4.0; цей блок не впливає на LONG/SHORT.")

coinboss = report.get("coinboss", {})
coinboss_lines = ["📊 <b>CoinBoss · незалежний деривативний зріз</b>"]
if coinboss.get("status") in ("available", "cached", "partial"):
    oi = coinboss.get("oi", {})
    ages = coinboss.get("server_time_ages_seconds", {})
    fresh = coinboss.get("fresh", {})
    coinboss_lines.append(
        f"Статус: {safe(coinboss.get('status'))} · OI-монет: {oi.get('coins_count', 0)} · "
        f"оновлення OI: {ages.get('oi') if ages.get('oi') is not None else '—'} с "
        f"({'свіже' if fresh.get('oi') else 'перевірити вік'})"
    )
    top_oi = oi.get("top", [])[:4]
    if top_oi:
        coinboss_lines.append("Найбільший агрегований OI: " + " · ".join(
            f"{safe(x['coin'])} {x['oi_usd']:,.0f}$ ({x.get('exchange_count', 0)} бірж)"
            for x in top_oi
        ))
    funding = coinboss.get("funding", {})
    coinboss_lines.append(
        f"Funding: отримано {funding.get('coins_count', 0)} монет; "
        "сирі ставки не порівнюються напряму через різні інтервали фінансування."
    )
    windows = coinboss.get("liquidations", {}).get("windows", {})
    for window in ("1h", "4h", "24h"):
        item = windows.get(window, {})
        if item.get("total_usd") is not None:
            coinboss_lines.append(
                f"Ліквідації {window}: LONG {item.get('long_usd', 0):,.0f}$ · "
                f"SHORT {item.get('short_usd', 0):,.0f}$ · всього {item['total_usd']:,.0f}$"
            )
    leaders = coinboss.get("liquidations", {}).get("coins_1h", [])[:3]
    if leaders:
        coinboss_lines.append("Лідери ліквідацій 1h: " + " · ".join(
            f"{safe(x['coin'])} {x.get('total_usd', 0):,.0f}$" for x in leaders
        ))
    if coinboss.get("errors"):
        coinboss_lines.append("Немає частини показників: " + safe("; ".join(coinboss["errors"][:3])))
else:
    coinboss_lines.append("Джерело тимчасово недоступне; основні сигнали не змінюються.")
coinboss_lines.append("CoinBoss — агреговані дані кількох бірж; лише контекст, не впливає на LONG/SHORT.")

onchain = report.get("onchain_ethereum", {})
onchain_lines = ["⛓ <b>Ethereum On-chain Radar · Etherscan</b>"]
onchain_status = onchain.get("status", "not_run")
onchain_lines.append(f"Статус: {safe(onchain_status)} · адреси під наглядом: {onchain.get('watch_addresses_count', 0)}")
gas = onchain.get("gas", {})
if gas:
    onchain_lines.append(
        f"Gas Gwei — safe {gas.get('safe_gwei', '—')} · "
        f"standard {gas.get('propose_gwei', '—')} · fast {gas.get('fast_gwei', '—')} · "
        f"base fee {gas.get('base_fee_gwei', '—')}"
    )
transfers = onchain.get("large_transfers", [])
if transfers:
    onchain_lines.extend(
        f"• {safe(x.get('label'))}: {safe(x.get('direction'))} "
        f"{x.get('value_eth', 0):,.1f} ETH · {x.get('age_minutes', '—')} хв тому"
        for x in transfers[:4]
    )
elif onchain_status == "needs_api_key":
    onchain_lines.append("Потрібен безкоштовний Etherscan API key; основні сигнали не залежать від цього модуля.")
else:
    onchain_lines.append(safe(onchain.get("message", "Великих переказів у налаштованих адресах немає.")))
if onchain.get("errors"):
    onchain_lines.append("Примітка: " + safe("; ".join(onchain["errors"][:2])))

message = (
    f"{build_forecast(futures)}\n\n" +
    "🤖 <b>Binance AI Analyst — новий звіт</b>\n"
    + f"🕒 {safe(report.get('generated_at', 'час невідомий'))}\n\n"
    f"{market_summary(futures)}\n\n"
    "ℹ️ Spot не входить до основного аналізу та формування сигналів; дані Spot збережені окремо для додаткового контексту.\n\n"
    + "🛰 <b>Доступність свіжих 1m-даних радара</b>\n"
    + "\n".join(
        f"• <b>{safe(name)}</b>: {safe(item.get('status', 'невідомо'))}; джерело: {safe(item.get('data_source', 'не визначено'))}; "
        f"перевірено {item.get('universe_candidates', 0)}/"
        f"{item.get('universe_total', item.get('universe_candidates', 0))}; "
        f"свіжі {item.get('fresh_symbols', 0)}/{item.get('universe_candidates', 0)}"
        + (
            f"; OKX {item.get('source_coverage', {}).get('OKX', 0)} / "
            f"Bitget {item.get('source_coverage', {}).get('Bitget', 0)} / "
            f"Gate {item.get('source_coverage', {}).get('Gate', 0)}"
            if name == "USD-M Futures" else ""
        )
        + (f"; причина: {safe('; '.join(item.get('errors', [])[:2]))}" if item.get("status") != "available" and item.get("errors") else "")
        for name, item in report.get("early_impulse_radar", {}).get("markets", {}).items()
    )
    + "\n\n"
    "🏆 <b>TOP монет для спостереження (не сигнали)</b>\n"
    + ("\n".join(opportunity_lines) if opportunity_lines else "Поки немає монет із достатньою технічною узгодженістю.")
    + "\n\n⚡ <b>Радар ранніх імпульсів — WATCH (оцінка від 85/100)</b>\n"
    + ("\n".join(
        f"• <b>{safe(x['symbol'])}</b> — {safe(x['direction'])}, {x['score']}/100; "
        f"ціна {fmt_price(x.get('price', 0))}; "
        + (f"SL {x['forecast_levels']['stop_loss']:g} / TP1 {x['forecast_levels']['take_profit_1']:g} / "
           f"TP2 {x['forecast_levels']['take_profit_2']:g}"
           if x.get("forecast_levels") else "рівні не розраховані") + "; "
        f"{safe(', '.join(x.get('tags', [])))}"
        for x in sorted(
            [
                candidate
                for radar_market in report.get("early_impulse_radar", {}).get("markets", {}).values()
                for candidate in radar_market.get("candidates", [])
                if candidate.get("score", 0) >= 85
            ],
            key=lambda x: (-x.get("score", 0), -x.get("volume_ratio_1m", 0), x.get("symbol", "")),
        )[:5]
    ) if any(
        candidate.get("score", 0) >= 85
        for radar_market in report.get("early_impulse_radar", {}).get("markets", {}).values()
        for candidate in radar_market.get("candidates", [])
    ) else "Немає ранніх імпульсів з оцінкою 85/100 або вище.")
    + "\n\n🚩 <b>Аномалії Futures — перевірка, не доказ маніпуляції</b>\n"
    + ("\n".join(
        f"• <b>{safe(x['symbol'])}</b> — {safe(x['severity'])}; обсяг {x['volume_ratio']:.2f}x; "
        f"{safe(', '.join(x.get('tags', [])))}"
        for x in futures.get("market_anomalies", [])[:3]
    ) if futures.get("market_anomalies") else "Немає комбінацій ознак вище порогів.")
    + "\n\n🐋 <b>Великі ліквідації Futures (коротка вибірка)</b>\n"
    + ("\n".join(
        f"• {safe(x['symbol'])}: {'ліквідація LONG' if x['type'] == 'LONG_LIQUIDATION' else 'ліквідація SHORT'} "
        f"≈ {x['notional_usdt']:,.0f} USDT ({x['orders']} орд.)"
        for x in futures.get("large_liquidations", [])[:5]
    ) if futures.get("large_liquidations") else "Великі ліквідації не зафіксовані у вікні спостереження.")
    + "\n\n🎯 <b>Наближення до ключових рівнів (WATCH, ≤0,5%)</b>\n"
    + ("\n".join(proximity_lines[:10]) if proximity_lines else "Немає Futures-монет у межах 0,5% від підтверджених 1D рівнів підтримки/опору.")
    + "\n\n" + "\n".join(performance_lines)
    + "\n\n🧭 <b>Мультистратегічні сигнали — WATCH</b>\n"
    + ("\n".join(
        f"• <b>{safe(x['symbol'])}</b> — {safe(x['direction'])}; "
        f"{x['independent_votes']} незалежних методик; рейтинг {x['score']}/100; "
        f"LONG {x['long_votes']} / SHORT {x['short_votes']}"
        + (f"; конфлікти: {safe(', '.join(x.get('conflicts', [])))}" if x.get("conflicts") else "")
        for x in futures.get("strategy_opportunities", [])[:5]
    ) if futures.get("strategy_opportunities") else "Немає узгоджених сигналів від незалежних методик.")
    + "\nWATCH — окремий аналіз, не команда відкривати угоду. Деталі: /methods"
    + "\n\n🧬 <b>Суперексперимент LSVE — Liquidity Sweep + Volatility Expansion (WATCH)</b>\n"
    + (
        "\n".join(
            f"• <b>{safe(x['symbol'])} — {safe(x['direction'])}</b> | score {x.get('score', 0)}/100 | "
            f"вхід {fmt_price(x['entry'])} | SL {fmt_price(x['stop_loss'])} | "
            f"TP1 {fmt_price(x['take_profit_1'])} | TP2 {fmt_price(x['take_profit_2'])} | "
            f"обсяг {x.get('volume_ratio', 0):.2f}x | підтвердження {x.get('confirmation_count', 0)}/8"
            for x in futures.get("lsve_setups", [])[:5]
        )
        if futures.get("lsve_setups")
        else "Немає свіжого sweep/reclaim із потрібним обсягом та підтвердженнями."
    )
    + (
        "\nСтатистика LSVE (same-venue): "
        f"{futures.get('lsve_performance', {}).get('resolved', 0)} завершено / "
        f"{futures.get('lsve_performance', {}).get('open', 0)} відкрито; "
        f"win rate {futures.get('lsve_performance', {}).get('win_rate_pct') if futures.get('lsve_performance', {}).get('win_rate_pct') is not None else '—'}%; "
        f"середній результат {futures.get('lsve_performance', {}).get('average_r') if futures.get('lsve_performance', {}).get('average_r') is not None else '—'}R; "
        f"сукупно {futures.get('lsve_performance', {}).get('total_r', 0)}R. "
        f"Proxy окремо: {futures.get('lsve_proxy_performance', {}).get('resolved', 0)} завершено / "
        f"{futures.get('lsve_proxy_performance', {}).get('open', 0)} відкрито; "
        f"результат {futures.get('lsve_proxy_performance', {}).get('total_r', 0)}R."
    )
    + "\nМетодика: sweep/reclaim 20h, обсяг ≥1.15x, мінімум 2 незалежні підтвердження; OI/Funding/дельта враховуються лише за наявності. "
    + "\nЛише WATCH — не впливає на основні сигнали. "
    + "\n\n🧪 <b>EMA ALIGNMENT + RSI RISING — окремий експеримент (WATCH)</b>\n"
    + (
        "\n".join(
            f"• <b>{safe(x['symbol'])} — {safe(x['direction'])}</b> | вхід {fmt_price(x['entry'])} | "
            f"SL {fmt_price(x['stop_loss'])} | TP1 {fmt_price(x['take_profit_1'])} | "
            f"TP2 {fmt_price(x['take_profit_2'])} | RSI {x.get('rsi14', '—')} "
            f"| EMA stack {safe(x.get('diagnostics', {}).get('ema_stack_aligned', False))}"
            for x in futures.get("ema_rsi_setups", [])[:5]
        )
        if futures.get("ema_rsi_setups")
        else "Немає свіжих кандидатів за умовою EMA20/50/200 + RSI(14)."
    )
    + "\nLONG: ціна вище всіх EMA, RSI зростає; SHORT: ціна нижче всіх EMA, RSI падає."
    + "\nEMA-порядок та 2/3-свічкове підтвердження RSI поки лише діагностика, не фільтри."
    + (
        "\nСтатистика LONG: "
        f"{futures.get('ema_rsi_performance', {}).get('by_direction', {}).get('LONG', {}).get('resolved', 0)} завершено / "
        f"{futures.get('ema_rsi_performance', {}).get('by_direction', {}).get('LONG', {}).get('open', 0)} відкрито; "
        f"Win Rate {futures.get('ema_rsi_performance', {}).get('by_direction', {}).get('LONG', {}).get('win_rate_pct') if futures.get('ema_rsi_performance', {}).get('by_direction', {}).get('LONG', {}).get('win_rate_pct') is not None else '—'}%; "
        f"{futures.get('ema_rsi_performance', {}).get('by_direction', {}).get('LONG', {}).get('total_r', 0)}R."
        "\nСтатистика SHORT: "
        f"{futures.get('ema_rsi_performance', {}).get('by_direction', {}).get('SHORT', {}).get('resolved', 0)} завершено / "
        f"{futures.get('ema_rsi_performance', {}).get('by_direction', {}).get('SHORT', {}).get('open', 0)} відкрито; "
        f"Win Rate {futures.get('ema_rsi_performance', {}).get('by_direction', {}).get('SHORT', {}).get('win_rate_pct') if futures.get('ema_rsi_performance', {}).get('by_direction', {}).get('SHORT', {}).get('win_rate_pct') is not None else '—'}%; "
        f"{futures.get('ema_rsi_performance', {}).get('by_direction', {}).get('SHORT', {}).get('total_r', 0)}R."
        "\nProxy окремо: "
        f"{futures.get('ema_rsi_performance', {}).get('proxy', {}).get('resolved', 0)} завершено / "
        f"{futures.get('ema_rsi_performance', {}).get('proxy', {}).get('open', 0)} відкрито; "
        f"{futures.get('ema_rsi_performance', {}).get('proxy', {}).get('total_r', 0)}R."
    )
    + "\nWATCH only — не впливає на основні сигнали й не є командою відкривати угоду."
    + "\n\n🧪 <b>Експериментальна стратегія MACD + EMA (окремо, WATCH)</b>\n"
    + (
        "\n".join(
            f"• <b>{safe(x['symbol'])} — {safe(x['direction'])}</b> | TF {safe(x.get('timeframe', '1h'))} | "
            f"вхід {fmt_price(x['entry'])} | SL {fmt_price(x['stop_loss'])} | "
            f"TP1 {fmt_price(x['take_profit_1'])} | TP2 {fmt_price(x['take_profit_2'])} | "
            f"R:R {safe(x.get('risk_reward_tp1', '1:1.5'))}/{safe(x.get('risk_reward_tp2', '1:2.5'))} | "
            f"обсяг {x.get('volume_ratio', 0):.2f}x | "
            f"свічки: {safe(x.get('data_source', 'джерело не вказано'))}"
            for x in futures.get("macd_ema_setups", [])[:5]
        )
        if futures.get("macd_ema_setups")
        else "Немає свіжого підтвердженого перетину EMA 9/21 з підтвердженням MACD та обсягу."
    )
    + "\n\n🧪 <b>MACD + EMA v2 — окремий експеримент (WATCH)</b>\n"
    + (
        "\n".join(
            f"• <b>{safe(x['symbol'])} — {safe(x['direction'])}</b> | "
            f"вхід {fmt_price(x['entry'])} | SL {fmt_price(x['stop_loss'])} | "
            f"TP1 {fmt_price(x['take_profit_1'])} (2R) | TP2 {fmt_price(x['take_profit_2'])} (2.5R) | "
            f"обсяг {x.get('volume_ratio', 0):.2f}x"
            for x in futures.get("macd_ema_v2_setups", [])[:5]
        )
        if futures.get("macd_ema_v2_setups")
        else (
            "Немає підтверджених v2-кандидатів. Статуси фільтрів: "
            + safe(str(futures.get("macd_ema_v2_audit", {}).get("status_counts", {})))
        )
    )
    + "\nV2 використовує 4H/1D, фільтр боковика та відкат EMA21; статистика V1 до V2 не переноситься."
    + (
        "\nСтатистика V2 (окремий журнал): "
        f"{futures.get('macd_ema_v2_performance', {}).get('resolved', 0)} завершено / "
        f"{futures.get('macd_ema_v2_performance', {}).get('open', 0)} відкрито; "
        f"win rate {futures.get('macd_ema_v2_performance', {}).get('win_rate_pct') if futures.get('macd_ema_v2_performance', {}).get('win_rate_pct') is not None else '—'}%; "
        f"результат {futures.get('macd_ema_v2_performance', {}).get('total_r', 0)}R. "
        f"Proxy окремо: {futures.get('macd_ema_v2_performance', {}).get('proxy_resolved', 0)} завершено / "
        f"{futures.get('macd_ema_v2_performance', {}).get('proxy_open', 0)} відкрито; "
        f"{futures.get('macd_ema_v2_performance', {}).get('proxy_total_r', 0)}R."
    )
    + (
        "\nСтатистика експерименту: "
        f"{futures.get('macd_ema_performance', {}).get('resolved', 0)} завершено / "
        f"{futures.get('macd_ema_performance', {}).get('open', 0)} відкрито; "
        f"win rate {futures.get('macd_ema_performance', {}).get('win_rate_pct') if futures.get('macd_ema_performance', {}).get('win_rate_pct') is not None else '—'}%; "
        f"середній результат {futures.get('macd_ema_performance', {}).get('average_r') if futures.get('macd_ema_performance', {}).get('average_r') is not None else '—'}R; "
        f"сукупно {futures.get('macd_ema_performance', {}).get('total_r', 0)}R. "
        f"Зовнішні proxy окремо: {futures.get('macd_ema_performance', {}).get('proxy_resolved', 0)} завершено / "
        f"{futures.get('macd_ema_performance', {}).get('proxy_open', 0)} відкрито; "
        f"win rate {futures.get('macd_ema_performance', {}).get('proxy_win_rate_pct') if futures.get('macd_ema_performance', {}).get('proxy_win_rate_pct') is not None else '—'}%; "
        f"результат {futures.get('macd_ema_performance', {}).get('proxy_total_r', 0)}R."
    )
    + "\nЦе експериментальні WATCH-сценарії, не основні сигнали й не команда відкривати угоду."
    + "\n\n🎯 <b>Сценарії Futures</b>\n"
    + ("\n".join(setup_lines) if setup_lines else
       "Немає підтвердженого якісного сценарію. Зараз — без входу.")
    + "\n\nℹ️ Це автоматичний технічний огляд, не гарантія результату. "
      "OI у звіті може бути із затримкою; незакрита 15m-свічка позначається WATCH."
)
def split_telegram_message(text, limit=3500):
    """Split only between complete lines so HTML tags are never cut in half."""
    chunks = []
    current = []
    current_len = 0
    for line in text.splitlines():
        if len(line) > limit:
            raise ValueError("A single Telegram report line exceeds the safe message limit")
        extra = len(line) + (1 if current else 0)
        if current and current_len + extra > limit:
            chunks.append("\n".join(current))
            current = [line]
            current_len = len(line)
        else:
            current.append(line)
            current_len += extra
    if current:
        chunks.append("\n".join(current))
    return chunks or [text]


# Telegram limits text messages to 4096 characters. Send the complete report
# as consecutive parts instead of silently truncating the final sections.
message_parts = split_telegram_message(message, limit=3500)
total_parts = len(message_parts)
url = f"https://api.telegram.org/bot{token}/sendMessage"
for index, part in enumerate(message_parts, start=1):
    part_text = f"📄 Звіт · частина {index}/{total_parts}\n\n{part}" if total_parts > 1 else part
    data = urllib.parse.urlencode({
        "chat_id": chat_id,
        "text": part_text,
        "parse_mode": "HTML",
        "disable_web_page_preview": "true",
    }).encode()
    request = urllib.request.Request(url, data=data, method="POST")
    # Telegram/network TLS connections can be reset transiently by the runner.
    # Retry only connection-establishment failures; do not blindly resend a
    # request after an HTTP response or an ambiguous post-send failure.
    retryable = (ConnectionResetError, ConnectionAbortedError,
                 ConnectionRefusedError, TimeoutError, ssl.SSLError)
    for attempt in range(1, 4):
        try:
            with urllib.request.urlopen(request, timeout=30) as response:
                result = json.loads(response.read().decode("utf-8"))
            break
        except urllib.error.URLError as exc:
            reason = exc.reason
            if not isinstance(reason, retryable) or attempt == 3:
                raise
            delay = 2 ** attempt
            print(
                f"Telegram connection failed before HTTP response "
                f"(part {index}/{total_parts}, attempt {attempt}/3); "
                f"retrying in {delay}s."
            )
            time.sleep(delay)
    if not result.get("ok"):
        raise RuntimeError(f"Telegram API rejected market report part {index}/{total_parts}")
    if index < total_parts:
        time.sleep(0.4)

print(f"Telegram market report sent successfully in {total_parts} part(s), without truncation.")
