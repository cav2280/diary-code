"""Safety: own loopback test cluster only. No production secrets or data required."""

import hmac, os, sys, re, time, json, secrets, hashlib, logging, threading, contextlib
from pathlib import Path
from datetime import datetime, timedelta
from unittest.mock import patch
import psycopg2, requests
from psycopg2.extras import Json
from bs4 import BeautifulSoup
from werkzeug.serving import make_server
from io import StringIO

socket = sys.argv[1]
assert (
    re.fullmatch("/tmp/pds-tests[.][A-Za-z0-9]{8}", socket)
    and os.stat(socket).st_uid == os.getuid()
)
assert Path(socket, "cluster", "postmaster.pid").exists()
for key in ("RENDER", "PDS_REQUIRE_POSTGRES", "DATABASE_URL", "PDS_OWNER_CODE"):
    assert key not in os.environ
port = int(os.environ["TEST_PORT"])
assert (
    int(Path(socket, "cluster", "postmaster.pid").read_text().splitlines()[3]) == port
)
os.environ["DATABASE_URL"] = f"postgresql://diary@127.0.0.1:{port}/pds_test"
os.environ["PDS_OWNER_CODE"] = owner_key = secrets.token_urlsafe(32)
pw = secrets.token_urlsafe(24)
secrets_seen = [owner_key, pw]
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
# Only restore into the private disposable database created by run.sh.
with psycopg2.connect(
    host="127.0.0.1", port=port, dbname="pds_test", user="diary"
) as connection:
    with connection.cursor() as cur:
        cur.execute("SHOW server_version")
        version = cur.fetchone()[0]
        cur.execute(Path("tests/legacy.sql").read_text())
        if len(sys.argv) > 2:
            seed = json.loads(Path(sys.argv[2]).read_bytes())
        else:
            seed = {
                "plan": [
                    dict(
                        id=1,
                        title="old",
                        minutes=20,
                        criterion="done",
                        start="2026-01-01",
                        end="2026-01-02",
                        priority="높음",
                        improvement="",
                        previous=None,
                    )
                ],
                "task": [],
                "version": [],
                "log": [],
            }
        for table in ("plan", "task", "log", "version"):
            cur.execute(
                f"INSERT INTO {table} SELECT * FROM json_populate_recordset(NULL::{table},%s)",
                (Json(seed[table]),),
            )
            cur.execute(
                f"SELECT setval('{table}_id_seq',coalesce(max(id),0)+1,false) FROM {table}"
            )
from app import app
import app as diary
import observe
from models import Account, LoginSession, Task, Plan, Study, Entry, migrate, db, SEOUL
import auth
from importlib.metadata import version as ver

gold = {}
with app.app_context():
    migrate()
    assert Account.query.count() == 1
    assert Account.query.first().pw_hash is None
    assert Plan.query.count() == len(seed["plan"])
    gold["versions"] = {
        k: ver(k)
        for k in (
            "Flask",
            "Flask-SQLAlchemy",
            "SQLAlchemy",
            "argon2-cffi",
            "psycopg2-binary",
        )
    }
    gold["postgres"] = version
    gold["legacy"] = {k: len(v) for k, v in seed.items()}
audit = StringIO()
logging.getLogger().addHandler(logging.StreamHandler(audit))
logging.getLogger("werkzeug").setLevel(logging.INFO)
server = make_server("127.0.0.1", 0, app, threaded=True)
threading.Thread(target=server.serve_forever, daemon=True).start()
root = "http://127.0.0.1:" + str(server.server_port)
records = []
clients = {}
tokens = {}


def new_client(who):
    s = requests.Session()
    s.trust_env = False
    clients[who] = s
    return s


