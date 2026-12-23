"""The side menu each person arranges (the owner's request of 2026-11-19).

* **The catalog** (``kazma_ui/nav_menu.py``) is the one list of the menu:
  every item has its words in English and Arabic, a known group, an icon in
  the template, a rule the page can ask, and a page the command palette
  offers too. The IDE sits under Agents & tools, no longer under Work.
* **The setting** ``ui.nav_menu`` holds each account's layout: its shape is
  checked on every way it is written (``settings_validation``), it is a
  person's own (``settings_scope``: ``account``; the install's writers refuse
  it once Spaces is enforced) and a backup carries it (``settings_restore``).
* **The route** ``PUT /api/nav-menu`` keeps the signed-in person's layout and
  refuses what the menu cannot hold (Settings hidden, a group or item named
  twice, a name too long, a body that is not the layout); ``null`` brings
  the default back. A page drawn after a save shows it; a hidden item is
  drawn with ``hidden``.
* **Per person**: with Spaces enforced, each member's layout is their own.

Gates over the catalog enumerate it, each with a negative control (a planted
item the check must report).
"""

from __future__ import annotations

import asyncio
import dataclasses
import json
import re
from pathlib import Path
from typing import Any

import pytest
from kazma_core.config_store import get_config_store
from kazma_core.settings_validation import SettingRejected, validate_setting
from kazma_ui import nav_menu
from kazma_ui.nav_menu import GROUPS, ITEMS, NAV_MENU_KEY, LayoutRejected, NavGroup, NavItem, _normalize_layout

from tests._menu_order import MENU

REPO = Path(__file__).resolve().parents[1]
SIDEBAR = REPO / "kazma-ui" / "kazma_ui" / "templates" / "components" / "sidebar.html"
SEARCH_PAGES = REPO / "kazma-ui" / "kazma_ui" / "static" / "js" / "modules" / "search_pages.js"


def _sample(item: str, group: str, **rest: Any) -> NavItem:
    return NavItem(item, f"/{item}", "nav.chat", group, item, **rest)


#: A menu of this file's own. How a layout is kept and drawn does not depend
#: on which pages Kazma has: a page dropped from the product fails the one
#: test that holds the owner's menu, not every test whose layout named it.
SAMPLE_GROUPS = tuple(NavGroup(group, "nav.chat") for group in ("mornings", "shelf", "evenings", "yard", "doors"))
SAMPLE_ITEMS = (
    _sample("apple", "mornings"), _sample("pear", "mornings"), _sample("plum", "mornings"),
    _sample("map", "shelf"), _sample("atlas", "shelf"), _sample("letter", "shelf"), _sample("novel", "shelf"),
    _sample("lamp", "evenings"), _sample("candle", "evenings"), _sample("torch", "evenings"),
    _sample("lantern", "evenings"),
    _sample("swing", "yard"), _sample("pond", "yard"), _sample("bench", "yard"), _sample("gate", "yard"),
    _sample("settings", "doors", always_shown=True),
)


@pytest.fixture(autouse=True)
def _own_menu(monkeypatch):
    """The module arranges the sample. The tests of the product's catalog read
    the ``GROUPS`` and ``ITEMS`` imported above, which stay the product's."""
    monkeypatch.setattr(nav_menu, "GROUPS", SAMPLE_GROUPS)
    monkeypatch.setattr(nav_menu, "ITEMS", SAMPLE_ITEMS)
    monkeypatch.setattr(nav_menu, "_GROUP_IDS", tuple(group.id for group in SAMPLE_GROUPS))
    monkeypatch.setattr(nav_menu, "_BY_ID", {item.id: item for item in SAMPLE_ITEMS})


@pytest.fixture(autouse=True)
def _fresh_copy():
    """Every test starts with no stored menus and the page's copy empty."""
    get_config_store().delete(NAV_MENU_KEY)
    nav_menu._cache.update(value=None, at=0.0, refreshing=False, store=None)
    yield
    get_config_store().delete(NAV_MENU_KEY)
    nav_menu._cache.update(value=None, at=0.0, refreshing=False, store=None)


# ── the catalog ─────────────────────────────────────────────────────────


