"""Opaque, revocable sessions. No account identity is accepted from the client."""

import hashlib, hmac, os, re, secrets, time
from collections import deque
from threading import Lock
from urllib.parse import urlsplit
from flask import (
    Blueprint,
    abort,
    current_app,
    g,
    request,
    render_template,
    redirect,
    url_for,
)
from sqlalchemy.exc import IntegrityError
from argon2 import PasswordHasher, Type
from argon2.exceptions import VerificationError, InvalidHashError
from models import db, now, Account, LoginSession, Plan, Task, Version, Log, mine

auth = Blueprint("auth", __name__)
hasher = PasswordHasher(time_cost=3, memory_cost=32768, parallelism=1, type=Type.ID)
dummy = hasher.hash(secrets.token_urlsafe(32))
LIFETIME = 12 * 60 * 60
ATTEMPTS = deque(maxlen=400)
mutex = Lock()
LOGIN_ERROR = "아이디 또는 비밀번호가 올바르지 않습니다."


def digest(raw):
    return hashlib.sha256(raw.encode()).hexdigest()


def cookie_name(name):
    return ("__Host-" if current_app.config["HTTPS_ONLY"] else "") + "pds_" + name


def cookie(response, name, value, age):
    response.set_cookie(
        cookie_name(name),
        value,
        max_age=age,
        path="/",
        secure=current_app.config["HTTPS_ONLY"],
        httponly=True,
        samesite="Lax",
    )


def raw_cookie(name):
    raw = request.cookies.get(cookie_name(name), "")
    return raw if re.fullmatch("[A-Za-z0-9_-]{43}", raw) else ""


def csrf(raw):
    return hmac.new(raw.encode(), b"pds-post-v1", "sha256").hexdigest()


def constant(a, b):
    return bool(a and b) and secrets.compare_digest(a.encode(), b.encode())


def throttle():
    # One Gunicorn process. Limit aggregate work as well as attempts against one name.
    stamp = time.monotonic()
    identity = digest(request.form.get("username", "").strip().lower())
    with mutex:
        while ATTEMPTS and ATTEMPTS[0][0] <= stamp - 60:
            ATTEMPTS.popleft()
        if len(ATTEMPTS) >= 100 or sum(key == identity for _, key in ATTEMPTS) >= 12:
            abort(429)
        ATTEMPTS.append((stamp, identity))


@auth.before_app_request
def authenticate():
    if request.endpoint in (None, "static", "health"):
        return
    public = request.endpoint in ("auth.login", "auth.register", "auth.activate")
    raw = raw_cookie("sid")
    g.user = None
    if raw:
        g.user = (
            Account.query.join(LoginSession, Account.id == LoginSession.account_id)
            .filter(
                LoginSession.digest == digest(raw),
                LoginSession.expires > int(time.time()),
                Account.pw_hash.isnot(None),
            )
            .first()
        )
    if not g.user and not public:
        if request.method in ("GET", "HEAD") and request.endpoint in (
            "index",
            "auth.settings",
            "observe.observation",
        ):
            return redirect(url_for("auth.login"))
        abort(401)
    if g.user and public:
        return redirect(url_for("index"), 303)
    challenge = raw if g.user else raw_cookie("guest")
    if request.method == "POST":
        origin = request.headers.get("Origin")
        if request.headers.get("Sec-Fetch-Site") == "cross-site" or (
            origin
            and (
                urlsplit(origin).netloc.lower() != request.host.lower()
                or (
                    current_app.config["HTTPS_ONLY"]
                    and urlsplit(origin).scheme != "https"
                )
            )
        ):
            abort(403)
        if not challenge or not constant(
            request.form.get("_csrf", ""), csrf(challenge)
        ):
            abort(403)
        if public or request.endpoint == "auth.delete_account":
            throttle()
    if not challenge:
        challenge = g.new_guest = secrets.token_urlsafe(32)
    g.csrf = csrf(challenge)


@auth.after_app_request
def guest(response):
    if getattr(g, "new_guest", None):
        cookie(response, "guest", g.new_guest, 3600)
    return response


def verifies(stored, password):
    try:
        return hasher.verify(stored, password)
    except (VerificationError, InvalidHashError):
        return False


