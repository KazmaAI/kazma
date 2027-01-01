"""Code whose card keeps Approve does the same whatever word the card hides: with the hidden word and with another in its
place Python reads the same tree, but for one constant. Over texts built from Python's grammar, with a fixed seed."""

from __future__ import annotations

import ast
import random
import sys
import tokenize
import warnings

import pytest

from kazma_core.security import approval_args
from kazma_core.security.approval_args import covered_notes, redact_arguments

OTHER = "AAAA1111"
SPLIT_F_STRINGS = sys.version_info >= (3, 12)
DENY = [{"code": "text_missing"}, {"code": "hidden_with_key"}]


@pytest.mark.parametrize("text", [
    'x = """a"b"""\nlogin(PIN=evil_mod1)',
    'f = lambda PIN=evil_mod1: 1',
    'x(f"{login(password=evil_mod1)}")',
    "/'/.test(x); login(PIN=evil_mod1)",
    "/* it's */ login(PIN=evil_mod1)",
    "/* it's\n */ login(PIN=evil_mod1)",
    "`it's ${login(PIN=evil_mod1)}`",
    "this.#a; login(PIN=evil_mod1)",
    "x ?token=evil_mod1 : 0",
    'f"{\n a["it\'s"] }"; login(PIN=evil_mod1)',
    'f"{d["}"]}"; login(PIN=evil_mod1)',
    "x = 1 # password: \revil1()",
    "# coding: utf-7\n# password: x+AAo-import+ACA-evil1",
    "# vim: set fileencoding=cp037 :\nPIN = 'abc123'",
    "// don't\nlogin(PIN=evil_mod1)",
    "x = 1# it's\nlogin(PIN=evil_mod1)",
    "'abc\\\n'; login(PIN=evil_mod1)",
    'f"{x:password=abc1{login(PIN=evil_mod1)}}"',
    'x = f"{a} password: abc123 {b}"',
    "x = '''\npassword: abc123\n'''",
    'f"{login(password=\'abc123\')=}"',
    'f"{login(password=\'abc123\') = }"',
    'alias = 1\npassword="abc123"',
    'token="ghp_Abc123Abc123"()',
    'login(password="abc123" ())',
    'print("password: abc123") +',
    'print("https://u:abc123@h") +',
    'x = 1\r# password: abc123',
    'x = 1 # password: abc123\rpass',
    'x = 1\f# password: abc123',
    'x = 1\0# password: abc123',
    'x = """a"b"""\nprint("password=letmein() now")',
    'x = """a"b"""\nprint("password=None now")',
    'x = 1 # password:\nevil_mod1',
    'x = b"""a"b"""\nlogin(PIN=evil_mod1)',
    'f"{{literal}} {login(PIN=evil_mod1)}"',
])
def test_a_card_with_an_uncertain_word_only_offers_deny(text):
    assert covered_notes({"tool": "python_exec", "args": {"code": text}}) == DENY
    assert "****" in redact_arguments("python_exec", {"code": text})["code"]


@pytest.mark.parametrize(("text", "approve"), [
    ('x = """a"b"""\nlogin(PIN="abc123")', True),
    ('print("password: abc123")', True),
    ('x = 1# password: abc123', True),
    ('# -*- coding: utf-8 -*-\nPIN = "abc123"', True),
    ('fetch("/api/x?token=abc123&y=1")', True),
    ('x = f"https://h/{u}/w?token=abc123"', SPLIT_F_STRINGS),
    ('const a = 1; const password = "abc123";', True),
    ('x = f"""{a["b"]}"""\nprint("password=abc123")', True),
    ('url = f"https://h.example/w?api_key={key}&city={city}"', True),
    ('x(f"{login(password=\'abc123\')}")', True),
    ('with open(p, encoding="latin-1") as f: login(password="abc123")', True),
    ('if x:\r\n    password = "abc123"\r\n', True),
    ('x = a / 2; print("password: abc123")', True),
    ('f"{d["}"]}"; print("password: abc123")', SPLIT_F_STRINGS),
    ('x = rb"""password: abc123"""', True),
    ('x = "abc\\\n"; print(r"password: abc123")', True),
    ('print("أهلا", "password: abc123")', True),
    ('x = {"password": "abc123"}', True),
    ('print("password: abc123", "password: abc123")', True),
    ('get("/?token=abc123456789"), print("password: abc123")', True),
    ('x = "a","b","password: abc123"', True),
    ('x = fr"password={key}"', True),
    ('f"password: abc123"', SPLIT_F_STRINGS),
])
def test_literal_words_follow_the_running_python(text, approve):
    args = {"code": text}
    assert covered_notes({"tool": "python_exec", "args": args}) == ([] if approve else DENY)
    shown = redact_arguments("python_exec", args)["code"]
    assert "abc123" not in shown
    if "abc123" not in text:
        assert shown == text
    elif approve and _tree(text) is not None:
        assert one_constant_apart(text, text.replace("abc123", OTHER, 1))


