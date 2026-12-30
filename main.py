"""Runs the original bot (pinned commit, kept in this public repo) with the new dashboard."""
import asyncio
import urllib.request

from ui import render

URL = ("https://raw.githubusercontent.com/nyw6225-maker/MemePulse-AI/"
       "44ed799841c11c3ed22bd21c312ec51fea65bd7c/main.py")

core = {"__name__": "core"}
with urllib.request.urlopen(URL, timeout=30) as response:
    exec(compile(response.read(), "core.py", "exec"), core)

core["page"] = lambda: render(*(core[k] for k in (
    "state", "START", "MARGIN", "LEVERAGE", "MAX_OPEN", "DAY_LOSS", "MIN_LIQUIDITY", "MIN_SAFETY")))

asyncio.run(core["main"]())