def call(who, method, path, code, body=None, headers=None, csrf=True, save=False):
    sess = clients[who]
    data = dict(body or {})
    if method == "POST" and csrf:
        data["_csrf"] = tokens[who]
    r = sess.request(
        method,
        root + path,
        data=data,
        headers=headers or {},
        allow_redirects=False,
        timeout=12,
    )
    assert r.status_code == code, (who, method, path, r.status_code, code)
    assert "no-store" in r.headers["Cache-Control"]
    assert r.headers["Referrer-Policy"] == "same-origin"
    assert not any(s in r.text or s in str(r.headers) for s in (owner_key, pw))
    html = (
        BeautifulSoup(r.content, "html.parser", from_encoding="utf-8")
        if "text/html" in r.headers["Content-Type"]
        else None
    )
    if html:
        if elm := html.select_one("input[name=_csrf]"):
            tokens[who] = elm["value"]
            secrets_seen.append(elm["value"])
        assert all(
            f.select_one("input[name=_csrf]") for f in html.select("form[method=post]")
        )
    if save:
        safe = {
            k: ("***" if k in ["password", "confirm", "_csrf", "code"] else v)
            for k, v in data.items()
        }
        reply = r.headers.get("Location", "")
        if not reply and html:
            reply = (
                html.select_one(".issue")
                or html.select_one("h1")
                or html.select_one("title")
            ).get_text(strip=True)
        if "application/json" in r.headers["Content-Type"]:
            reply = (
                json.dumps(r.json(), ensure_ascii=False)
                if "/api/plans" in path or "/tasks/" in path
                else "내 기록 JSON"
            )
        records.append(
            dict(
                client=who,
                method=method,
                path=path,
                body=safe,
                headers=headers or {},
                code=code,
                response=reply,
            )
        )
    return r


def get(w, p, status=200, **kw):
    return call(w, "GET", p, status, **kw)


def post(w, p, d=None, status=303, **kw):
    return call(w, "POST", p, status, d, **kw)


def create(w, name, legacy=False):
    new_client(w)
    route = "/activate" if legacy else "/register"
    get(w, route)
    fields = dict(username=name, password=pw, confirm=pw)
    if legacy:
        fields["code"] = secrets.token_urlsafe(32)
        post(w, route, fields, 403, save=True)
        fields["code"] = owner_key
    post(w, route, fields, save=True)
    post(w, route, fields, 403 if legacy else 409, save=True)
    get(w, "/login")
    login(w, name)


def login(w, name):
    r = post(w, "/login", dict(username=name, password=pw), save=True)
    assert (
        "HttpOnly" in r.headers["Set-Cookie"]
        and "SameSite=Lax" in r.headers["Set-Cookie"]
    )
    secrets_seen.append(clients[w].cookies["pds_sid"])
    get(w, "/")


def exp(w):
    return get(w, "/export").json()


new_client("anon")
assert get("anon", "/", 302, save=True).headers["Location"] == "/login"
get("anon", "/login", save=True)
for path in ("/export", "/tasks/1", "/api/plans", "/observe/report"):
    get("anon", path, 401, save=True)
get("anon", "/?plan=1", 302, save=True)
get("anon", "/observe", 302, save=True)
post("anon", "/plan", {}, 401, csrf=False, save=True)
create("A", "alpha07")
assert not exp("A")["plan"]
get("A", "/?plan=1", 404, save=True)
create("B", "beta07")
create("owner", "owner07", True)
saved = exp("owner")
for k, rows in seed.items():
    original = sorted(rows, key=lambda row: row["id"])
    assert [
        {key: r[key] for key in o} for o, r in zip(original, saved[k], strict=True)
    ] == original
assert saved["account"]["legacy"] is True
print(
    "PASS reserved data, one-use activation, exact record preservation",
    gold["legacy"],
    flush=True,
)
with app.app_context():
    hashes = [
        Account.query.filter_by(username=u).one().pw_hash for u in ("alpha07", "beta07")
    ]
    assert all(x.startswith("$argon2id$") and pw not in x for x in hashes)
    assert hashes[0].split("$")[4] != hashes[1].split("$")[4] and hashes[0] != hashes[1]
    gold["masked_hashes"] = [
        "$".join(h.split("$")[:4])
        + "$"
        + h.split("$")[4][:5]
        + "…$"
        + h.split("$")[5][:5]
        + "…"
        for h in hashes
    ]
    secrets_seen.extend(hashes)
    assert db.session.get(LoginSession, auth.digest(clients["A"].cookies["pds_sid"]))
    assert not db.session.get(LoginSession, clients["A"].cookies["pds_sid"])
