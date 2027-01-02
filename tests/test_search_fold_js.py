"""The pages' search fold is the Python one for what Kazma's users write (W6).

The Memory page's map filtered its names by lower-cased text: an Arabic name
was found only in the spelling it was stored in, as the lists were. The map's
search is in the browser, so the fold is there too
(``static/js/search_fold.js``); this holds it to
``documents.arabic.fold_for_search`` over the Arabic blocks, the digits and
the Latin letters. Some other characters fold differently (a casefold
JavaScript does not have); a name in one of them is found as it is written.
"""

from __future__ import annotations

import json
import re
import shutil
import subprocess
from pathlib import Path

import pytest
from kazma_core.documents.arabic import fold_for_search

REPO = Path(__file__).resolve().parents[1]
FOLD_JS = REPO / "kazma-ui/kazma_ui/static/js/search_fold.js"
CONSOLE_JS = REPO / "kazma-ui/kazma_ui/static/js/memory_console.js"

pytestmark = pytest.mark.skipif(shutil.which("node") is None, reason="node is not installed")


def _folded(texts: list[str], source: str | None = None) -> list[str]:
    script = ("global.window = {};\n" + (source if source is not None else FOLD_JS.read_text(encoding="utf-8"))
              + "\nlet d = ''; process.stdin.on('data', c => d += c); process.stdin.on('end', () =>"
              " process.stdout.write(JSON.stringify(JSON.parse(d).map(window.kazmaSearchFold))));")
    ran = subprocess.run(["node", "-e", script], input=json.dumps(texts), capture_output=True, text=True,
                         encoding="utf-8", timeout=120, check=True)
    return json.loads(ran.stdout)


def _texts() -> list[str]:
    spans = ((0x20, 0x7F), (0x600, 0x700), (0x750, 0x780), (0x8A0, 0x8E0), (0x200C, 0x2070), (0xFB50, 0xFE00),
             (0xFE70, 0xFF00), (0xFF10, 0xFF1A))
    out = [f"ق{chr(c)}ه" for first, last in spans for c in range(first, last)]
    return out + ["القَهْوَةُ", "قهـــوة", "احمد  أحمد", "إسطنبول", "مستشفى", "شاطئ", "١٢ مارس", "Kazma كاظمة", "", "   "]


def test_every_arabic_character_folds_as_in_python():
    texts = _texts()
    differ = [(t, p, j) for t, p, j in zip(texts, map(fold_for_search, texts), _folded(texts), strict=True) if p != j]
    assert differ == []


def test_a_letter_taken_out_of_the_table_is_seen():
    """Negative control: without the taa marbuta's row, the comparison fails."""
    source = FOLD_JS.read_text(encoding="utf-8")
    cut = source.replace("\\u0629\\u06be", "\\u06be")
    assert cut != source
    assert _folded(["قهوة"], cut) != [fold_for_search("قهوة")] == _folded(["قهوة"])


@pytest.mark.parametrize("function", ["_v2gApplyFilters", "_v2gApplyPathFromQuery"])
def test_the_map_compares_folded_names(function):
    source = CONSOLE_JS.read_text(encoding="utf-8")
    body = re.search(rf"function {function}\(\) \{{(.*?)\n  \}}\n", source, re.S).group(1)
    assert "window.kazmaSearchFold(" in body
    assert "toLowerCase" not in body, "a name compared as written: an Arabic one is found in one spelling only"


def test_the_fold_loads_before_the_map():
    page = (REPO / "kazma-ui/kazma_ui/templates/memory.html").read_text(encoding="utf-8")
    base = (REPO / "kazma-ui/kazma_ui/templates/base.html").read_text(encoding="utf-8")
    assert base.index("js/search_fold.js") < base.index("js/app.js") < base.index("{% block scripts %}")
    assert '{% extends "base.html" %}' in page and page.index("{% block scripts %}") < page.index("js/memory_console.js")


def test_page_words_fold_like_python():
    words = "Ahmed أحمد احمد أَحْمَد أحمــد إيمان آمال هدى هدي ١٢٣ ۱۲۳ الميزانية الميزانيه الذاكره اللغه".split()
    words.extend(["أحمد\u0085١٢٣", "اللغة  العربية", "ΟΣ", "Straße"])
    assert _folded(words) == list(map(fold_for_search, words))


@pytest.mark.parametrize("surface", ["chat", "overlay", "settings"])
def test_search_keeps_the_written_title(surface):
    from tests._js_source import js_function_body

    def method(file, name):
        return js_function_body(FOLD_JS.parent / (file + ".js"), name)

    script = "global.window = {};\n" + FOLD_JS.read_text(encoding="utf-8")
    script += "\n".join(method("chat", name) for name in ("_setSessionFilter", "renderSessionList", "highlightTitle"))
    script += "\nconst app = {" + method("modules/stores", "doSearch") + ","
    script += method("modules/components", "filterSettings") + "};\n"
    script += """
const assert = require('node:assert/strict'), surface = process.argv[2];
const document = {querySelector(){}, getElementById(){}, dispatchEvent(){}}, CustomEvent = class {};
const sessionListEl = {querySelectorAll: () => []}, _sessionsLeft = false, _paintTakenOut = () => {};
const ti = (_, s) => s, escapeHtml = s => s, sessionRowHtml = s => s.title;
const title = 'Ahmed أحمد ١٢٣ الميزانية', sessions = [{title, pinned:true}, {title:'other', pinned:true}];
let searchQuery = '';
global.fetch = async () => ({ok:true, json:async () => sessions});
app._pages = [];
const button = {dataset:{settingsTab:'tab'}};
const parentElement = {classList:{toggle(){}}, querySelectorAll: () => [button]};
app.$refs = {settingList:{querySelectorAll: () => [{parentElement, dataset:{}, closest(){}}]}};
window.KAZMA_I18N = {'settings.tab_tab': {ar:'الذاكرة اللغة', en:'Memory language'}};
(async () => {
  if (surface === 'settings') {
    for (const q of ['الذاكرة','الذاكره','اللغه','MEMORY','other']) {
      app.filterSettings(q);
      assert.equal(button.hidden, q === 'other', q);
    }
    return;
  }
  for (const q of ['ahmed','احمد','أَحْمَد','أحمــد','123','۱۲۳','الميزانيه']) {
    if (surface === 'chat') {
      _setSessionFilter(q);
      assert.ok(sessionListEl.innerHTML.endsWith(title), q);
    } else {
      app.query = q;
      await app.doSearch();
      assert.deepEqual(app.results.map(r => r.title), [title], q);
    }
  }
  assert.equal(highlightTitle('أَحْمَد', 'احمد'), '<mark>أَحْمَد</mark>');
  assert.equal(highlightTitle('أَحْمَد  ١٢٣', '123'), 'أَحْمَد  <mark>١٢٣</mark>');
})().catch(e => { console.error(e); process.exitCode = 1; });
"""
    subprocess.run(["node", "-", surface], input=script, encoding="utf-8", timeout=30, check=True)
