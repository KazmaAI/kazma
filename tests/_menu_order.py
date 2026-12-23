"""The side menu the owner asked for: what is in it, and in what order.

The one copy the tests hold. It is written by hand on purpose: the product
draws every page's menu from its own catalog (``kazma_ui/nav_menu.py``), so a
test that only read the catalog back would agree with a destination dropped or
moved by accident. ``tests/test_nav_menu.py`` compares the two, once; every
other test reads what the page draws and compares that with the catalog.

Change it only with a decision about the menu:

* 2026-11-19: the IDE stands with the agents and tools it works beside.
* Council is work a person does, beside Chat.
* Swarm, X Agent and Dashboard are places to look at what runs: Activity.
"""

from __future__ import annotations

#: Group id -> its items (id -> the page it opens), in the order they are drawn.
MENU: dict[str, dict[str, str]] = {
    "work": {"chat": "/chat", "workspace": "/workspace", "council": "/council"},
    "knowledge": {
        "memory": "/memory", "knowledge": "/knowledge", "documents": "/documents", "research": "/research",
    },
    "agents": {"agents": "/agents", "skills": "/skills", "mcp": "/mcp", "ide": "/ide"},
    "activity": {
        "dashboard": "/dashboard", "swarm": "/swarm", "replay": "/replay", "activity": "/activity",
        "scheduled": "/scheduled", "x_studio": "/x",
    },
    "settings": {"settings": "/settings"},
}
