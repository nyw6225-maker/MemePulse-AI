"""Upgrades on top of the core bot: stricter entries, staged exits, loss cooldown, Telegram commands."""
import asyncio
import os
import time

import httpx

BREAKEVEN_AFTER, BREAKEVEN_AT = 0.04, 0.012
PARTIAL_AT = 0.06
FINAL_TAKE = 0.12
TRAIL_AFTER, TRAIL = 0.07, 0.03
STALE_AFTER, STALE_PEAK = 8 * 60, 0.02
# faster entries and shorter holds (override the core settings)
FAST = {"MIN_LIQUIDITY": 40000.0, "CONFIRM": 60, "MAX_HOLD": 20 * 60}
LOSS_STREAK, COOLDOWN = 3, 3600

control = {"paused": False, "until": 0.0, "counted": 0}
rejected = {}


def install(core):
    state, num, log = core["state"], core["num"], core["log"]
    base_entries = core["check_entries"]
    core.update(FAST)

    def qualifies(pair):
        change = pair.get("priceChange") or {}
        txns = pair.get("txns") or {}
        h1, m5 = txns.get("h1") or {}, txns.get("m5") or {}
        created = num(pair.get("pairCreatedAt"))
        age = (time.time() - created / 1000) / 3600 if created else -1
        checks = (
            ("liquidity", core["liquidity_of"](pair) >= core["MIN_LIQUIDITY"]),
            ("age", 0.5 <= age <= 168),
            ("volume", num((pair.get("volume") or {}).get("h1")) >= 10000),
            ("momentum", 1 <= num(change.get("h1")) <= 80 and 0 < num(change.get("m5")) <= 15),
            ("trades", num(h1.get("buys")) + num(h1.get("sells")) >= 60),
            ("buyers", num(m5.get("buys")) > num(m5.get("sells"))))
        failed = next((name for name, ok in checks if not ok), None)
        if failed:
            rejected[failed] = rejected.get(failed, 0) + 1
        return not failed

    async def check_entries(client):
        closed = state["closed"]
        recent = closed[control["counted"]:][-LOSS_STREAK:]
        if len(recent) == LOSS_STREAK and all(t["pnl"] < 0 for t in recent):
            control["until"], control["counted"] = time.time() + COOLDOWN, len(closed)
            await core["notify"](client, "⏸ ثلاث خسائر متتالية: إيقاف الدخول ساعة")
        if control["paused"] or time.time() < control["until"]:
            return
        rejected.clear()
        await base_entries(client)
        log.info("rejected by: %s", rejected)

    async def check_exits(client):
        margin0, probe, lev = core["MARGIN"], core["PROBE"], core["LEVERAGE"]
        for mint, pos in list(state["open"].items()):
            pos.setdefault("margin", margin0)
            pos.setdefault("cost", probe)
            pos.setdefault("realized", 0.0)
            pos.setdefault("plain", 0.0)
            pair = (await core["best_pairs"](client, [mint])).get(mint)
            price = num(pair.get("priceUsd")) if pair else 0.0
            age = time.time() - pos["time"]
            reason, partial = ("انتهاء الوقت" if age >= core["MAX_HOLD"] else None), False
            if price > 0:
                pos["price"], pos["peak"] = price, max(pos["peak"], price)
                change, peak = price / pos["entry"] - 1, pos["peak"] / pos["entry"] - 1
                if change <= core["LIQUIDATION"]:
                    reason = "تصفية"
                elif change <= core["STOP"]:
                    reason = "وقف الخسارة"
                elif change >= FINAL_TAKE:
                    reason = "الهدف النهائي"
                elif peak >= TRAIL_AFTER and price <= pos["peak"] * (1 - TRAIL):
                    reason = "حماية الربح"
                elif peak >= BREAKEVEN_AFTER and change <= BREAKEVEN_AT:
                    reason = "خروج على التعادل"
                elif age >= STALE_AFTER and peak < STALE_PEAK:
                    reason = "ركود"
                elif change >= PARTIAL_AT and not pos.get("halved") and not reason:
                    reason, partial = "جني نصف الربح", True
            if pair and pair.get("liquidity") and core["liquidity_of"](pair) <= pos["liquidity"] * 0.8:
                reason, partial = "هبوط السيولة", False
            if pos.get("exit"):
                reason, partial = pos["exit"], False
            if not reason:
                continue
            tokens = pos["tokens"] // 2 if partial else pos["tokens"]
            share = tokens / pos["tokens"]
            cost, margin = pos["cost"] * share, pos["margin"] * share
            out, no_route = await core["quote"](client, mint, core["SOL"], tokens)
            if not out and not (no_route and age >= core["MAX_HOLD"]):
                if not partial:
                    if not pos.get("exit"):
                        await core["notify"](client, f"⚠️ تعذر البيع الورقي {pos['symbol']} ({reason})")
                    pos["exit"] = reason
                continue
            move = out / cost - 1 - 2 * core["COST"]
            pnl = -margin if reason == "تصفية" else max(-margin, margin * lev * move)
            state["cash"] += margin + pnl
            pos["realized"] += pnl
            pos["plain"] += max(-margin, margin * move)
            if partial:
                pos["tokens"] -= tokens
                pos["cost"] -= cost
                pos["margin"] -= margin
                pos["halved"] = True
            else:
                del state["open"][mint]
                state["closed"].append({"symbol": pos["symbol"], "pnl": pos["realized"],
                                        "plain": pos["plain"], "time": time.time()})
            await core["notify"](client, f"🧪 {pos['symbol']} ({reason})\n"
                                         f"هذا البيع: {pnl:+.2f}$\nالنقد: {state['cash']:.2f}$")

    core.update(qualifies=qualifies, check_entries=check_entries, check_exits=check_exits)


def status_text(core):
    state = core["state"]
    closed, opened = state["closed"], state["open"].values()
    balance = state["cash"] + sum(p.get("margin", core["MARGIN"]) for p in opened)
    wins = sum(t["pnl"] > 0 for t in closed)
    mode = "متوقف مؤقتا" if control["paused"] or time.time() < control["until"] else "يعمل"
    return (f"الحالة: {mode}\nالرصيد الورقي: {balance:.2f}$\nمفتوحة: {len(opened)}\n"
            f"مغلقة: {len(closed)} (رابحة {wins})")


async def commands(core):
    token = os.getenv("TELEGRAM_BOT_TOKEN", "").strip()
    chat = os.getenv("TELEGRAM_CHAT_ID", "").strip()
    if not token or not chat:
        return
    url = f"https://api.telegram.org/bot{token}/getUpdates"
    offset = None
    async with httpx.AsyncClient(timeout=40) as client:
        while True:
            try:
                params = {"timeout": 30 if offset is not None else 0,
                          "offset": offset if offset is not None else -1}
                data = (await client.get(url, params=params)).json()
                if not data.get("ok"):
                    await asyncio.sleep(30)
                    continue
                first, offset = offset is None, offset or 0
                for update in data["result"]:
                    offset = update["update_id"] + 1
                    message = update.get("message") or {}
                    if first or str((message.get("chat") or {}).get("id")) != chat:
                        continue
                    text = (message.get("text") or "").strip().lower()
                    if text in ("/pause", "/resume"):
                        control["paused"] = text == "/pause"
                        if text == "/resume":
                            control["until"] = 0.0
                    if text in ("/start", "/status", "/pause", "/resume"):
                        await core["notify"](client, status_text(core))
            except Exception:  # never log the URL
                await asyncio.sleep(10)