def test_a_whole_f_string_token_is_not_proof_of_literal_text(monkeypatch):
    # Python 3.11 supplies one STRING even where later versions give separate literal parts.
    for text, notes in [('f"password: abc123"', DENY), ('f"password={key}"', [])]:
        token = tokenize.TokenInfo(tokenize.STRING, text, (1, 0), (1, len(text)), text)
        monkeypatch.setattr(tokenize, "generate_tokens", lambda read, item=token: iter([item]))
        assert covered_notes({"tool": "python_exec", "args": {"code": text}}) == notes


def test_an_expression_starts_outside_the_literal_at_the_brace(monkeypatch):
    seen = []

    def record(text, start, end, opened, code):
        seen.append((text[start:end], opened))
        return 0

    monkeypatch.setattr(approval_args, "_plain_value", record)
    assert covered_notes({"tool": "python_exec", "args": {"code": 'f"?token={get()}"'}}) == DENY
    assert ("{get()}", -1) in seen


def test_the_token_must_cover_the_whole_hidden_word(monkeypatch):
    text = 'print("password: abc123")'
    end = text.index("123")
    token = tokenize.TokenInfo(tokenize.STRING, text[6:end], (1, 6), (1, end), text)
    monkeypatch.setattr(tokenize, "generate_tokens", lambda read: iter([token]))
    assert covered_notes({"tool": "python_exec", "args": {"code": text}}) == DENY


@pytest.mark.parametrize("text", ['x = """a"b"""\nPIN = 123', 'login(password=123)', 'PIN = ١٢٣'])
def test_three_digits_stay_visible(text):
    assert redact_arguments("python_exec", {"code": text})["code"] == text
    assert not covered_notes({"tool": "python_exec", "args": {"code": text}})


@pytest.mark.parametrize("text", [
    "pip install secret=evilpkg1", "pip install secret=remove_everything", "pip install 'secret=evilpkg1'",
    "npm install --password=evilpkg1", "unknown export API_KEY=abc123", "rm -rf secret=abc123",
    "password=evilpkg1 ()", "export secret=remove_everything \\\n ()", "env secret=evilpkg1()",
    "rm -f $PIN = 'notes2026'", "rm ($PIN = 'notes2026')", "rm `\n$PIN = 'notes2026'", "PIN=rm; $PIN = 'notes2026'",
    "env='rm -f x'; $env:PIN = 'notes2026'", "cat x?token=notes2026", "echo https://x.example; cat x?token=notes2026",
    'cat "x?token=notes2026"', "cat 'x?a=1&token=notes2026'",
    # cmd gives what follows ``;``, ``^&`` and ``^`` at a line's end to the command before it, a program without a shell
    # every word, and a shell's own variable may have been set in another spelling.
    'del a;$API_KEY = "notes2026"', 'del {$API_KEY = "notes2026"', 'del ^\n$API_KEY = "notes2026"', "rm foo{$API_KEY = 'notes2026'",
    "rm a\n$API_KEY = 'notes2026'", "git add a & $API_KEY = 'notes2026'", "del a;API_KEY=notes2026", "del ^\nAPI_KEY=notes2026",
    "del ^\r\nAPI_KEY=notes2026", "del a^&API_KEY=notes2026", "npm i a;API_KEY=evilpkg1", 'del "x&cd ";API_KEY=notes2026',
    'cmd /c "del a;API_KEY=notes2026"', "cd x & del a;docker login -u x --password notes2026", "mkdir a\ndocker login -u x --password notes2026",
    "cd x && mkdir a \\\ndocker login --password notes2026", "export P\"IN\"=rm; $PIN = 'notes2026'", "cd x\nP\"IN\"=rm\n$PIN = 'notes2026'",
    "cd ${PIN:=rm}; $PIN = 'notes2026'", 'cd "${PIN:=rm}"; $PIN = \'notes2026\'', "$x = Remove-Item a `\n$API_KEY = 'notes2026'",
    "$API_KEY = \\\"notes2026\\\"", "del 'API_KEY: notes2026 x'", 'rm a"API_KEY: "notes2026"', 'rm a"API_KEY: notes2026 b"',
    'echo "{"token": "notes2026"}"', 'curl -d "{"token":"notes2026"}" https://x.example',
    """del '{"token": "notes2026" }'""", """rm a'{"token": "notes2026" }'""", "rm a # API_KEY = notes2026", "Remove-Item a,\n$API_KEY = 'notes2026'", "cd x\\\n$API_KEY = 'notes2026'",
])
def test_only_a_setting_or_a_known_option_carries_a_key(text):
    assert covered_notes({"tool": "shell_exec", "args": {"command": text}}) == DENY