bad = secrets.token_urlsafe(25)
secrets_seen.append(bad)
errors = [
    post("anon", "/login", dict(username=n, password=bad), 401, save=True)
    for n in ("alpha07", "nobody07")
]
assert errors[0].content == errors[1].content
gold["same_error"] = True
print("PASS duplicate, masked hashes, random salt, generic errors")


def plan_form(w):
    return dict(
        title=w + "-plan",
        priority="높음",
        criterion="test",
        start="2026-12-01",
        end="2026-12-30",
        minutes="60",
    )


def task_form(w):
    return dict(
        title=w + "-task", priority="높음", tags="diary", due="2026-12-25", minutes="20"
    )


def log_form():
    return dict(start="2026-12-18T09:00", end="2026-12-18T09:23", blocker="test")


def counts(obj):
    return {k: len(obj[k]) for k in ["plan", "task", "log", "version"]}


ids = {}
for w in ("A", "B"):
    post(w, "/plan", plan_form(w), 302, save=True)
    x = exp(w)
    pid = x["plan"][0]["id"]
    post(w, f"/task/{pid}", task_form(w), 302, save=True)
    tid = exp(w)["task"][0]["id"]
    post(w, f"/log/{tid}", log_form(), 302, save=True)
    post(w, "/plan", dict(plan_form(w), id=pid), 302, save=True)
    post(w, f"/review/{pid}", dict(improvement=w + "-review"), 302)
    ids[w] = dict(plan=pid, task=tid, account=x["account"]["id"])
    assert all(x not in json.dumps(exp(w)) for x in secrets_seen)
    get(w, "/observe")
gold["ids"] = ids
gold["isolation"] = {}
for w, other in (("A", "B"), ("B", "A")):
    a, b = ids[w], ids[other]
    op, ot, uid = b["plan"], b["task"], b["account"]
    pid, tid = a["plan"], a["task"]
    get(w, f"/tasks/{tid}", save=True)
    post(
        w,
        f"/task/{pid}",
        dict(task_form(w), id=tid, title=w + "-edited"),
        302,
        save=True,
    )
    assert exp(w)["task"][0]["title"] == w + "-edited"
    before = exp(other)
    own = exp(w)
    get(w, f"/tasks/{ot}", 404, save=True)
    get(w, f"/plans/{op}", 404, save=True)
    get(w, f"/?plan={op}", 404, save=True)
    post(w, f"/task/{op}", dict(task_form(w), id=ot), 404, save=True)
    post(w, f"/task/{pid}", dict(task_form(w), id=ot), 404, save=True)
    post(w, f"/state/{ot}/delete", {}, 404, save=True)
    post(w, f"/state/{ot}/done", {}, 404, save=True)
    post(w, f"/log/{ot}", log_form(), 404, save=True)
    post(w, f"/review/{op}", dict(improvement="cross"), 404, save=True)
    post(w, f"/task/{op}", task_form(w), 404, save=True)
    post(w, "/plan", dict(plan_form(w), id=op), 404, save=True)
    post(w, "/plan", dict(plan_form(w), previous=op), 404, save=True)
    for r in [
        get(w, "/api/plans", save=True),
        get(w, f"/api/plans?user_id={uid}", save=True),
        get(w, "/api/plans", headers={"X-User-Id": str(uid)}, save=True),
        post(w, "/api/plans", {"user_id": uid}, 200, save=True),
    ]:
        assert r.json() == [{"id": pid, "title": w + "-plan"}]
    assert other + "-plan" not in get(w, "/").text
    assert other + "-plan" not in get(w, "/export").text
    assert exp(other) == before and exp(w) == own and exp("owner") == saved
    gold["isolation"][w] = {
        "target": other,
        "before": counts(before),
        "after": counts(exp(other)),
        "unchanged": True,
    }
    post(w, f"/state/{tid}/delete", {}, 403, csrf=False, save=True)
    post(
        w,
        f"/state/{tid}/delete",
        {},
        403,
        headers={"Origin": "https://invalid.example"},
        save=True,
    )
    assert exp(w) == own