def _unworded(items: list[NavItem], groups: list[Any]) -> list[str]:
    from kazma_ui.i18n import TRANSLATIONS

    missing = []
    for key in [item.label_key for item in items] + [group.title_key for group in groups]:
        entry = TRANSLATIONS.get(key) or {}
        for lang in ("en", "ar"):
            if not entry.get(lang) or entry.get(lang) == key:
                missing.append(f"{key} ({lang})")
    return missing


def test_every_item_and_group_has_its_words_in_both_languages() -> None:
    assert not _unworded(list(ITEMS), list(GROUPS))


def test_control_an_item_with_no_words_is_reported() -> None:
    planted = NavItem("planted", "/planted", "nav.planted_nowhere", "work", "planted")
    assert _unworded([planted], []) == ["nav.planted_nowhere (en)", "nav.planted_nowhere (ar)"]


def test_the_catalog_is_whole_and_settings_cannot_be_hidden() -> None:
    ids = [item.id for item in ITEMS]
    assert len(ids) == len(set(ids)), "an item is in the catalog twice"
    assert len({item.href for item in ITEMS}) == len(ITEMS), "two items open the same page"
    groups = {group.id for group in GROUPS}
    assert {item.group for item in ITEMS} <= groups
    assert [item.id for item in ITEMS if item.always_shown] == ["settings"]


def _unknown_rules(items: list[NavItem]) -> list[str]:
    from kazma_core.spaces.features import FEATURES

    bad = []
    for item in items:
        rule = item.shown_when
        if rule in ("", "development", "spaces", "admin"):
            continue
        if rule.startswith("feature:") and rule.split(":", 1)[1] in FEATURES:
            continue
        bad.append(f"{item.id}: {rule!r}")
    return bad


def test_every_rule_is_one_the_page_can_ask() -> None:
    assert not _unknown_rules(list(ITEMS))


def test_the_admin_rule_follows_the_viewer(monkeypatch) -> None:
    """``shown_when="admin"`` (MCP, 2026-12-05): the admin's pages are offered
    to whoever may use the admin's routes (``auth.install_settings_here``)."""
    from kazma_ui import auth, nav_menu

    assert {item.shown_when for item in ITEMS if item.id == "mcp"} <= {"admin"}
    admins = _sample("planted", "yard", shown_when="admin")
    monkeypatch.setattr(auth, "install_settings_here", lambda: True)
    assert nav_menu._shown_here(admins)
    monkeypatch.setattr(auth, "install_settings_here", lambda: False)
    assert not nav_menu._shown_here(admins)


def test_control_a_rule_the_page_cannot_ask_is_reported() -> None:
    planted = NavItem("planted", "/planted", "nav.chat", "work", "planted", shown_when="feature:nope")
    assert _unknown_rules([planted]) == ["planted: 'feature:nope'"]


def _without_icon(items: list[NavItem], template: str) -> list[str]:
    return [item.id for item in items if f"name == '{item.id}'" not in template]


def test_every_item_has_its_icon_in_the_template() -> None:
    assert not _without_icon(list(ITEMS), SIDEBAR.read_text(encoding="utf-8"))


def test_control_an_item_with_no_icon_is_reported() -> None:
    planted = NavItem("planted", "/planted", "nav.chat", "work", "planted")
    assert _without_icon([planted], SIDEBAR.read_text(encoding="utf-8")) == ["planted"]


def _not_in_the_palette(items: list[NavItem], pages_js: str) -> list[str]:
    offered = set(re.findall(r'href:\s*"([^"]+)"', pages_js))
    return [item.href for item in items if item.href not in offered]


def test_the_command_palette_offers_every_page_of_the_menu() -> None:
    assert not _not_in_the_palette(list(ITEMS), SEARCH_PAGES.read_text(encoding="utf-8"))


def test_control_a_page_missing_from_the_palette_is_reported() -> None:
    planted = NavItem("planted", "/planted", "nav.chat", "work", "planted")
    assert _not_in_the_palette([planted], SEARCH_PAGES.read_text(encoding="utf-8")) == ["/planted"]


