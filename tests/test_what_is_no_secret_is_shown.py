"""An approval card shows a command or code where no secret is hidden: ordinary lines keep their Approve. What could be
the secret itself stays hidden, and a card answered late or raised by a worker is judged like every other."""

from __future__ import annotations

import json

import pytest

from kazma_core.safety.card_notes import NOTE_TEXT
from kazma_core.security.approval_args import covered_notes, redact_arguments
from kazma_core.swarm.safety import SafetyMiddleware
from tests import test_approvals_reach_the_asker as home
from tests.test_approvals_reach_the_asker import chat_paused, team  # noqa: F401 - a fixture
from tests.test_card_answers_itself import _answer
from tests.test_masks_cover_a_value_only import DENY_ONLY, LONG_KEY, _card, _offers_approve, _prompt, _shown
from tests.test_swarm_card_says_why import _ask, _local  # noqa: F401 - a fixture

#: Everyday lines without any trick. Each can be approved.
PYTHON = [
    'password = getpass.getpass()', 'password = getpass("Password: ")', 'password = input("Password: ")', 'api_key = load_key()',
    'api_key = os.environ.get("OPENAI_API_KEY")', 'api_key = os.environ.get("OPENAI_API_KEY", "")', 'api_key = os.getenv("KEY")',
    'secret = os.getenv("JWT")', 'api_key = os.environ["OPENAI_KEY"]', 'password = os.environ["DB_PASS"]',
    "password = os.environ.get('PGPASSWORD')", "def login(user: str, password: str) -> bool:\n    return True",
    "def login(user, password=None):\n    pass", "def f(api_key: str | None = None, x=1): ...",
    'class S(BaseModel):\n    api_key: str = ""\n    db: str', "class S:\n    password: Optional[str] = None",
    "class S:\n    password = Column(String(80))", 'if not password:\n    print("x")', "if password:\n    login()",
    "if not api_key:\n    sys.exit(1)", "if password == stored:\n    ok()", "password = password.strip()",
    'password = "".join(chars)', "secret = secrets.token_hex(32)", 'secret: bytes = b"x"',
    'headers = {"Authorization": f"Bearer {token}"}', 'headers = {"Authorization": "Bearer " + token}',
    'headers = {"X-Api-Key": api_key}', 'data = {"password": password, "user": user}',
    'params = {"api_key": "abc123", "city": "Riyadh"}', 'requests.get(url, params={"api_key": key})',
    'requests.get("https://api.example.com/w?api_key=abc123&city=Riyadh")',
    'url = f"https://api.example.com/w?api_key={key}&city={city}"', 'url = f"https://api.example.com/w?city={city}&api_key={key}"',
    'print("password:", password)', 'print("The password is wrong")',
    "PIN = 17\nGPIO.setup(PIN, GPIO.OUT)", "LED_PIN = 17", 'parser.add_argument("--password", help="the password")',
    'parser.add_argument("--api-key", required=True)', 'df = df.drop(columns=["password"])',
    'cur.execute("SELECT id FROM users WHERE password = %s", (p,))', 'conn = psycopg.connect(f"host=h password={pw} dbname=d")',
    'conn = psycopg.connect("host=h password=abc123 dbname=d")',
    'print("أدخل كلمة السر: ")', 'print("كلمة المرور غير صحيحة")', 'soup.find("input", {"name": "password"})',
    'page.fill("#password", "abc123")', 'page.fill("input[name=password]", pw)', 'page.locator("input[type=password]").fill(pw)',
]
SHELL = [
    'git log --grep "secret"', 'git commit -m "Hide secret values"', "kubectl get secret", 'grep -rn "password=" src',
    "grep -rn 'api_key:' config.yaml", "PGPASSWORD=abc123 psql -h h -U u d", "sshpass -p abc123 ssh u@h",
    "curl -u user:abc123 https://h.example", f'curl "https://h.example/w?key={LONG_KEY}&city=Riyadh"', "export API_KEY=$OPENAI_KEY && python x.py",
    "gh secret set API_KEY --body abc123", "aws configure set aws_secret_access_key abc123", "set API_KEY=abc123&& python x.py",
    '$env:API_KEY="abc123"; python x.py', '$env:API_KEY = "abc123"\npython x.py', "openssl rand -base64 32",
    "npx wrangler secret put API_KEY", "echo $PASSWORD", "uv pip install python-secrets token-utils",
]
SCRIPT = [
    'document.querySelector("input[type=password]").value', 'document.querySelector("#password").value = "abc123"',
    'fetch("/api/x?token=abc123&y=1")', '({password: "abc123", user: "a"})', 'localStorage.getItem("token")',
]
#: Everyday lines that can only be denied: a name, a word or a request stands where the secret would.
DENIED = [
    *(("code", text) for text in (
        'api_key = config["openai"]["api_key"]', 'password = config.get("db", {}).get("password")',
        'password = hashlib.sha256(b"x").hexdigest()', 'conn = psycopg.connect(host="h", password=pw, dbname="d")',
        'text = "الرقم السري للبطاقة غير صحيح"', "# password: see the vault\nx = 1", 'كلمة = "x"  # كلمة السر: اسأل المدير')),
    *(("command", text) for text in (
        'curl "https://h.example/w?key=abc123&city=Riyadh"', 'git commit -m "fix: password: trim spaces"', "kubectl get secret prod-db-1",
        'gh api -X PATCH "repos/o/r/issues/1?state=closed"', "docker run -e API_KEY -p 80:80 x")),
    ("expression", 'const password = document.querySelector("#p").value;'),
]
TOOLS = {"code": "python_exec", "command": "shell_exec", "expression": "browser_eval_js"}

