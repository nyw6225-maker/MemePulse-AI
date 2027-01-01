"""Runs the original bot (pinned commit, kept in this public repo) with upgrades and the dashboard."""
import asyncio
import urllib.request

from strategy import commands, install
from ui import render

URL = ("https://raw.githubusercontent.com/nyw6225-maker/MemePulse-AI/"
       "44ed799841c11c3ed22bd21c312ec51fea65bd7c/main.py")

core = {"__name__": "core"}
with urllib.request.urlopen(URL, timeout=30) as response:
    exec(compile(response.read(), "core.py", "exec"), core)

install(core)


def page():
    state, margin = core["state"], core["MARGIN"]
    # ui counts every open trade at full margin; correct for half-closed ones
    cash = state["cash"] + sum(p.get("margin", margin) - margin for p in list(state["open"].values()))
    return render(dict(state, cash=cash), *(core[k] for k in (
        "START", "MARGIN", "LEVERAGE", "MAX_OPEN", "DAY_LOSS", "MIN_LIQUIDITY", "MIN_SAFETY")))


core["page"] = page


async def run():
    await asyncio.gather(core["main"](), commands(core))


asyncio.run(run())