def test_the_template_lists_no_menu_entry_of_its_own() -> None:
    """The one catalog: the template draws the items it is given, it names
    none (a link written there would be outside every person's layout)."""
    source = SIDEBAR.read_text(encoding="utf-8")
    nav = source.split("<nav", 1)[1].split("</nav>", 1)[0]
    assert not re.findall(r'href="/', nav), "the sidebar template names a page of its own"
    assert '{% for group in menu %}' in nav and 'href="{{ item.href }}"' in nav


# ── arranging ───────────────────────────────────────────────────────────


def _everything(_item: NavItem) -> bool:
    return True


def _ids(groups: list[dict[str, Any]]) -> dict[str, list[str]]:
    return {group["id"]: [entry["item"].id for entry in group["items"]] for group in groups}


def test_the_default_menu_is_the_catalog_in_order() -> None:
    drawn = nav_menu.arranged(None, _everything)
    assert [group["id"] for group in drawn] == [group.id for group in SAMPLE_GROUPS]
    assert _ids(drawn) == {group.id: [item.id for item in SAMPLE_ITEMS if item.group == group.id]
                           for group in SAMPLE_GROUPS}
    assert all(group["name"] is None for group in drawn)


def _menu_changes(groups: tuple[NavGroup, ...], items: tuple[NavItem, ...],
                  asked: dict[str, dict[str, str]]) -> list[str]:
    """How a catalog differs from the menu *asked* for, in words."""
    menu = {group.id: tuple(item.id for item in items if item.group == group.id) for group in groups}
    wanted = {item: group for group, ids in asked.items() for item in ids}
    held = {item.id: item.group for item in items}
    changes = [f"{item} is gone (it was in {group})" for item, group in wanted.items() if item not in held]
    changes += [f"{item} is new, in {group}" for item, group in held.items() if item not in wanted]
    changes += [f"{item} moved from {wanted[item]} to {group}" for item, group in held.items()
                if wanted.get(item, group) != group]
    pages = {item: page for ids in asked.values() for item, page in ids.items()}
    changes += [f"{item.id} opens {item.href}, not {pages[item.id]}" for item in items
                if pages.get(item.id, item.href) != item.href]
    if tuple(menu) != tuple(asked):
        changes.append(f"the groups are {list(menu)}, not {list(asked)}")
    if not changes:
        changes += [f"the order in {group} is {list(menu[group])}, not {list(ids)}"
                    for group, ids in asked.items() if menu[group] != tuple(ids)]
    return changes


def test_the_catalog_is_the_menu_the_owner_asked_for() -> None:
    changes = _menu_changes(GROUPS, ITEMS, MENU)
    assert not changes, (
        f"The side menu changed: {'; '.join(changes)}. If the owner decided it, make the same change to MENU in "
        "tests/_menu_order.py (the one copy the tests hold). If not, put kazma_ui/nav_menu.py back.")


def test_control_a_menu_changed_by_accident_is_reported() -> None:
    """On the sample, so neither a real change nor a decided one fails here."""
    groups, items = SAMPLE_GROUPS, SAMPLE_ITEMS
    asked = {group.id: {item.id: item.href for item in items if item.group == group.id} for group in groups}
    assert _menu_changes(groups, items, asked) == []
    dropped = tuple(item for item in items if item.id != "bench")
    assert _menu_changes(groups, dropped, asked) == ["bench is gone (it was in yard)"]
    assert _menu_changes(groups, (*items, _sample("planted", "shelf")), asked) == ["planted is new, in shelf"]
    moved = tuple(dataclasses.replace(item, group="shelf") if item.id == "lamp" else item for item in items)
    assert _menu_changes(groups, moved, asked) == ["lamp moved from evenings to shelf"]
    elsewhere = tuple(dataclasses.replace(item, href="/x2") if item.id == "gate" else item for item in items)
    assert _menu_changes(groups, elsewhere, asked) == ["gate opens /x2, not /gate"]
    swapped = (items[1], items[0], *items[2:])
    assert _menu_changes(groups, swapped, asked) == [
        "the order in mornings is ['pear', 'apple', 'plum'], not ['apple', 'pear', 'plum']"]
    assert _menu_changes(groups[::-1], items, asked) == [
        "the groups are ['doors', 'yard', 'evenings', 'shelf', 'mornings'], "
        "not ['mornings', 'shelf', 'evenings', 'yard', 'doors']"]


