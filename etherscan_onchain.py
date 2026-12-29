#!/usr/bin/env python3
"""Read-only Ethereum on-chain context from Etherscan API V2.

Tracks only explicitly configured addresses. It does not claim to discover all
whales or identify exchange wallets automatically.
"""
import json
import os
import time
import urllib.parse
import urllib.request
from datetime import datetime, timezone
from pathlib import Path

API_URL = "https://api.etherscan.io/v2/api"
REPORT_PATH = Path("reports/latest.json")
STATE_PATH = Path("reports/etherscan_state.json")
CHAIN_ID = 1
TIMEOUT = 12
REFRESH_SECONDS = 900
MAX_ADDRESSES = 10


def _request(params, api_key, opener=None):
    query = dict(params)
    query.update({"chainid": CHAIN_ID, "apikey": api_key})
    url = API_URL + "?" + urllib.parse.urlencode(query)
    request = urllib.request.Request(url, headers={
        "User-Agent": "Binance-AI-Analyst/1.0",
        "Accept": "application/json",
    })
    with (opener or urllib.request.urlopen)(request, timeout=TIMEOUT) as response:
        payload = json.loads(response.read().decode("utf-8"))
    if not isinstance(payload, dict):
        raise RuntimeError("Etherscan returned a non-object response")
    status, message, result = str(payload.get("status", "")), str(payload.get("message", "")), payload.get("result")
    if status == "0":
        if isinstance(result, str) and "no transactions found" in result.lower():
            return []
        raise RuntimeError(f"Etherscan API {message}: {str(result)[:160]}")
    return result


def parse_watch_addresses(raw):
    """Parse semicolon-separated 'label=0xaddress' entries."""
    addresses, seen = [], set()
    for part in (raw or "").split(";"):
        part = part.strip()
        if not part:
            continue
        label, address = part.split("=", 1) if "=" in part else (part, part)
        label, address = label.strip()[:48], address.strip()
        if not (address.startswith("0x") and len(address) == 42):
            continue
        if any(ch not in "0123456789abcdefABCDEF" for ch in address[2:]):
            continue
        if address.lower() in seen:
            continue
        seen.add(address.lower())
        addresses.append({"label": label or address[:10], "address": address})
        if len(addresses) >= MAX_ADDRESSES:
            break
    return addresses


def _gas_context(api_key):
    result = _request({"module": "gastracker", "action": "gasoracle"}, api_key)
    if not isinstance(result, dict):
        raise RuntimeError("Unexpected gas oracle response")
    def number(key):
        try:
            return float(result[key])
        except (KeyError, TypeError, ValueError):
            return None
    return {
        "safe_gwei": number("SafeGasPrice"),
        "propose_gwei": number("ProposeGasPrice"),
        "fast_gwei": number("FastGasPrice"),
        "base_fee_gwei": number("suggestBaseFee"),
        "last_block": result.get("LastBlock"),
    }


def _address_transactions(api_key, address, label, now, min_transfer_eth=1000):
    rows = _request({
        "module": "account", "action": "txlist", "address": address,
        "startblock": 0, "endblock": 99999999, "page": 1,
        "offset": 30, "sort": "desc",
    }, api_key)
    if not isinstance(rows, list):
        raise RuntimeError(f"Unexpected txlist response for {label}")
    large = []
    for tx in rows:
        try:
            if str(tx.get("isError", "0")) != "0" or str(tx.get("txreceipt_status", "1")) == "0":
                continue
            value_eth = int(tx.get("value", "0")) / 1e18
            timestamp = int(tx.get("timeStamp", "0"))
            age_seconds = max(0, now - timestamp)
            if value_eth < min_transfer_eth or age_seconds > 86400:
                continue
            sender, recipient = str(tx.get("from", "")).lower(), str(tx.get("to", "")).lower()
            direction = "IN" if recipient == address.lower() else "OUT" if sender == address.lower() else "RELATED"
            large.append({
                "label": label, "address": address, "direction": direction,
                "value_eth": round(value_eth, 4), "timestamp": timestamp,
                "age_minutes": round(age_seconds / 60, 1),
                "hash": str(tx.get("hash", "")),
                "counterparty": tx.get("from") if direction == "IN" else tx.get("to"),
                "block_number": tx.get("blockNumber"),
            })
        except (TypeError, ValueError):
            continue
    return large


def run(api_key=None, watch_addresses=None, state_path=STATE_PATH, now=None, force=False):
    api_key = (api_key or os.getenv("ETHERSCAN_API_KEY", "")).strip()
    now = int(time.time() if now is None else now)
    raw_addresses = os.getenv("ETHERSCAN_WATCH_ADDRESSES", "") if watch_addresses is None else watch_addresses
    addresses = parse_watch_addresses(raw_addresses)
    try:
        min_transfer_eth = max(0.0, float(os.getenv("ETHERSCAN_MIN_TX_ETH", "1000")))
    except ValueError:
        min_transfer_eth = 1000.0
    if not api_key:
        return {
            "status": "needs_api_key", "provider": "Etherscan API V2 · Ethereum mainnet",
            "message": "Додайте ETHERSCAN_API_KEY у секрети GitHub Actions.",
            "watch_addresses_count": len(addresses), "large_transfers": [],
        }
    state_path = Path(state_path)
    previous = {}
    if state_path.exists():
        try:
            previous = json.loads(state_path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            pass
    last_run = int(previous.get("last_success_epoch", 0) or 0)
    if not force and now - last_run < REFRESH_SECONDS and previous.get("snapshot"):
        cached = dict(previous["snapshot"])
        cached["cache_age_seconds"] = max(0, now - last_run)
        cached["status"] = "cached"
        return cached
    try:
        gas = _gas_context(api_key)
        transfers, errors = [], []
        for item in addresses:
            try:
                transfers.extend(_address_transactions(api_key, item["address"], item["label"], now, min_transfer_eth))
            except Exception as exc:
                errors.append(f"{item['label']}: {type(exc).__name__}")
        transfers.sort(key=lambda x: x["value_eth"], reverse=True)
        snapshot = {
            "status": "available", "provider": "Etherscan API V2 · Ethereum mainnet",
            "checked_at": datetime.fromtimestamp(now, timezone.utc).isoformat(),
            "gas": gas, "watch_addresses_count": len(addresses),
            "large_transfers": transfers[:20], "minimum_transfer_eth": min_transfer_eth,
            "errors": errors[:5],
            "message": "Перекази лише для явно налаштованих адрес; IN/OUT не означає автоматично купівлю чи продаж.",
        }
        state_path.parent.mkdir(parents=True, exist_ok=True)
        state_path.write_text(json.dumps({
            "last_success_epoch": now, "snapshot": snapshot,
        }, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        return snapshot
    except Exception as exc:
        return {
            "status": "unavailable", "provider": "Etherscan API V2 · Ethereum mainnet",
            "message": f"{type(exc).__name__}: Etherscan request failed; check API key, endpoint access, or rate limit.",
            "watch_addresses_count": len(addresses), "large_transfers": [],
        }


def main():
    report = json.loads(REPORT_PATH.read_text(encoding="utf-8"))
    report["onchain_ethereum"] = run()
    REPORT_PATH.write_text(json.dumps(report, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    result = report["onchain_ethereum"]
    print(json.dumps({
        "status": result.get("status"),
        "watch_addresses_count": result.get("watch_addresses_count", 0),
        "large_transfers_count": len(result.get("large_transfers", [])),
        "errors": result.get("errors", []), "message": result.get("message"),
    }, ensure_ascii=False))


if __name__ == "__main__":
    main()