def identity():
    return request.form.get("username", "").strip().lower(), request.form.get(
        "password", ""
    )


def page(mode, error="", status=200):
    return render_template("auth.html", mode=mode, error=error), status


def signup(legacy):
    mode = "activate" if legacy else "register"
    if request.method == "GET":
        return page(mode)
    user, password = identity()
    if (
        not re.fullmatch(r"[a-z0-9._-]{3,32}", user)
        or not 12 <= len(password) <= 128
        or password.isspace()
    ):
        return page(mode, "아이디 형식과 비밀번호 길이를 확인해 주세요.", 400)
    if password != request.form.get("confirm"):
        return page(mode, "비밀번호 확인이 일치하지 않습니다.", 400)
    if legacy:
        if not constant(
            request.form.get("code", "").strip(), os.getenv("PDS_OWNER_CODE", "")
        ):
            return page(
                mode,
                "연결 코드를 확인하거나 이미 연결된 계정으로 로그인해 주세요.",
                403,
            )
    values = dict(
        username=user, pw_hash=hasher.hash(password), created=now().isoformat()
    )
    try:
        if legacy:
            # Compare-and-set; concurrent attempts cannot reassign a claimed account.
            changed = Account.query.filter_by(legacy=True, pw_hash=None).update(
                values, synchronize_session=False
            )
            if changed != 1:
                db.session.rollback()
                return page(
                    mode,
                    "연결 코드를 확인하거나 이미 연결된 계정으로 로그인해 주세요.",
                    403,
                )
        else:
            db.session.add(Account(**values))
        db.session.commit()
    except IntegrityError:
        db.session.rollback()
        return page(
            mode, "등록할 수 없는 아이디입니다. 다른 아이디를 선택해 주세요.", 409
        )
    return redirect(url_for("auth.login", created=1), 303)


@auth.route("/register", methods=["GET", "POST"])
def register():
    return signup(False)


@auth.route("/activate", methods=["GET", "POST"])
def activate():
    return signup(True)


@auth.route("/login", methods=["GET", "POST"])
def login():
    if request.method == "GET":
        return page("login")
    name, password = identity()
    account = (
        Account.query.filter_by(username=name).first() if len(name) <= 32 else None
    )
    stored = account.pw_hash if account and account.pw_hash else None
    valid = verifies(stored or dummy, password[:128])
    if not (stored and valid and len(password) <= 128):
        return page("login", LOGIN_ERROR, 401)
    if hasher.check_needs_rehash(stored):
        account.pw_hash = hasher.hash(password)
    raw = secrets.token_urlsafe(32)
    stamp = int(time.time())
    LoginSession.query.filter(LoginSession.expires <= stamp).delete(
        synchronize_session=False
    )
    db.session.add(
        LoginSession(
            digest=digest(raw), account_id=account.id, expires=stamp + LIFETIME
        )
    )
    db.session.commit()
    r = redirect(url_for("index"), 303)
    cookie(r, "guest", "", 0)
    cookie(r, "sid", raw, LIFETIME)
    return r


def logged_out():
    r = redirect(url_for("auth.login"), 303)
    cookie(r, "sid", "", 0)
    return r


@auth.post("/logout")
def logout():
    LoginSession.query.filter_by(
        digest=digest(raw_cookie("sid")), account_id=g.user.id
    ).delete()
    db.session.commit()
    return logged_out()


@auth.get("/account")
def settings():
    return page("account")


@auth.post("/account/delete")
def delete_account():
    _, pwd = identity()
    if not verifies(g.user.pw_hash, pwd) or request.form.get("confirmation") != "삭제":
        return page("account", "비밀번호와 확인 문구를 확인해 주세요.", 403)
    plan_ids = mine(Plan).with_entities(Plan.id)
    task_ids = Task.query.filter(Task.plan_id.in_(plan_ids)).with_entities(Task.id)
    Log.query.filter(Log.task_id.in_(task_ids)).delete(synchronize_session=False)
    Task.query.filter(Task.plan_id.in_(plan_ids)).delete(synchronize_session=False)
    Version.query.filter(Version.plan_id.in_(plan_ids)).delete(
        synchronize_session=False
    )
    mine(Plan).delete(synchronize_session=False)
    db.session.delete(g.user)
    db.session.commit()
    return logged_out()