def test_a_layout_moves_orders_names_and_hides() -> None:
    layout = {"groups": [{"id": "mornings", "name": "Daily", "items": ["lantern", "apple"]},
                         {"id": "evenings", "name": None, "items": ["torch", "lamp"]}],
              "hidden": ["bench"]}
    drawn = nav_menu.arranged(layout, _everything)
    ids = _ids(drawn)
    # Placed items in the layout's order; an item it does not place stays
    # in its default group, after (Pear and Plum, Candle).
    assert ids["mornings"] == ["lantern", "apple", "pear", "plum"]
    assert ids["evenings"] == ["torch", "lamp", "candle"]
    assert drawn[0]["name"] == "Daily"
    hidden = {entry["item"].id for group in drawn for entry in group["items"] if entry["hidden"]}
    assert hidden == {"bench"}


def test_an_item_a_newer_build_adds_goes_into_its_default_group(monkeypatch) -> None:
    newer = (*SAMPLE_ITEMS, _sample("newpage", "shelf"))
    monkeypatch.setattr(nav_menu, "ITEMS", newer)
    monkeypatch.setattr(nav_menu, "_BY_ID", {item.id: item for item in newer})
    layout = {"groups": [{"id": "shelf", "name": None, "items": ["novel", "map"]}], "hidden": []}
    assert _ids(nav_menu.arranged(layout, _everything))["shelf"][-1] == "newpage"


def test_an_item_a_build_no_longer_has_is_dropped_not_refused() -> None:
    kept = _normalize_layout({"groups": [{"id": "mornings", "items": ["gone_page", "apple"]}],
                             "hidden": ["gone_too"]})
    assert kept == {"groups": [{"id": "mornings", "name": None, "items": ["apple"]}], "hidden": []}


def test_an_item_the_page_does_not_offer_is_not_drawn() -> None:
    drawn = nav_menu.arranged(None, lambda item: item.id != "gate")
    assert "gate" not in _ids(drawn)["yard"]


def test_the_page_asks_each_item_s_rule(monkeypatch) -> None:
    from kazma_core.spaces import features, scope, tools

    monkeypatch.setattr(tools, "development_here", lambda: False)
    monkeypatch.setattr(features, "feature_here", lambda name: name != "documents")
    monkeypatch.setattr(scope, "spaces_enforced", lambda: False)
    shown = [rule for rule in ("", "development", "spaces", "feature:documents", "feature:knowledge")
             if nav_menu._shown_here(_sample("planted", "yard", shown_when=rule))]
    assert shown == ["", "feature:knowledge"]


# ── the shape rule ──────────────────────────────────────────────────────


@pytest.mark.parametrize("layout, why", [
    ([], "an object"),
    ({"groups": [], "extra": 1}, "no 'extra'"),
    ({"groups": [{"id": "elsewhere", "items": []}]}, "no group 'elsewhere'"),
    ({"groups": [{"id": "mornings", "items": []}, {"id": "mornings", "items": []}]}, "named twice"),
    ({"groups": [{"id": "mornings", "items": ["apple", "apple"]}]}, "placed twice"),
    ({"groups": [{"id": "mornings", "items": ["apple"]}, {"id": "evenings", "items": ["apple"]}]}, "placed twice"),
    ({"groups": [{"id": "mornings", "name": "x" * 41, "items": []}]}, "at most 40"),
    ({"groups": [{"id": "mornings", "name": 7, "items": []}]}, "is text"),
    ({"groups": [{"id": "mornings", "items": "apple"}]}, "a list"),
    ({"groups": [{"id": "mornings", "items": [], "colour": "red"}]}, "'id', 'name' and 'items'"),
    ({"hidden": ["settings"]}, "always shown"),
])
def test_a_layout_the_menu_cannot_hold_is_refused(layout, why) -> None:
    with pytest.raises(LayoutRejected, match=re.escape(why)):
        _normalize_layout(layout)


