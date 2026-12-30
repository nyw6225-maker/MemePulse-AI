"""MemePulse AI: PAPER trading only. No wallet, no private keys, no real orders."""
import asyncio
import html
import logging
import os
import threading
import time
import xml.etree.ElementTree as ET
from datetime import datetime, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import httpx

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
logging.getLogger("httpx").setLevel(logging.WARNING)  # URLs contain the bot token
log = logging.getLogger("memepulse")

START, MARGIN, LEVERAGE, MAX_OPEN, DAY_LOSS = 30.0, 3.0, 10, 3, 9.0
STOP, TAKE, TRAIL_AFTER, TRAIL, MAX_HOLD = -0.05, 0.15, 0.08, 0.04, 2 * 3600
LIQUIDATION = -0.095
COST = 0.005  # extra fee buffer per side
MIN_LIQUIDITY = float(os.getenv("MIN_LIQUIDITY", "100000"))
MIN_SAFETY = 65
CONFIRM, PENDING_TTL = 300, 900
PROBE = 200_000_000  # 0.2 SOL, roughly the size of a leveraged position
SOL = "So11111111111111111111111111111111111111112"
RPC = os.getenv("SOLANA_RPC_URL", "https://api.mainnet-beta.solana.com")
DEX = "https://api.dexscreener.com"
GECKO = "https://api.geckoterminal.com/api/v2/networks/solana/"
JUP = "https://api.jup.ag/swap/v1/quote"
RUG = "https://api.rugcheck.xyz/v1/tokens/{}/report"
FEEDS = ("https://www.coindesk.com/arc/outboundfeeds/rss/",
         "https://cointelegraph.com/rss", "https://decrypt.co/feed")
BAD_EXTENSIONS = {"transferHook", "permanentDelegate", "transferFeeConfig",
                  "defaultAccountState", "nonTransferable", "pausableConfig"}
BAD_WORDS = ("scam", "rug pull", "rugpull", "exploit", "hack", "fraud", "honeypot")

state = {"cash": START, "open": {}, "closed": [], "seen": set(), "pending": {},
         "universe": {}, "page": 0, "cursor": 0, "last": 0.0}
quote_lock = asyncio.Lock()


def num(value):
    try:
        return float(value)
    except (TypeError, ValueError):
        return 0.0


def liquidity_of(pair):
    return num((pair.get("liquidity") or {}).get("usd"))


def today_pnl():
    today = datetime.now(timezone.utc).date()
    return sum(t["pnl"] for t in state["closed"]
               if datetime.fromtimestamp(t["time"], timezone.utc).date() == today)


async def get_json(client, url, **kwargs):
    try:
        r = await client.get(url, **kwargs)
        return r.json() if r.status_code == 200 else None
    except Exception:
        return None


async def notify(client, text):
    token, chat = os.getenv("TELEGRAM_BOT_TOKEN", "").strip(), os.getenv("TELEGRAM_CHAT_ID", "").strip()
    if not token or not chat:
        return
    try:
        await client.post(f"https://api.telegram.org/bot{token}/sendMessage",
                          json={"chat_id": chat, "text": text})
    except Exception as exc:  # never log the URL
        log.warning("notify failed: %s", type(exc).__name__)


# ---------- market data ----------
async def discover(client):
    found = []
    for path in ("/token-profiles/latest/v1", "/token-boosts/latest/v1", "/token-boosts/top/v1"):
        items = await get_json(client, DEX + path) or []
        found += [i.get("tokenAddress") for i in items if i.get("chainId") == "solana"]
    state["page"] = state["page"] % 10 + 1
    for path in ("dexes/pumpswap/pools", "trending_pools"):
        data = await get_json(client, GECKO + path, params={"page": state["page"]}) or {}
        for pool in data.get("data", []):
            token = pool["relationships"]["base_token"]["data"]["id"]
            found.append(token.removeprefix("solana_"))
    for mint in found:
        if mint and mint.endswith("pump"):  # pump.fun launches
            state["universe"].setdefault(mint, time.time())
    for mint in list(state["universe"])[:-3000]:
        del state["universe"][mint]


