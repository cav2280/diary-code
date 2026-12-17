import os
from datetime import datetime, date
from zoneinfo import ZoneInfo
from flask import Flask, render_template, request, redirect, url_for, jsonify, abort
from flask_sqlalchemy import SQLAlchemy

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
db = SQLAlchemy(app)


@app.before_request
def check_origin():
    if request.method == "POST":
        if request.headers.get("Sec-Fetch-Site") == "cross-site":
            abort(403)
        origin = request.headers.get("Origin")
        if origin:
            from urllib.parse import urlsplit

            if urlsplit(origin).netloc.lower() != request.host.lower():
                abort(403)


class Plan(db.Model):
    id = db.Column(db.Integer, primary_key=True)
    title = db.Column(db.String(200))
    start = db.Column(db.String(10))
    end = db.Column(db.String(10))
    priority = db.Column(db.String(20))
    criterion = db.Column(db.Text)
    minutes = db.Column(db.Integer)
    improvement = db.Column(db.Text, default="")
    previous = db.Column(db.Integer, db.ForeignKey("plan.id"), nullable=True)


class Version(db.Model):
    id = db.Column(db.Integer, primary_key=True)
    plan_id = db.Column(db.Integer, db.ForeignKey("plan.id"))
    snapshot = db.Column(db.JSON)


class Task(db.Model):
    id = db.Column(db.Integer, primary_key=True)
    plan_id = db.Column(db.Integer, db.ForeignKey("plan.id"))
    title = db.Column(db.String(200))
    due = db.Column(db.String(10))
    priority = db.Column(db.String(20))
    tags = db.Column(db.String(200))
    minutes = db.Column(db.Integer)
    done = db.Column(db.Boolean, default=False)
    deleted = db.Column(db.Boolean, default=False)


class Log(db.Model):
    id = db.Column(db.Integer, primary_key=True)
    task_id = db.Column(db.Integer, db.ForeignKey("task.id"))
    start = db.Column(db.String(25))
    end = db.Column(db.String(25))
    minutes = db.Column(db.Integer)
    blocker = db.Column(db.Text)


def data(o):
    return {c.name: getattr(o, c.name) for c in o.__table__.columns}


def get(cls, i):
    return db.get_or_404(cls, i)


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
    plans = Plan.query.order_by(Plan.id.desc()).all()
    p = (
        get(Plan, int(request.args["plan"]))
        if request.args.get("plan")
        else (plans[0] if plans else None)
    )
    tasks = Task.query.filter_by(plan_id=p.id, deleted=False).all() if p else []
    logs = (
        Log.query.filter(Log.task_id.in_([t.id for t in tasks])).all() if tasks else []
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
        versions=Version.query.filter_by(plan_id=p.id).all() if p else [],
        today=today,
    )


@app.post("/plan")
def plan():
    i = request.form.get("id")
    p = get(Plan, int(i)) if i else Plan()
    if i:
        db.session.add(Version(plan_id=p.id, snapshot=data(p)))
    fields(p, "title start end priority criterion minutes")
    require(p.start <= p.end and p.title and p.criterion)
    if not i:
        prev = request.form.get("previous")
        p.previous = int(prev) if prev else None
        if prev:
            p.criterion += "\n이전 회고 개선점: " + (
                get(Plan, int(prev)).improvement or ""
            )
        db.session.add(p)
    db.session.commit()
    return redirect(url_for("index", plan=p.id))


@app.post("/task/<int:pid>")
def task(pid):
    get(Plan, pid)
    i = request.form.get("id")
    t = get(Task, int(i)) if i else Task(plan_id=pid)
    require(t.plan_id == pid and not t.deleted)
    fields(t, "title due priority tags minutes")
    require(t.title)
    db.session.add(t)
    db.session.commit()
    return redirect(url_for("index", plan=pid))


@app.post("/state/<int:i>/<action>")
def state(i, action):
    t = get(Task, i)
    require(not t.deleted and action in ("done", "undo", "delete"))
    if action == "delete":
        t.deleted = True
    else:
        t.done = action == "done"
    db.session.commit()
    return redirect(url_for("index", plan=t.plan_id))


@app.post("/log/<int:i>")
def log(i):
    t = get(Task, i)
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
    p = get(Plan, i)
    p.improvement = request.form["improvement"]
    db.session.commit()
    return redirect(url_for("index", plan=i))


@app.get("/export")
def export():
    r = jsonify(
        {
            c.__tablename__: [data(o) for o in c.query.all()]
            for c in (Plan, Version, Task, Log)
        }
    )
    r.headers["Content-Disposition"] = "attachment; filename=pds-data.json"
    return r


@app.after_request
def headers(r):
    r.headers["Cache-Control"] = "no-store"
    r.headers["Content-Security-Policy"] = (
        "default-src 'self'; style-src 'self' 'unsafe-inline'; script-src 'none'; frame-ancestors 'none'; base-uri 'none'; form-action 'self'"
    )
    r.headers["X-Content-Type-Options"] = "nosniff"
    return r


with app.app_context():
    db.create_all()
if __name__ == "__main__":
    app.run()