def test_a_group_name_is_tidied() -> None:
    kept = _normalize_layout({"groups": [{"id": "mornings", "name": "  My\u202e  work\n ", "items": []},
                                        {"id": "evenings", "name": "   ", "items": []}]})
    assert [group["name"] for group in kept["groups"]] == ["My work", None]
    arabic = _normalize_layout({"groups": [{"id": "mornings", "name": "عملي", "items": []}]})
    assert arabic["groups"][0]["name"] == "عملي"


def test_the_setting_is_checked_on_every_way_it_is_written() -> None:
    good = {"owner": {"groups": [{"id": "mornings", "name": "Mine", "items": ["lantern"]}], "hidden": []}}
    value, category = validate_setting(NAV_MENU_KEY, good)
    assert category == "ui" and value["owner"]["groups"][0]["items"] == ["lantern"]
    with pytest.raises(SettingRejected, match="always shown"):
        validate_setting(NAV_MENU_KEY, {"owner": {"hidden": ["settings"]}})
    with pytest.raises(SettingRejected, match="account id"):
        validate_setting(NAV_MENU_KEY, {"Not An Id!": {"hidden": []}})
    with pytest.raises(SettingRejected):
        validate_setting(NAV_MENU_KEY, ["owner"])


def test_the_setting_is_a_person_s_own_and_a_backup_carries_it(monkeypatch) -> None:
    from kazma_core import settings_scope
    from kazma_core.settings_restore import SETTING, classify
    from kazma_core.spaces import scope

    assert settings_scope._scope_of_key(NAV_MENU_KEY) == settings_scope.ACCOUNT
    assert settings_scope._scope_of_key("ui.port") == settings_scope.INSTALL  # control
    assert classify(NAV_MENU_KEY) == SETTING
    assert settings_scope.install_writer_refusal(NAV_MENU_KEY) is None  # Spaces off: as before
    monkeypatch.setattr(scope, "_enforced", True)
    assert "belongs to a person" in (settings_scope.install_writer_refusal(NAV_MENU_KEY) or "")


def test_every_role_may_keep_its_own_menu() -> None:
    from kazma_core.security.platform_rbac import role_allows

    assert role_allows("viewer", "/api/nav-menu", "PUT")
    assert not role_allows("viewer", "/api/settings/active_model", "PUT")  # control
    assert not role_allows("nobody", "/api/nav-menu", "PUT")


# ── whose menu ──────────────────────────────────────────────────────────


def test_the_menu_is_the_bound_account_s(monkeypatch) -> None:
    from kazma_core.spaces import scope

    assert nav_menu.menu_account() == scope.OWNER_ACCOUNT_ID  # Spaces off, nobody signed in
    with scope.bind_scope("default", "u0123456789ab"):
        assert nav_menu.menu_account() == "u0123456789ab"
    monkeypatch.setattr(scope, "_enforced", True)
    assert nav_menu.menu_account() is None  # enforced, no account: no menu of anyone's


def test_a_save_is_kept_per_account_and_shown_at_once() -> None:
    nav_menu.save_layout("owner", {"groups": [{"id": "mornings", "name": "Mine", "items": ["lantern"]}]})
    nav_menu.save_layout("u0123456789ab", {"hidden": ["bench"]})
    stored = get_config_store().get(NAV_MENU_KEY)
    assert set(stored) == {"owner", "u0123456789ab"}
    assert nav_menu._layout_of("owner")["groups"][0]["name"] == "Mine"
    assert nav_menu._layout_of("u0123456789ab")["hidden"] == ["bench"]
    nav_menu.save_layout("owner", None)
    assert set(get_config_store().get(NAV_MENU_KEY)) == {"u0123456789ab"}
    assert nav_menu._layout_of("owner") is None


#: A layout kept by an older build: a group this build removed ("tools"),
#: Settings hidden (an item this build always shows), a name past today's
#: length. The review of 6bdd5ba7e: one such layout made every menu the
#: default, and the next save by anyone erased every other account's.
_OLDER_BUILDS = {
    "groups": [{"id": "tools", "name": "Old", "items": ["torch"]},
               {"id": "mornings", "name": "y" * 60, "items": ["lantern", "apple"]}],
    "hidden": ["settings", "bench"],
}
_GOOD = {"groups": [{"id": "mornings", "name": "Mine", "items": ["map"]}], "hidden": ["pond"]}