def qualifies(pair):
    change, txns = pair.get("priceChange") or {}, (pair.get("txns") or {}).get("h1") or {}
    buys, sells = num(txns.get("buys")), num(txns.get("sells"))
    created = num(pair.get("pairCreatedAt"))
    age = (time.time() - created / 1000) / 3600 if created else -1
    return (liquidity_of(pair) >= MIN_LIQUIDITY and 2 <= age <= 168
            and num((pair.get("volume") or {}).get("h1")) >= 20000
            and 3 <= num(change.get("h1")) <= 40 and 0 < num(change.get("m5")) <= 10
            and buys + sells >= 100 and buys > sells * 1.15)


async def best_pairs(client, mints):
    best = {}
    for i in range(0, len(mints), 30):
        pairs = await get_json(client, DEX + "/tokens/v1/solana/" + ",".join(mints[i:i + 30])) or []
        for pair in pairs:
            mint = (pair.get("baseToken") or {}).get("address")
            if mint and liquidity_of(pair) > liquidity_of(best.get(mint, {})):
                best[mint] = pair
    return best


# ---------- safety and project checks ----------
async def contract_ok(client, mint):
    try:
        r = await client.post(RPC, json={"jsonrpc": "2.0", "id": 1, "method": "getAccountInfo",
                                         "params": [mint, {"encoding": "jsonParsed"}]})
        info = r.json()["result"]["value"]["data"]["parsed"]["info"]
        names = {e.get("extension") for e in info.get("extensions", [])}
        return info["mintAuthority"] is None and info["freezeAuthority"] is None and not names & BAD_EXTENSIONS
    except Exception:
        return False


def holder_points(report):
    """0-35: top-10 concentration (pools excluded) and creator balance."""
    holders = report.get("topHolders") or []
    supply = num((report.get("token") or {}).get("supply"))
    if not holders or supply <= 0:
        return 0
    known = report.get("knownAccounts") or {}
    pools = {a for a, info in known.items() if (info or {}).get("type") == "AMM"}
    real = [h for h in holders if h.get("owner") not in pools and h.get("address") not in pools]
    top10 = sum(num(h.get("pct")) for h in real[:10])
    points = 25 if top10 <= 15 else 18 if top10 <= 25 else 8 if top10 <= 35 else 0
    if report.get("creatorBalance") is not None:
        creator = num(report["creatorBalance"]) / supply * 100
        points += 10 if creator <= 2 else 5 if creator <= 5 else 0
    return points


def project_points(pair):
    """0-25: website, social accounts, age. Presence only, not quality."""
    info = pair.get("info") or {}
    created = num(pair.get("pairCreatedAt"))
    old = created and time.time() - created / 1000 >= 86400
    return (10 if info.get("websites") else 0) + (8 if info.get("socials") else 0) + (7 if old else 0)


async def safety_score(client, mint, pair):
    """Returns 0-100. Any fatal problem or missing data returns 0."""
    if not await contract_ok(client, mint):
        return 0
    report = await get_json(client, RUG.format(mint))
    if not report or report.get("rugged"):
        return 0
    if any(r.get("level") == "danger" for r in report.get("risks") or []):
        return 0
    locked = max((num((m.get("lp") or {}).get("lpLockedPct")) for m in report.get("markets") or []), default=0)
    if locked < 80:
        return 0
    return 40 + holder_points(report) + project_points(pair)


async def news_check(client, name):
    """Free RSS only. Returns (bad_headline or None, mentions)."""
    name = name.strip().lower()
    if len(name) < 4:  # too generic to search
        return None, 0
    sources = [("https://news.google.com/rss/search", {"q": f'"{name}" solana when:7d'})]
    sources += [(url, None) for url in FEEDS]
    mentions = 0
    for url, params in sources:
        try:
            r = await client.get(url, params=params, follow_redirects=True)
            for item in ET.fromstring(r.content).iter("item"):
                title = item.findtext("title") or ""
                low = title.lower()
                if name not in low:
                    continue
                mentions += 1
                if any(word in low for word in BAD_WORDS):
                    return title, mentions
        except Exception:
            continue
    return None, mentions