print("PASS both directions, lists, owner spoofing, CSRF, unchanged row values")
for w in ("A", "B"):
    tid = ids[w]["task"]
    post(w, f"/state/{tid}/delete", {}, 302, save=True)
    get(w, f"/tasks/{tid}", 404, save=True)
    assert exp(w)["task"][0]["deleted"]
old = clients["B"].cookies["pds_sid"]
get("B", "/export", save=True)
post("B", "/logout", save=True)
assert "pds_sid" not in clients["B"].cookies
replay = new_client("B-replay")
replay.cookies.set("pds_sid", old)
get("B-replay", "/export", 401, save=True)
get("B-replay", "/", 302, save=True)
with app.app_context():
    assert not db.session.get(LoginSession, auth.digest(old))
get("B", "/login")
login("B", "beta07")
assert clients["B"].cookies["pds_sid"] != old
with app.app_context():
    db.session.get(
        LoginSession, auth.digest(clients["B"].cookies["pds_sid"])
    ).expires = 1
    db.session.commit()
get("B", "/export", 401, save=True)
get("B", "/login")
login("B", "beta07")
print("PASS session replay denied, rotation, expiry")


# Controlled times exist only in this process and never in HTTP input.
def body_for(d, idx, **extra):
    return dict(
        dict(
            action="close",
            day=idx,
            date=d.date().isoformat(),
            metric=observe.METRIC,
            question=observe.QUESTION,
            limit=5,
            note="isolated",
            checked="yes",
        ),
        **extra,
    )


def clock(d):
    stack = contextlib.ExitStack()
    stack.enter_context(patch.object(observe, "now", return_value=d))
    stack.enter_context(patch.object(diary, "now", return_value=d))
    return stack


first = datetime(2026, 12, 11, 20, 0, tzinfo=SEOUL)
pid = ids["A"]["plan"]
values = [2, 1, 0, 3, 2]
for i, count in enumerate(values, 1):
    d = first + timedelta(days=i - 1)
    with clock(d):
        get("A", "/observe")
        if i == 1:
            post("A", "/observe", body_for(d, 1, date="2000-01-01"), 409)
            post("A", "/observe", body_for(d, 1, action="change"), 409)
        if i == 3:
            post("A", "/observe", body_for(d, 3), 409)
            post(
                "A",
                "/observe",
                body_for(d, 3, action="change", reason="test", limit=5),
                400,
            )
        if i == 3:
            with clock(d - timedelta(hours=22)):
                change = body_for(
                    d - timedelta(hours=22),
                    2,
                    action="change",
                    reason="Change only the cap",
                    limit=3,
                )
                post("A", "/observe", change)
                post("A", "/observe", change, 409)
        for n in range(count):
            post(
                "A",
                f"/task/{pid}",
                dict(task_form("A"), title="day" + str(i) + "task" + str(n)),
                302,
            )
            task_id = exp("A")["task"][-1]["id"]
            post("A", f"/state/{task_id}/done", status=302)
            post("A", f"/state/{task_id}/done", status=302)
        post(
            "A",
            "/observe",
            body_for(d, i, value=999, unit="fake", user_id=ids["B"]["account"]),
        )
        post("A", "/observe", body_for(d, i), 409)
        obs = exp("A")["observation"]
        assert [row["value"] for row in obs["entries"]] == values[:i]
        assert obs["study"]["unit"] == "건" and obs["study"]["metric"] == observe.METRIC
        assert not exp("B")["observation"]["entries"]
        assert not exp("owner")["observation"]["entries"]
        if i == 1:
            post("A", f"/state/{task_id}/undo", status=302)
            assert exp("A")["observation"]["entries"][0]["value"] == 2
        page = get("A", "/observe").text
        report = get("A", "/observe/report").text