def test_control_a_strict_reading_refuses_the_older_build_s_layout() -> None:
    with pytest.raises(LayoutRejected, match="no group 'tools'"):
        nav_menu.normalize_menus({"owner": _GOOD, "u0123456789ab": _OLDER_BUILDS})


def test_one_account_s_layout_a_build_no_longer_fits_keeps_every_other() -> None:
    get_config_store().set(NAV_MENU_KEY, {"owner": _GOOD, "u0123456789ab": _OLDER_BUILDS,
                                          "u_bad": {"groups": "nope"}, "uaaaaaaaaaaaa": "not a layout"},
                           category="ui")
    menus = nav_menu._read_menus()
    assert menus["owner"] == {"groups": [{"id": "mornings", "name": "Mine", "items": ["map"]}],
                              "hidden": ["pond"]}
    # Repaired, not dropped: the removed group's items go home, Settings is
    # shown, the name too long is the catalog's.
    assert menus["u0123456789ab"] == {"groups": [{"id": "mornings", "name": None, "items": ["lantern", "apple"]}],
                                      "hidden": ["bench"]}
    assert "uaaaaaaaaaaaa" not in menus
    drawn = nav_menu.arranged(_OLDER_BUILDS, lambda _item: True)
    assert [entry["item"].id for entry in drawn[0]["items"]][:2] == ["lantern", "apple"]

    # A save by a third account carries both over.
    nav_menu.save_layout("ubbbbbbbbbbbb", {"hidden": ["novel"]})
    stored = get_config_store().get(NAV_MENU_KEY)
    assert stored["owner"] == menus["owner"]
    assert stored["u0123456789ab"] == menus["u0123456789ab"]
    assert stored["ubbbbbbbbbbbb"] == {"groups": [], "hidden": ["novel"]}


def test_a_refresh_a_save_overtook_is_not_served() -> None:
    started = nav_menu._generation()
    before = nav_menu._read_menus()  # read before the save commits
    nav_menu.save_layout("owner", {"hidden": ["bench"]})
    assert nav_menu._remember(before, read_at=started) is False
    assert nav_menu._layout_of("owner") == {"groups": [], "hidden": ["bench"]}
    # Control: a read that started after the save is served.
    assert nav_menu._remember({}, read_at=nav_menu._generation()) is True
    assert nav_menu._cache["value"] == {}


def test_the_first_page_on_the_loop_draws_the_default_and_reads_off_it(monkeypatch) -> None:
    get_config_store().set(NAV_MENU_KEY, {"owner": {"groups": [], "hidden": ["bench"]}}, category="ui")
    reads: list[str] = []

    def counted_read() -> dict:
        import threading

        reads.append(threading.current_thread().name)
        return {"owner": {"groups": [], "hidden": ["bench"]}}

    monkeypatch.setattr(nav_menu, "_read_menus", counted_read)

    async def draw() -> Any:
        loop_thread = __import__("threading").current_thread().name
        first = nav_menu._layout_of("owner")
        assert reads == []  # nothing read on the loop
        await asyncio.sleep(0.3)
        return first, loop_thread, nav_menu._layout_of("owner")

    first, loop_thread, later = asyncio.run(draw())
    assert first is None and later == {"groups": [], "hidden": ["bench"]}
    assert reads and loop_thread not in reads


def test_a_refused_layout_writes_nothing() -> None:
    nav_menu.save_layout("owner", {"hidden": ["bench"]})
    with pytest.raises(LayoutRejected):
        nav_menu.save_layout("owner", {"hidden": ["settings"]})
    assert get_config_store().get(NAV_MENU_KEY) == {"owner": {"groups": [], "hidden": ["bench"]}}