# ---------- paper trading ----------
async def quote(client, source, target, amount):
    """Returns (out_amount, no_route)."""
    async with quote_lock:
        await asyncio.sleep(2.5)
        try:
            r = await client.get(JUP, params={"inputMint": source, "outputMint": target,
                                              "amount": str(amount), "slippageBps": "300"})
            if r.status_code == 200:
                return int(r.json()["outAmount"]), False
            return 0, r.status_code == 400
        except Exception:
            return 0, False


async def check_entries(client):
    now, pending = time.time(), state["pending"]
    mints = list(state["universe"])
    if not mints:
        return
    start = state["cursor"] % len(mints)
    window = (mints[start:] + mints[:start])[:600]
    state["cursor"] = start + len(window)
    found = 0
    for mint, pair in (await best_pairs(client, window)).items():
        if qualifies(pair):
            found += 1
            if mint not in state["seen"] and mint not in pending:
                pending[mint] = {"time": now, "liquidity": liquidity_of(pair)}
    log.info("scan universe=%d checked=%d candidates=%d pending=%d", len(mints), len(window), found, len(pending))
    for mint in [m for m, p in pending.items() if now - p["time"] > PENDING_TTL]:
        del pending[mint]
    ready = [m for m, p in pending.items() if now - p["time"] >= CONFIRM][:4]
    fresh = await best_pairs(client, ready) if ready else {}
    for mint in ready:
        if len(state["open"]) >= MAX_OPEN or state["cash"] < MARGIN or today_pnl() <= -DAY_LOSS:
            break
        first, pair = pending.pop(mint), fresh.get(mint)
        if not pair or not qualifies(pair) or liquidity_of(pair) < first["liquidity"] * 0.9:
            continue
        score = await safety_score(client, mint, pair)
        log.info("safety score=%d", score)
        if score < MIN_SAFETY:
            continue
        base = pair.get("baseToken") or {}
        bad, mentions = await news_check(client, str(base.get("name") or ""))
        if bad:
            state["seen"].add(mint)
            continue
        tokens, _ = await quote(client, SOL, mint, PROBE)
        if not tokens:
            continue
        back, _ = await quote(client, mint, SOL, tokens)
        price = num(pair.get("priceUsd"))
        if back < PROBE * 0.97 or price <= 0:
            continue
        symbol = str(base.get("symbol") or "?")[:12]
        state["seen"].add(mint)
        state["cash"] -= MARGIN
        state["open"][mint] = {"symbol": symbol, "entry": price, "price": price, "peak": price,
                               "tokens": tokens, "liquidity": liquidity_of(pair), "time": time.time()}
        await notify(client, f"🧪 دخول ورقي {symbol}\nالمبلغ {MARGIN:.0f}$ × {LEVERAGE}\n"
                             f"السلامة: {score}/100\nأخبار: {mentions}\n{pair.get('url', mint)}")