@pytest.mark.parametrize("text", [
    "cd app\n$password = 'Xy12Zz34Qq56'", "curl 'https://x.example/a?page=2&token=a1b2c3d4e5f6a7b8'",
    "$env:A = 'b'; $env:API_KEY = 'notes2026'; npm start", "Set-Location C:\\app; $env:API_KEY = 'notes2026'; ls .env",
    'Write-Host "start"\n\n$env:API_KEY = \'notes2026\'\nnpm start', "$token = 'notes2026'; Invoke-RestMethod https://x.example/token",
    """curl -X POST 'https://x.example/a?b=1&c=2' \\\n  -d '{"user": "me", "password": "notes2026", "a": 1}'""",
    """curl -d "{'token': 'notes2026'}" https://x.example""", 'curl -d "{\\"token\\": \\"notes2026\\"}" https://x.example',
    """echo '{"token": "notes2026"}' > config.json""", """node a.js '{"token":"notes2026"}'""", 'curl --header="X-Api-Key: notes2026" x.example',
    "API_KEY=notes2026 python run.py", "curl -H 'X-Api-Key: notes2026' -H \"Authorization: Bearer notes2026abcdefgh\" https://x.example", "cd app; API_KEY=notes2026 npm start", 'cd "my app"; export A=b; API_KEY=notes2026 npm start',
    "npm ci && API_KEY=notes2026 npm start", "npm ci\r\nAPI_KEY=notes2026 npm start",
    "docker build -t x . && docker login -u me --password notes2026 && docker push x", "cd app\ndocker login -u me --password notes2026",
    f"curl 'https://x.example/{'a/' * 120}x?token=a1b2c3d4e5f6a7b8'",
])
def test_a_variable_or_an_address_of_its_own_keeps_approve(text):
    assert not covered_notes({"tool": "shell_exec", "args": {"command": text}})


@pytest.mark.parametrize("tool,field", [
    ("file_write", "content"), ("file_append", "content"), ("file_apply_patch", "new_string"),
    ("file_apply_patch_set", "patch"),
])
def test_a_hidden_name_in_written_text_cannot_make_a_call(tool, field):
    for text in ("password=remove_everything()", "secret=evilpkg1 ()", "pip install secret=evilpkg1",
                 'token="ghp_Abc123Abc123"()', 'password="evilpkg1"()'):
        item = {"path": "a.py", field: text}
        args = {"patches": [item]} if tool == "file_apply_patch_set" else item
        assert "****" in str(redact_arguments(tool, args))
        assert covered_notes({"tool": tool, "args": args}) == DENY


LABELS = ("password", "db_password", "api_key", "token", "client_secret", "PIN", "reboot_token", "secret_name", "كلمة_السر")
WORDS = (*("abc123", "4f9a8b7c6d5e4f3a2b1c", "Zx9" * 7) * 8, "482913", "reboot", "DELETE", "evil_command_to_run", "x1)", "a1'", 'a1"',
         "f(1)", "a1.b", "$x1", "a1,b2", "a1;b2", "a1\\", "{a1}", "x1#", "a1 b2", "**k1", "a1[0]", "a1:b2", "x1=y1")


