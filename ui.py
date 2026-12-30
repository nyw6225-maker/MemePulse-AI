"""Dashboard for MemePulse AI."""
import html
import time

CSS = """*{box-sizing:border-box;margin:0}
body{background:#0e1427;color:#1a2240;font:16px/1.7 system-ui,sans-serif;max-width:480px;margin:auto;padding:16px 12px 40px}
header{display:flex;justify-content:space-between;color:#fff;font-weight:700;margin-bottom:12px}
.card{background:#f3f4fa;border-radius:20px;padding:18px;margin-bottom:14px}
h2{font-size:18px;margin-bottom:6px}.big{font-size:52px;font-weight:800;line-height:1.3}
bdi{direction:ltr;unicode-bidi:isolate}.up{color:#2e8b57}.down{color:#c0392b}
svg{width:100%;height:80px;display:block;margin:6px 0 10px}
.stats{display:grid;grid-template-columns:repeat(3,1fr);gap:10px;text-align:center;font-size:13px}
.stats div{background:#fff;border-radius:14px;padding:8px}.stats b{display:block;font-size:20px}
.row{display:flex;justify-content:space-between;gap:8px;padding:10px 0;border-bottom:1px solid #dfe2ee}"""


def tone(x):
    return "up" if x > 0 else "down" if x < 0 else ""


def row(label, value, cls=""):
    return f'<div class="row"><b>{label}</b><span class="{cls}">{value}</span></div>'


def render(state, start, margin, leverage, max_open, day_loss, min_liquidity, min_safety):
    closed, opened = list(state["closed"]), list(state["open"].values())
    balance = state["cash"] + margin * len(opened)  # open trades counted at cost
    change = balance - start
    points = [start]
    for trade in closed:
        points.append(points[-1] + trade["pnl"])
    chart = ""
    if len(points) > 1:
        low, high = min(points), max(points)
        span = (high - low) or 1
        line = " ".join(f"{i * 300 / (len(points) - 1):.1f},{75 - (p - low) / span * 70:.1f}"
                        for i, p in enumerate(points))
        chart = (f'<svg viewBox="0 0 300 80" preserveAspectRatio="none"><polyline points="{line}" fill="none" '
                 'stroke="#3461e0" stroke-width="2.5" vector-effect="non-scaling-stroke"/></svg>')
    wins = f"{sum(t['pnl'] > 0 for t in closed) / len(closed):.0%}" if closed else "-"
    alive = "🟢 يعمل" if time.time() - state["last"] < 300 else "🟡 بانتظار الفحص"
    last = time.strftime("%H:%M UTC", time.gmtime(state["last"])) if state["last"] else "-"
    positions = "".join(
        row(html.escape(p["symbol"]), f"<bdi>{(p['price'] / p['entry'] - 1) * 100:+.1f}%</bdi>",
            tone(p["price"] - p["entry"])) for p in opened) or "يبحث عن فرصة تطابق الشروط..."
    log = "".join(row(html.escape(t["symbol"]), f"<bdi>{t['pnl']:+.2f}$</bdi>", tone(t["pnl"]))
                  for t in reversed(closed[-30:])) or "لا توجد صفقات بعد"
    body = f"""<header><span>MEMEPULSE AI</span><span>{alive}</span></header>
<div class="card">الرصيد الورقي (ليس مالاً حقيقياً)
<div class="big"><bdi>${balance:.2f}</bdi></div>
<b class="{tone(change)}"><bdi>{change:+.2f}$ ({change / start:+.1%})</bdi></b>{chart}
<div class="stats"><div>صفقات مغلقة<b>{len(closed)}</b></div><div>نسبة الربح<b>{wins}</b></div>
<div>مفتوحة<b><bdi>{len(opened)}/{max_open}</bdi></b></div></div></div>
<div class="card">{positions}</div>
<div class="card"><h2>مراحل العمل</h2>
{row("الفلترة", f"سيولة <bdi>{min_liquidity / 1000:.0f}K$</bdi> وحجم وزخم")}
{row("فحص العقد", f"درجة أمان {min_safety} على الأقل")}
{row("المخاطر", f"رافعة <bdi>x{leverage}</bdi> وحد يومي <bdi>{day_loss:.0f}$</bdi>")}
{row("آخر فحص", f"<bdi>{last}</bdi>")}</div>
<div class="card"><h2>سجل الصفقات</h2>{log}</div>"""
    return ('<!doctype html><html lang="ar" dir="rtl"><meta charset="utf-8">'
            '<meta name="viewport" content="width=device-width,initial-scale=1">'
            '<meta http-equiv="refresh" content="60"><title>MemePulse AI</title>'
            f'<style>{CSS}</style><body>{body}</body></html>')