async def check_exits(client):
    for mint, pos in list(state["open"].items()):
        pair = (await best_pairs(client, [mint])).get(mint)
        price = num(pair.get("priceUsd")) if pair else 0.0
        age = time.time() - pos["time"]
        reason = "انتهاء الوقت" if age >= MAX_HOLD else None
        if price > 0:
            pos["price"], pos["peak"] = price, max(pos["peak"], price)
            change = price / pos["entry"] - 1
            if change <= LIQUIDATION:
                reason = "تصفية"
            elif change <= STOP:
                reason = "وقف الخسارة"
            elif change >= TAKE:
                reason = "الهدف"
            elif pos["peak"] / pos["entry"] - 1 >= TRAIL_AFTER and price <= pos["peak"] * (1 - TRAIL):
                reason = "حماية الربح"
        if pair and pair.get("liquidity") and liquidity_of(pair) <= pos["liquidity"] * 0.8:
            reason = "هبوط السيولة"
        reason = pos.get("exit") or reason  # a triggered exit stays triggered
        if not reason:
            continue
        out, no_route = await quote(client, mint, SOL, pos["tokens"])
        if not out and not (no_route and age >= MAX_HOLD):
            if not pos.get("exit"):
                await notify(client, f"⚠️ تعذر البيع الورقي {pos['symbol']} ({reason})، سأعيد المحاولة")
            pos["exit"] = reason
            continue
        move = out / PROBE - 1 - 2 * COST
        plain = max(-MARGIN, MARGIN * move)
        pnl = -MARGIN if reason == "تصفية" else max(-MARGIN, MARGIN * LEVERAGE * move)
        state["cash"] += MARGIN + pnl
        del state["open"][mint]
        state["closed"].append({"symbol": pos["symbol"], "pnl": pnl, "plain": plain, "time": time.time()})
        await notify(client, f"🧪 خروج ورقي {pos['symbol']} ({reason})\n"
                             f"مع ×{LEVERAGE}: {pnl:+.2f}$\nبدون رافعة: {plain:+.2f}$\nالنقد: {state['cash']:.2f}$")


# ---------- dashboard ----------
def page():
    closed = list(state["closed"])
    total = sum(t["pnl"] for t in closed)
    plain = sum(t["plain"] for t in closed)
    opened = "".join(f"<li>{html.escape(p['symbol'])}: <bdi>{(p['price'] / p['entry'] - 1) * 100:+.1f}%</bdi></li>"
                     for p in list(state["open"].values())) or "<li>لا توجد</li>"
    rows = "".join(f"<li>{html.escape(t['symbol'])}: <bdi>{t['pnl']:+.2f}$</bdi> (بدون رافعة <bdi>{t['plain']:+.2f}$</bdi>)</li>"
                   for t in reversed(closed[-30:])) or "<li>لا يوجد سجل</li>"
    alive = "يعمل" if time.time() - state["last"] < 300 else "بانتظار الفحص"
    return f"""<!doctype html><html lang="ar" dir="rtl"><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1"><meta http-equiv="refresh" content="60">
<title>MemePulse AI</title><body style="font-family:system-ui;max-width:480px;margin:auto;padding:12px">
<h2>MemePulse AI · {alive}</h2><p>محاكاة فقط. النقد الحر: <bdi>{state['cash']:.2f}$</bdi></p>
<p>صافي ×{LEVERAGE}: <bdi>{total:+.2f}$</bdi> · بدون رافعة: <bdi>{plain:+.2f}$</bdi></p>
<h3>المفتوحة</h3><ul>{opened}</ul><h3>السجل</h3><ul>{rows}</ul></body></html>"""


class Dashboard(BaseHTTPRequestHandler):
    def do_GET(self):
        body = page().encode()
        self.send_response(200)
        self.send_header("Content-Type", "text/html; charset=utf-8")
        self.end_headers()
        self.wfile.write(body)

    def do_HEAD(self):
        self.send_response(200)
        self.end_headers()

    def log_message(self, *args):
        pass


async def main():
    server = ThreadingHTTPServer(("0.0.0.0", int(os.getenv("PORT", "10000"))), Dashboard)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    async with httpx.AsyncClient(timeout=20, headers={"User-Agent": "MemePulse/1.0"}) as client:
        async def loop(step, pause):
            while True:
                try:
                    await step()
                except Exception as exc:
                    log.warning("cycle failed: %s", type(exc).__name__)
                await asyncio.sleep(pause)

        async def entries():
            await discover(client)
            await check_entries(client)
            state["last"] = time.time()

        async def keep_awake():
            url = os.getenv("RENDER_EXTERNAL_URL")
            if url:
                await client.get(url)

        await notify(client, "MemePulse AI بدأ (محاكاة فقط)")
        await asyncio.gather(loop(entries, 60), loop(lambda: check_exits(client), 15), loop(keep_awake, 600))


if __name__ == "__main__":
    asyncio.run(main())