def test_a_page_drawn_on_the_loop_reads_the_copy_not_the_store(monkeypatch) -> None:
    nav_menu._cache.update(value={"owner": {"groups": [], "hidden": ["bench"]}}, at=0.0,
                           store=nav_menu._store_now())

    def no_read() -> dict:
        raise AssertionError("the store was read on the event loop")

    async def draw() -> Any:
        monkeypatch.setattr(nav_menu, "_read_menus", no_read)
        layout = nav_menu._layout_of("owner")
        # The stale copy is served; its refresh runs in a thread, later.
        assert nav_menu._cache["refreshing"] is True
        monkeypatch.setattr(nav_menu, "_read_menus", lambda: {})
        await asyncio.sleep(0.2)
        return layout

    assert asyncio.run(draw()) == {"groups": [], "hidden": ["bench"]}


# ── the route, through the real app ─────────────────────────────────────


@pytest.fixture(scope="module")
def built():
    from fastapi.testclient import TestClient
    from kazma_ui.app import create_app

    app = create_app()
    with TestClient(app, client=("127.0.0.1", 40000), base_url="http://127.0.0.1:9090") as client:
        yield app, client


@pytest.fixture
def client(built):
    return built[1]


def _nav(page: str) -> str:
    return page.split('<nav class="nav-links"', 1)[1].split("</nav>", 1)[0]


def _group_items(page: str, group: str) -> list[str]:
    nav = _nav(page)
    chunk = nav.split(f'data-nav-group="{group}"', 1)[1].split("data-nav-group=", 1)[0]
    return re.findall(r'data-nav-item="([a-z_]+)"', chunk)


def test_a_saved_menu_is_drawn_on_the_next_page_and_reset_brings_the_default(client) -> None:
    assert _group_items(client.get("/chat").text, "evenings")[-1] == "lantern"
    layout = {"groups": [{"id": "mornings", "name": "Daily <b>", "items": ["lantern", "apple"]}],
              "hidden": ["bench"]}
    answer = client.put("/api/nav-menu", json={"layout": layout})
    assert answer.status_code == 200, answer.text
    assert answer.json()["layout"]["groups"][0]["items"] == ["lantern", "apple"]
    page = client.get("/chat").text
    assert _group_items(page, "mornings")[:2] == ["lantern", "apple"]
    assert "lantern" not in _group_items(page, "evenings")
    assert "data-nav-group-title>Daily &lt;b&gt;</span>" in _nav(page), "the name is not escaped"
    assert re.search(r'data-nav-item="bench"\s+hidden', _nav(page)), "a hidden item is not drawn hidden"
    reset = client.put("/api/nav-menu", json={"layout": None})
    assert reset.status_code == 200 and reset.json() == {"ok": True, "layout": None}
    page = client.get("/chat").text
    assert _group_items(page, "mornings") == ["apple", "pear", "plum"]
    assert not re.search(r'data-nav-item="bench"\s+hidden', _nav(page))


def test_the_arabic_page_draws_the_same_menu_in_arabic(client) -> None:
    from kazma_ui.i18n import t

    client.put("/api/nav-menu", json={"layout": {"groups": [{"id": "evenings", "name": "أدواتي",
                                                             "items": ["lantern"]}]}})
    page = client.get("/chat", cookies={"kazma-lang": "ar"}).text
    assert 'dir="rtl"' in page
    nav = _nav(page)
    assert "data-nav-group-title>أدواتي</span>" in nav
    assert t("nav.arrange", "ar") in nav and t("nav.move_up", "ar", item=t("nav.chat", "ar")) in nav


@pytest.mark.parametrize("body, status, code", [
    (b'{"layout": {"hidden": ["settings"]}}', 400, "bad_layout"),
    (b'{"layout": {"groups": [{"id": "nowhere", "items": []}]}}', 400, "bad_layout"),
    (b'{"groups": []}', 400, "bad_layout"),
    (b'{"layout": null, "account": "someone"}', 400, "bad_layout"),
    (b'[1, 2]', 400, "bad_layout"),
    (b'{not json', 400, "invalid_json"),
])
def test_the_route_refuses_what_the_menu_cannot_hold(client, body, status, code) -> None:
    client.put("/api/nav-menu", json={"layout": {"hidden": ["bench"]}})
    answer = client.put("/api/nav-menu", content=body, headers={"content-type": "application/json"})
    assert answer.status_code == status and answer.json()["code"] == code, answer.text
    assert get_config_store().get(NAV_MENU_KEY) == {"owner": {"groups": [], "hidden": ["bench"]}}