#: What the card shows of a line where nothing is hidden, or no more than the secret.
SHOWN = [
    *((text, text) for text in (
        "password = getpass.getpass()", "api_key = load_key()", 'api_key = os.getenv("KEY")', "password = password.strip()",
        'password = "".join(chars)', "secret = secrets.token_hex(32)", "password = Column(String(80))",
        'password = open("/run/secrets/db.txt").read()', "if password == stored:\n    ok()", 'password = input("Name?")',
        'elif not password:\n\tprint("Missing")', 'while not api_key:\n    print("لا مفتاح")', 'print(f"password: {password}")',
        "def login(api_key: str, password: Optional[str] = None):\n    PIN = 17", 'x(f"""password={pw}""")', "x(`?token=${key}`)",
        'cur.execute("SELECT id FROM users WHERE password = %s", (p,))', 'get(f"/w?api_key={key}&city={city}", 1)')),
    ('get("https://h.example/w?api_key=abc123&city=Riyadh&x=1")', 'get("https://h.example/w?****&city=Riyadh&x=1")'),
    ("# https://h.example/w?api_key=abc123&city=Riyadh", "# https://h.example/w?****&city=Riyadh"),
]
#: What could be the secret, or is in a place that only looks like one of these.
HIDDEN = [
    'api_key = load_key("abc123")', "password = b64decode('YWJjMTIz')", "password = str(471100)", "password = key.abc123()",
    "password = load(abc123)", "password = evil.property", 'password = open("abc123").read()', 'password = ask("hunter")',
    'password = input("abc123")', "password = input('hunterhunter')", "password = bytes([104,117,110])", 'password = "$hunter"',
    'x("password={hunter}")', 'x(f"?") + "password={hunter}"', "PIN = 4711", 'x("password=None now")', "x(password=****)", "api_key=****\ufdd07\ufdd0", 'get("https://h.example/w?api_key=abc1&signature=hunter")', 'password = os.getenv("ABC123")', 'print("password: letmein()")', "x = 1  # password = letmein()",
    "password: letmein()", "db(password:\n  letmein)", 'if password:\n    print("abc123")', "if password:\n    abc123",
    'if password:\n    x="abc123"', "if password: letmein", f"Bearer ghp_{LONG_KEY}==", 'password =="abc123"', 'x = {"if password:\n  letmein"}',
    "get('https://h.example/w?password=abc123&key', 'https://h.example/')", "password=****&city=Riyadh",
    'password = login("abc123.txt")', f'password = open("/k/ghp_{LONG_KEY}.txt")', 'get("https://h.example/w?api_key=abc1&x=1","letmein()")', 'run("x&password=****&y=1")',
    'get("https://h.example/w?api_key=abc1&x=sk-' + LONG_KEY + '")', 'run("/w password=****&reboot=1")',
]


@pytest.mark.parametrize(("name", "lines"), [("code", PYTHON), ("command", SHELL), ("expression", SCRIPT)])
def test_everyday_lines_can_be_approved_and_show_no_secret(name, lines):
    for text in lines:
        assert not covered_notes({"tool": TOOLS[name], "args": {name: text}}), text
        masked = text.replace("sshpass -p abc123", "").replace("-u user:abc123", "").replace("--body abc123", "")
        if "aws_secret" not in text and '"#password"' not in text:  # no mask knows these places
            assert "abc123" not in _shown(masked, TOOLS[name], name), text


@pytest.mark.parametrize(("name", "text"), DENIED)
def test_an_everyday_line_with_a_word_hidden_is_deny_only(name, text):
    assert covered_notes({"tool": TOOLS[name], "args": {name: text}}) == DENY_ONLY


@pytest.mark.parametrize(("text", "card"), SHOWN)
def test_what_is_no_secret_is_shown(text, card):
    assert _shown(text, "python_exec", "code") == card and not covered_notes({"tool": "python_exec", "args": {"code": text}})