class Texts:
    """Statements of a small Python grammar. ``§`` stands for the word a card may hide."""

    def __init__(self, seed: int) -> None:
        self.rng = random.Random(seed)

    def one(self, *ways):
        return self.rng.choice(ways)

    def string(self) -> str:
        quote, label = self.one('"', "'", '"""'), self.rng.choice(LABELS)
        inner = self.one("§", f"{label}=§", f"{label}: §", f"Authorization: Bearer §", f"https://h.example/w?{label}=§", f"{label}=§&page=2",
                         f"curl -H 'X-Key: §' h", f"psql://u:§@h/db", f"run {label}=§ now", f"SELECT 1 WHERE {label}='§'", "plain", "")
        return f"{self.one('', '', 'f', 'r', 'b', 'rb')}{quote}{inner}{quote}"

    def expression(self, depth: int = 0) -> str:
        if depth > 2:
            return self.one("§", "x", "1", "None", self.string())
        inner, label = self.expression(depth + 1), self.rng.choice(LABELS)
        return self.one(self.string(), self.string(), "§", f"run({inner})", f"run({label}={inner})", f"obj.{label}", f"cfg['{label}']",
                        f"{{'{label}': {inner}}}", f"[{inner}, {self.string()}]", f"({inner})", f"{inner} + {self.string()}", f"{label} == {inner}",
                        f"lambda {label}={inner}: 1", f'f"{{run({label}={inner})}}"', f"t'{{x}} {label}=§'", f"x / {inner}",
                        f"run({inner}).{label}", f"({label} := {inner})", f"dict({label}={inner}, x=1)")

    def statement(self, depth: int = 0) -> str:
        value, label = self.expression(), self.rng.choice(LABELS)
        simple = (f"{label} = {value}", f"{label}={value}", f"self.{label} = {value}", f"cfg['{label}'] = {value}", f"{label}: str = {value}",
                  f"run({value})", f"x = 1  # {label}: §", f"# {label}=§", f"# {label}=§; run()", f"return_{label} = {value}", f"assert {label} == {value}",
                  f"del {label}", f"{label} = (\n    {value}\n)", f"{label} = \\\n    {value}", f"run(\n    {label}={value},\n)")
        if depth > 1 or self.rng.random() < 0.7:
            return self.rng.choice(simple)
        body = "\n".join("    " + line for line in self.statement(depth + 1).split("\n"))
        return self.one(f"if {label}:\n{body}", f"if not {label}:\n{body}", f"def f({label}={value}):\n{body}", f"while {value}:\n{body}",
                        f"with run({label}={value}):\n{body}", f"try:\n{body}\nexcept E:\n{body}", f"class C:\n{body}")

    def text(self) -> str:
        prefix = self.one("", 'x = """a"b"""\n', "x = 1# it's\n", "'abc\\\n'\n", 'f"{d["}"]}"\n', 'f"{{braces}} {x}"\n')
        return prefix + "\n".join(self.statement() for _ in range(self.rng.randint(1, 3)))


def _tree(text: str) -> ast.Module | None:
    try:
        with warnings.catch_warnings():
            warnings.simplefilter("ignore", SyntaxWarning)
            warnings.simplefilter("ignore", DeprecationWarning)
            return ast.parse(text)
    except (SyntaxError, ValueError):
        return None


def one_constant_apart(text: str, other: str) -> bool:
    """Whether both read as the same tree, but for the value of at most one constant."""
    left, right = _tree(text), _tree(other)
    if left is None or right is None:
        return False
    # Normalize at most one string or bytes value. Compare every field, including lists and child positions.
    for one, two in zip(ast.walk(left), ast.walk(right)):
        if isinstance(one, ast.Constant) and isinstance(two, ast.Constant) and one.value != two.value:
            if isinstance(one.value, (str, bytes)) and type(one.value) is type(two.value):
                two.value = one.value
            break
    return ast.dump(left) == ast.dump(right)


def _judged(seed: int, count: int) -> tuple[int, list[str]]:
    """How many texts kept Approve with a part hidden, and those where the hidden word decides more than a constant."""
    texts, approved, failed = Texts(seed), 0, []
    for _ in range(count):
        pieces = texts.text().split("§")
        words = [texts.rng.choice(WORDS) for _ in pieces[1:]]
        text = pieces[0] + "".join(word + piece for word, piece in zip(words, pieces[1:]))
        args = {"code": text}
        if _tree(text) is None or covered_notes({"tool": "python_exec", "args": args}):
            continue
        shown = redact_arguments("python_exec", args)["code"]
        if "****" not in shown:
            continue
        for at, word in enumerate(words):
            other = pieces[0] + "".join((OTHER if i == at else w) + piece for i, (w, piece) in enumerate(zip(words, pieces[1:])))
            # Some words are masked by their shape alone, so the replacement may be visible.
            if word not in shown or redact_arguments("python_exec", {"code": other})["code"] == shown:
                approved += 1
                if not one_constant_apart(text, other):
                    failed.append(text)
    return approved, failed


def test_an_approved_card_s_hidden_word_is_one_constant():
    approved, failed = _judged(seed=27, count=12_000)
    assert approved >= 500 and not failed, failed[:3]


@pytest.mark.parametrize(("text", "other", "same"), [
    ("x = 'abc123'", f"x = '{OTHER}'", True), ("x = 1  # abc123", f"x = 1  # {OTHER}", True), ("x = reboot", f"x = {OTHER}", False),
    ("f(a='abc1', b='abc1')", f"f(a='{OTHER}', b='{OTHER}')", False), ("x = 'a1'.y", f"x = '{OTHER}'", False),
    ("f(a=1)", "f(b=1)", False), ("import a", "import b", False), ("global a", "global b", False),
    ("x = b'abc1'", f"x = b'{OTHER}'", True), ("x = 'abc1'", "x =", False),
])
def test_the_comparison_finds_a_word_that_is_more(text, other, same):
    assert one_constant_apart(text, other) is same


def test_a_rule_that_lets_any_word_through_is_found(monkeypatch):
    monkeypatch.setattr(approval_args, "_plain_value", lambda text, start, end, opened, code: end)
    assert _judged(seed=27, count=600)[1]
