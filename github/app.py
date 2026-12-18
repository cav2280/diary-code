import os
from datetime import datetime, date
from zoneinfo import ZoneInfo
from flask import Flask, render_template, request, redirect, url_for, jsonify, abort
from flask import g
from models import db, Plan, Task, Version, Log, mine, owned, data, migrate, now
from auth import auth
from observe import observe, export_study

app = Flask(__name__)
url = os.getenv("DATABASE_URL", "sqlite:///diary.db").replace(
    "postgres://", "postgresql://", 1
)
# Match the driver supplied by requirements.txt across SQLAlchemy versions.
if url.startswith("postgresql://"):
    url = url.replace("postgresql://", "postgresql+psycopg2://", 1)
app.config.update(
    SQLALCHEMY_DATABASE_URI=url,
    SQLALCHEMY_TRACK_MODIFICATIONS=False,
    MAX_CONTENT_LENGTH=65536,
    HTTPS_ONLY=bool(os.getenv("RENDER") or os.getenv("PDS_REQUIRE_POSTGRES") == "1"),
)
if (
    os.getenv("RENDER") or os.getenv("PDS_REQUIRE_POSTGRES") == "1"
) and not url.startswith("postgresql+psycopg2://"):
    raise RuntimeError("공개 서버에 PostgreSQL DATABASE_URL을 설정하세요.")
app.config["SQLALCHEMY_ENGINE_OPTIONS"] = {
    "pool_pre_ping": True,
    "hide_parameters": True,
}
app.json.ensure_ascii = False
db.init_app(app)
app.register_blueprint(auth)
app.register_blueprint(observe)


@app.get("/healthz")
def health():
    return "ok", 200


@app.errorhandler(400)
@app.errorhandler(401)
@app.errorhandler(403)
@app.errorhandler(404)
@app.errorhandler(409)
@app.errorhandler(429)
def refusal(error):
    db.session.rollback()
    message = {
        400: "입력값을 확인해 주세요. 계획 상한을 바꿀 때는 기존과 다른 값을 적어 주세요.",
        401: "로그인이 필요합니다.",
        403: "요청을 확인할 수 없습니다. 화면을 새로고침해 주세요.",
        404: "자료를 찾을 수 없습니다.",
        409: "이미 저장했거나 순서가 맞지 않습니다. 오늘 날짜와 변경 순서를 확인하세요.",
        429: "잠시 후 다시 시도해 주세요.",
    }[error.code]
    return render_template("error.html", message=message, code=error.code), error.code


@app.get("/plans/<int:key>")
def read_plan(key):
    return jsonify(data(owned(Plan, key)))


@app.get("/tasks/<int:key>")
def read_task(key):
    task = owned(Task, key)
    if task.deleted:
        abort(404)
    return jsonify(data(task))


@app.route("/api/plans", methods=["GET", "POST"])
def plan_list():
    return jsonify(
        [{"id": p.id, "title": p.title} for p in mine(Plan).order_by(Plan.id)]
    )


def require(condition):
    if not condition:
        raise ValueError("invalid input")


def fields(o, names):
    for n in names.split():
        v = request.form.get(n, "").strip()
        if n == "minutes":
            v = int(v)
            require(0 <= v <= 100000)
        if n in ("start", "end", "due"):
            v = date.fromisoformat(v).isoformat()
        if n == "priority":
            require(v in ("높음", "보통", "낮음"))
        if n in ("tags", "title"):
            require(len(v) <= 200)
        setattr(o, n, v)


@app.errorhandler(ValueError)
@app.errorhandler(AssertionError)
def invalid(e):
    db.session.rollback()
    return (
        "입력값을 저장하지 못했습니다. 뒤로 가서 날짜, 시간, 필수 항목을 확인하세요.",
        400,
    )