@pytest.mark.parametrize(("text", "card"), [
    *((text, text) for text in ('mysql --password=$password "shop"', 'PASSWORD="$DB_PASS" ./x', 'curl "https://h.example/w?api_key=${KEY}&city=x"')),
    ("PASSWORD='$hunter' ./x", "**** ./x"), ("echo 'password=${hunter}'", "echo '****"), ("PASSWORD=None ./x", "**** ./x"),
])
def test_a_name_a_shell_reads_is_shown_and_any_other_word_is_not(text, card):
    assert _shown(text) == card
    assert covered_notes({"tool": "shell_exec", "args": {"command": text}}) == ([] if text == card else DENY_ONLY)


@pytest.mark.parametrize("text", HIDDEN)
def test_what_could_be_the_secret_stays_hidden(text):
    shown = _shown(text, "python_exec", "code")
    assert "****" in shown and not any(secret in shown for secret in ("YWJj", "4711", "abc123\")", "letmein()", "hunter", LONG_KEY))
    assert covered_notes({"tool": "python_exec", "args": {"code": text}}) == DENY_ONLY


@pytest.mark.parametrize(("code", "status"), [("password=evil.property", 409), ("password=evil()", 200)])
def test_a_card_that_waited_through_an_update_is_judged_when_it_is_answered(team, monkeypatch, code, status):  # noqa: F811
    """A card asked by an earlier Kazma carries no note: its calls say whether it can be approved."""
    asked, args = home._card, {"code": code}
    monkeypatch.setattr(home, "_card", lambda space, asker, tool: {
        **asked(space, asker, tool), "args": args, "tools": [{"name": tool, "args": args}]})
    with chat_paused(team, tool="python_exec") as world:
        got = _answer(world, team, world.gate)
        assert (got.status_code, got.json().get("reason", "")) == (status, "text_missing" if status == 409 else ""), got.text
        if status == 409:
            assert not world.resumed and _answer(world, team, world.gate, "deny").status_code == 200


async def test_a_waiting_card_with_no_record_is_judged_too(tmp_path, monkeypatch):
    from kazma_core.safety import hitl_gates
    from kazma_ui.hitl_gate_bridge import gate_not_pending

    monkeypatch.setattr(hitl_gates, "_db_path_override", str(tmp_path / "gates.db"))
    for code, answer in (("password=evil.property", "text_missing"), ("password=evil()", "")):
        live = ("g1", _card("python_exec", {"code": code}, "en"))
        assert await gate_not_pending("t1", "g1", live=live, approved=True) == answer
        assert await gate_not_pending("t1", "g1", live=live) == ""


def test_a_workers_draft_shows_its_words_or_is_deny_only():
    from kazma_core.swarm.approval_card import render_arguments

    for words, shown, approve in (("صباح الخير", "text: صباح الخير", True), ("password=abc123 now", "text: **** now", True),
                                  ("password=abc123;reboot", "", False), ("", "", False)):
        args = {"proposal_id": "prop_1:1", **({"text": words} if words else {})}
        assert covered_notes({"tool": "x_post", "args": {"proposal_ref": "prop_1:1", "text": words}}) == ([] if approve else DENY_ONLY)
        card = render_arguments(json.dumps(args), tool="x_post")
        assert card.complete is approve and shown in card.text
        assert covered_notes({"tool": "x_post", "args": json.dumps(args)}) == ([] if approve else DENY_ONLY)
        assert redact_arguments("x_post", args).get("text", "").count("abc123") == 0
    # A chat's card has the saved draft beside the call, and shows it.
    saved = {"proposal_id": "prop_1", "items": [{"id": "prop_1:1", "text": "صباح الخير"}]}
    for proposal, notes in ((saved, []), (None, DENY_ONLY)):
        call = {"name": "x_post", "args": {"proposal_id": "prop_1:1"}, **({"proposal": proposal} if proposal else {})}
        card = {"tool": "x_post", "args": call["args"], "tools": [call]}
        assert covered_notes(card) == notes
        assert _offers_approve(_prompt({**_card("x_post", call["args"], "ar"), "tools": [call]})) is bool(proposal)


@pytest.mark.parametrize("lang", ["en", "ar"])
def test_a_worker_asks_for_a_saved_draft_with_its_words(lang):
    call = {"proposal_id": "prop_1:1", "text": "مرحبا"}
    result = _ask("x_post", call, [], lang)
    assert "text: مرحبا" in result["posted"] and NOTE_TEXT["text_missing"][lang] not in result["posted"]
    assert not result["row"].text_missing() and json.loads(result["swarm"]["arguments"]) == call
    # One that hides more than a secret goes to the Swarm page, which offers Deny alone.
    for call in ({**call, "text": "password=abc123;reboot"}, {"proposal_id": "prop_1:1"}):
        assert SafetyMiddleware()._worker_notes("x_post", json.dumps(call), False, [])[-2:] == DENY_ONLY