def test_a_body_past_the_route_s_limit_is_refused_unread(client) -> None:
    from kazma_ui.body_limits import body_limit

    assert body_limit("PUT", "/api/nav-menu") == nav_menu.MAX_BODY_BYTES
    big = json.dumps({"layout": {"groups": [{"id": "mornings", "name": "x" * nav_menu.MAX_BODY_BYTES}]}})
    answer = client.put("/api/nav-menu", content=big.encode(), headers={"content-type": "application/json"})
    assert answer.status_code == 413


def test_the_route_holds_a_layout_to_four_kib(client) -> None:
    # A layout of every item with five long Arabic names: under the limit.
    whole = {"groups": [{"id": group.id, "name": "ع" * nav_menu.MAX_GROUP_NAME,
                         "items": [item.id for item in SAMPLE_ITEMS if item.group == group.id]} for group in SAMPLE_GROUPS],
             "hidden": ["bench"]}
    body = json.dumps({"layout": whole}, ensure_ascii=False).encode()
    assert len(body) < 2048
    answer = client.put("/api/nav-menu", content=body, headers={"content-type": "application/json"})
    assert answer.status_code == 200, answer.text
    padded = json.dumps({"layout": {"hidden": ["bench"]}}) + " " * nav_menu.MAX_LAYOUT_BYTES
    answer = client.put("/api/nav-menu", content=padded.encode(), headers={"content-type": "application/json"})
    assert answer.status_code == 413 and answer.json()["code"] == "too_large"


def test_a_store_that_cannot_be_written_is_said(client, monkeypatch) -> None:
    def broken(*_args: Any, **_kwargs: Any) -> Any:
        raise OSError("disk gone")

    monkeypatch.setattr(type(get_config_store()), "atomic_update", broken)
    answer = client.put("/api/nav-menu", json={"layout": {"hidden": ["bench"]}})
    assert answer.status_code == 503 and answer.json()["code"] == "not_saved"
    assert "disk gone" not in answer.text


# ── per person, with Spaces enforced ────────────────────────────────────


@pytest.fixture
def enforced(monkeypatch):
    from kazma_core.security.vault import reset_posture_cache
    from kazma_core.spaces import identity, scope

    monkeypatch.setattr(scope, "_enforced", True)
    try:
        yield
    finally:
        get_config_store().delete(identity.REGISTRY_KEY)
        reset_posture_cache()


def _as(monkeypatch, principal: dict[str, Any]) -> None:
    from kazma_ui import auth

    monkeypatch.setattr(auth, "get_request_principal", lambda request: principal)


def _member(name: str) -> dict[str, Any]:
    from kazma_core.spaces import people
    from kazma_core.spaces.scope import OWNER_ACCOUNT_ID

    person = people.create_person(name, "a-long-enough-password", by=OWNER_ACCOUNT_ID)
    return {"source": "session", "role": "operator", "user_id": person["id"], "actor": "login",
            "username": person["name"], "account": person["id"]}


def test_each_member_keeps_their_own_menu(client, enforced, monkeypatch) -> None:
    from kazma_ui import space_binding

    dana, omar = _member("dana-menu"), _member("omar-menu")
    _as(monkeypatch, dana)
    saved = client.put("/api/nav-menu", json={"layout": {"groups": [{"id": "mornings", "name": "Dana's",
                                                                     "items": ["map", "apple"]}]}})
    assert saved.status_code == 200, saved.text
    dana_account = space_binding.account_of(dana)
    assert set(get_config_store().get(NAV_MENU_KEY)) == {dana_account}, "saved under another account"
    assert "data-nav-group-title>Dana&#39;s</span>" in _nav(client.get("/chat").text)

    _as(monkeypatch, omar)
    page = client.get("/chat").text
    assert "Dana" not in _nav(page), "one member's menu was drawn for another"
    assert "map" not in _group_items(page, "mornings") and _group_items(page, "mornings")[0] == "apple"
    client.put("/api/nav-menu", json={"layout": None})  # Omar's reset leaves Dana's
    assert set(get_config_store().get(NAV_MENU_KEY)) == {dana_account}