assert "1.60건" in page and "1.67건" in page and "8건" in page
assert "1.60건" in report and "1.67건" in report and "8건" in report
assert [x["average"] for x in obs["totals"]] == ["1.60", "1.50", "1.67"]
assert [x["total"] for x in obs["totals"]] == [8, 3, 5]
assert [x["limit_count"] for x in obs["entries"]] == [5, 5, 3, 3, 3]
change = obs["study"]["change"]
assert obs["entries"][1]["closed_at"] < change["when"] < obs["entries"][2]["closed_at"]
assert [x["entry_id"] for x in change["based_on"]] == [
    x["id"] for x in obs["entries"][:2]
]
with clock(first + timedelta(days=5)):
    post("A", "/observe", body_for(first + timedelta(days=5), 6), 409)
gold["simulation"] = {"fixture_only": True, "values": values, "summary": obs["totals"]}
print(
    "PASS five KST dates (synthetic), no duplicate, 1 rule change only, before/after and total verified"
)
xss = "<script>alert(7)</script>"
post("A", f"/task/{pid}", dict(task_form("A"), title=xss), 302)
html = get("A", "/")
assert (
    xss not in html.text
    and "&lt;script&gt;" in html.text
    and "script-src 'none'" in html.headers["Content-Security-Policy"]
)
before = exp("B")
get("A", "/account")
post("A", "/account/delete", dict(password=bad, confirmation="삭제"), 403)
post("A", "/account/delete", dict(password=pw, confirmation="삭제"))
get("A", "/export", 401)
with app.app_context():
    assert not db.session.get(Account, ids["A"]["account"])
    assert not db.session.get(Study, ids["A"]["account"])
    assert not db.session.get(Plan, ids["A"]["plan"])
    assert not db.session.get(Task, ids["A"]["task"])
    assert (
        Entry.query.count() == 0
        and not LoginSession.query.filter_by(account_id=ids["A"]["account"]).count()
    )
assert exp("B") == before and exp("owner") == saved
print(
    "PASS escaped input, scoped deletion, other accounts and all original records unchanged"
)
with patch.dict(app.config, HTTPS_ONLY=True):
    c = app.test_client()
    r = c.get("/login", base_url="https://localhost")
    token = BeautifulSoup(r.data, "html.parser", from_encoding="utf8").select_one(
        "input[name=_csrf]"
    )["value"]
    for source, expected in (("null", 403), ("https://localhost", 303)):
        r = c.post(
            "/login",
            data=dict(username="beta07", password=pw, _csrf=token),
            base_url="https://localhost",
            headers={"Origin": source, "Sec-Fetch-Site": "same-origin"},
        )
        assert r.status_code == expected
    assert r.status_code == 303
    hdr = next(x for x in r.headers.getlist("Set-Cookie") if "__Host-pds_sid=" in x)
    assert all(
        k in hdr
        for k in ("Secure", "HttpOnly", "SameSite=Lax", "Path=/", "Max-Age=43200")
    )
    assert c.get("/export", base_url="https://localhost").status_code == 200
server.shutdown()
gold["records"] = records
gold["audit_lines"] = len(audit.getvalue().splitlines())
assert "POST /login" in audit.getvalue()
assert all(
    s not in audit.getvalue() + json.dumps(gold, ensure_ascii=False)
    for s in secrets_seen
)
print(
    "PASS secure cookie, no plain password, secret or session in HTTP logs or test record"
)
if len(sys.argv) > 3:
    Path(sys.argv[3]).write_text(json.dumps(gold, ensure_ascii=False, indent=2))
