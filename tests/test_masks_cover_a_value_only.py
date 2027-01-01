"""On an approval card a mask in a command or code covers a plain value, and what follows the value stays readable."""

from __future__ import annotations

import pytest

from kazma_core.security.approval_args import redact_arguments

LONG_KEY = "Zx9" * 9
SECRETS = (LONG_KEY, "abc123", "s3cret", "ABC123")

#: Everyday commands with a plain secret, and how the card shows each.
PLAIN = [
    (f'curl -H "Authorization: Bearer {LONG_KEY}" https://api.example.com/v1',
     'curl -H "Authorization: Bearer ****" https://api.example.com/v1'),
    ('curl -H "X-Api-Key:abc123" -H "Authorization: Bearer abcdefghijklmnopqrstuvwxyzabcd" https://api.example.com/v1',
     'curl -H "X-****" -H "Authorization: Bearer ****" https://api.example.com/v1'),
    ('curl "https://api.example.com/w?city=Riyadh&key=abc123"', 'curl "https://api.example.com/w?city=Riyadh&key=****"'),
    ("API_KEY=abc123 python x.py", "**** python x.py"),
    ("echo it\\'s; API_KEY=abc123; python تقرير.py", "echo it\\'s; ****; python تقرير.py"),
    ("export API_KEY=$OPENAI_KEY && python x.py", "export **** && python x.py"),
    ("docker login -u me --password abc-123 registry.example.com", "docker login -u me --**** registry.example.com"),
    (f"docker login -u me -p sk-{LONG_KEY} registry.example.com", "docker login -u me -p **** registry.example.com"),
    (f"BOT_TOKEN=1234567:{LONG_KEY}abc python x.py", "BOT_TOKEN=**** python x.py"),
    (f'curl -H "X-Token: sk-{LONG_KEY}" https://x.example', 'curl -H "X-Token: ****" https://x.example'),
    ("git clone https://x-access-token:s3cret@github.com/a/b.git", "git clone https://x-access-token:****@github.com/a/b.git"),
    (f"git clone https://ghp_{LONG_KEY}@github.com/a/b.git", "git clone https://****@github.com/a/b.git"),
    (f"export GITHUB_TOKEN='ghp_{LONG_KEY}'; make", "export GITHUB_TOKEN='****'; make"),
    ('$password = "abc123"; mysql --password=$password shop', '$****; mysql --**** shop'),
    ("""psql -c "ALTER USER k WITH PASSWORD 'abc123';\"""", 'psql -c "ALTER USER k WITH ****;"'),
    ("psql postgresql://k:secret@localhost/k -c 'select 1'", "psql postgresql://k:****@localhost/k -c 'select 1'"),
    ("""curl -d '{"user": "a", "password": "abc123"}' https://x.example""",
     """curl -d '{"user": "a", ****}' https://x.example"""),
    ('echo "كلمة المرور: abc123" > ملاحظة.txt', 'echo "****" > ملاحظة.txt'),
    ('echo "password=abc123" ; rm -rf build ; echo "تم"', 'echo "****" ; rm -rf build ; echo "تم"'),
    ("# don't print it\nAPI_KEY=abc123; run '{\"password\": \"abc123\"}'", "# don't print it\n****; run '{****}'"),
    (r"""curl -d "{\"password\": \"abc123\"}" https://x.example""", r"""curl -d "{\****}" https://x.example"""),
    ("echo it\\'s; JWT_SECRET=abc123/Zx9+Zx9= python x.py", "echo it\\'s; JWT_**** python x.py"),
    ("grep -rn 'password=' src", "grep -rn '****' src"),
]

#: The same in Python.
PLAIN_CODE = [
    ('password = "abc123"\nprint("تم")', '****\nprint("تم")'),
    ('client = OpenAI(api_key="abc123")\nprint(client)', "client = OpenAI(****)\nprint(client)"),
    (f'token = "ghp_{LONG_KEY}"', 'token = "****"'),
    ('conn = connect(user="a", password="abc123", host="db")', 'conn = connect(user="a", ****, host="db")'),
    ('headers = {"Authorization": "Bearer abc123"}', "headers = {****}"),
    ('headers = {"Authorization": "Bearer " + token}', "headers = {**** + token}"),
    ('api_key = os.getenv("OPENAI_API_KEY")\nprint("مرحبا")', 'api_key = os.getenv("OPENAI_API_KEY")\nprint("مرحبا")'),
    ('run(api_key=os.environ["OPENAI_API_KEY"])', 'run(api_key=os.environ["OPENAI_API_KEY"])'),
    ('print(f"password: {password}")', 'print(f"****")'),
    ('if not password:\n    raise ValueError("لا كلمة سر")', 'if not password:\n    raise ValueError("لا كلمة سر")'),
    ("def login(api_key: str, password: Optional[str] = None):\n    PIN = 17", "def login(****, **** = None):\n    ****"),
    ('url = f"https://api.example.com/w?api_key={key}"', 'url = f"https://api.example.com/w?****"'),
    ("# password: see the vault\nx = 1", "# **** the vault\nx = 1"),
    ('cur.execute("SELECT id FROM users WHERE password = %s", (p,))', 'cur.execute("SELECT id FROM users WHERE ****", (p,))'),
    ('x = """ password:"""; launch(); y = """ """', 'x = """ ****"""; launch(); y = """ """'),
]


def _shown(text: str, tool: str = "shell_exec", name: str = "command") -> str:
    return redact_arguments(tool, {name: text})[name]


@pytest.mark.parametrize(("name", "text", "card"), [("command", *case) for case in PLAIN] + [("code", *case) for case in PLAIN_CODE])
def test_a_plain_secret_is_masked_and_the_rest_is_readable(name, text, card):
    tool = {"command": "shell_exec", "code": "python_exec"}[name]
    assert _shown(text, tool, name) == card == _shown(card, tool, name), "masked once, and the same when masked again"
    assert redact_arguments("mcp__srv__run", {"steps": [{name: text}]}) == {"steps": [{name: card}]}


def test_a_text_shown_by_its_name_adds_nothing_to_what_is_masked_elsewhere():
    for text in ('الرقم السري abc123api_key = os.environ["X_TOKEN"]', "كلمة السر s3cret secret:\n  pass", "\ufdd00\ufdd0 secret:\n  pass",
                 """os.getenv("كلمة المرور\\": \\"}=1'3Y,\n'$password=" [abc123"9b84Yca5X=<@b"""):
        assert not any(secret in _shown(text) for secret in SECRETS)