@app.route("/")
def index():
    plans = mine(Plan).order_by(Plan.id.desc()).all()
    p = (
        owned(Plan, int(request.args["plan"]))
        if request.args.get("plan")
        else (plans[0] if plans else None)
    )
    tasks = (
        mine(Task).filter(Task.plan_id == p.id, Task.deleted.is_(False)).all()
        if p
        else []
    )
    logs = (
        mine(Log).filter(Log.task_id.in_([t.id for t in tasks])).all() if tasks else []
    )
    today = datetime.now(ZoneInfo("Asia/Seoul")).date().isoformat()
    blocked = {l.task_id for l in logs if l.blocker.strip()}
    groups = {
        "all": tasks,
        "done": [t for t in tasks if t.done],
        "late": [t for t in tasks if not t.done and t.due < today],
        "blocked": [t for t in tasks if t.id in blocked],
    }
    expected = sum(t.minutes for t in tasks)
    actual = sum(l.minutes for l in logs)
    q = request.args.get("q", "").lower()
    group = request.args.get("group", "all")
    shown = [
        t
        for t in groups.get(group, tasks)
        if q in (t.title + " " + t.tags).lower()
        and (not request.args.get("priority") or t.priority == request.args["priority"])
    ]
    sort = request.args.get("sort", "due")
    shown.sort(
        key=lambda t: {
            "due": t.due,
            "priority": {"높음": 0, "보통": 1, "낮음": 2}.get(t.priority, 3),
            "minutes": t.minutes,
            "title": t.title,
        }.get(sort, t.due)
    )
    return render_template(
        "index.html",
        local_mode=url.startswith("sqlite:"),
        plans=plans,
        p=p,
        tasks=shown,
        logs=logs,
        groups=groups,
        expected=expected,
        actual=actual,
        versions=mine(Version).filter(Version.plan_id == p.id).all() if p else [],
        today=today,
    )


@app.post("/plan")
def plan():
    i = request.form.get("id")
    p = owned(Plan, int(i)) if i else Plan(account_id=g.user.id)
    if i:
        db.session.add(Version(plan_id=p.id, snapshot=data(p)))
    fields(p, "title start end priority criterion minutes")
    require(p.start <= p.end and p.title and p.criterion)
    if not i:
        prev = request.form.get("previous")
        p.previous = int(prev) if prev else None
        if prev:
            p.criterion += "\n이전 회고 개선점: " + (
                owned(Plan, int(prev)).improvement or ""
            )
        db.session.add(p)
    db.session.commit()
    return redirect(url_for("index", plan=p.id))


@app.post("/task/<int:pid>")
def task(pid):
    owned(Plan, pid)
    i = request.form.get("id")
    t = owned(Task, int(i)) if i else Task(plan_id=pid)
    require(t.plan_id == pid and not t.deleted)
    fields(t, "title due priority tags minutes")
    require(t.title)
    db.session.add(t)
    db.session.commit()
    return redirect(url_for("index", plan=pid, _anchor="tasks"))


@app.post("/state/<int:i>/<action>")
def state(i, action):
    if not 0 < i < 2147483648:
        abort(404)
    t = mine(Task).filter(Task.id == i).with_for_update(of=Task).first_or_404()
    require(not t.deleted and action in ("done", "undo", "delete"))
    if action == "done" and not t.done:
        t.completed_at = now().isoformat()
    if action == "undo":
        t.completed_at = None
    if action == "delete":
        t.deleted = True
    else:
        t.done = action == "done"
    db.session.commit()
    return redirect(url_for("index", plan=t.plan_id, _anchor="tasks"))


@app.post("/log/<int:i>")
def log(i):
    t = owned(Task, i)
    require(not t.deleted)
    s = datetime.fromisoformat(request.form["start"])
    e = datetime.fromisoformat(request.form["end"])
    require(s.tzinfo is None and e.tzinfo is None and e >= s)
    db.session.add(
        Log(
            task_id=i,
            start=s.isoformat(),
            end=e.isoformat(),
            minutes=int((e - s).total_seconds() / 60),
            blocker=request.form.get("blocker", ""),
        )
    )
    db.session.commit()
    return redirect(url_for("index", plan=t.plan_id))


@app.post("/review/<int:i>")
def review(i):
    p = owned(Plan, i)
    p.improvement = request.form["improvement"]
    db.session.commit()
    return redirect(url_for("index", plan=i))


@app.get("/export")
def export():
    payload = {
        c.__tablename__: [data(o) for o in mine(c).order_by(c.id)]
        for c in (Plan, Version, Task, Log)
    }
    payload["account"] = {
        "id": g.user.id,
        "username": g.user.username,
        "created": g.user.created,
        "legacy": g.user.legacy,
    }
    payload["observation"] = export_study()
    r = jsonify(payload)
    r.headers["Content-Disposition"] = "attachment; filename=pds-data.json"
    return r


@app.after_request
def headers(r):
    r.headers["Cache-Control"] = "no-store"
    r.headers["Content-Security-Policy"] = (
        "default-src 'self'; style-src 'self' 'unsafe-inline'; script-src 'none'; frame-ancestors 'none'; base-uri 'none'; form-action 'self'"
    )
    r.headers["X-Content-Type-Options"] = "nosniff"
    # no-referrer can turn a native form POST's Origin into "null".
    # Preserve the same-site form origin without disclosing URLs to other sites.
    r.headers["Referrer-Policy"] = "same-origin"
    r.headers["X-Frame-Options"] = "DENY"
    return r


with app.app_context():
    migrate()
if __name__ == "__main__":
    app.run()
