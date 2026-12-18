"""Owner is derived through Plan for each task, version and log."""

from datetime import datetime
from zoneinfo import ZoneInfo
from flask import abort, g
from flask_sqlalchemy import SQLAlchemy
from sqlalchemy import inspect, text
from sqlalchemy.engine import Engine
from sqlalchemy import event
from sqlite3 import Connection

db = SQLAlchemy()
SEOUL = ZoneInfo("Asia/Seoul")


@event.listens_for(Engine, "connect")
def fk_check(c, _):
    if isinstance(c, Connection):
        c.execute("PRAGMA foreign_keys=ON")


def now():
    return datetime.now(SEOUL)


class Account(db.Model):
    id = db.Column(db.Integer, primary_key=True)
    username = db.Column(db.String(40), unique=True, nullable=False)
    pw_hash = db.Column(db.String(256))
    created = db.Column(db.String(40), nullable=False)
    legacy = db.Column(db.Boolean, nullable=False, default=False)


class LoginSession(db.Model):
    digest = db.Column(db.String(64), primary_key=True)
    account_id = db.Column(
        db.Integer,
        db.ForeignKey("account.id", ondelete="CASCADE"),
        index=True,
        nullable=False,
    )
    expires = db.Column(db.BigInteger, index=True, nullable=False)


class Plan(db.Model):
    account_id = db.Column(
        db.Integer, db.ForeignKey("account.id"), nullable=False, index=True
    )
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
    completed_at = db.Column(db.String(40))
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


class Study(db.Model):
    account_id = db.Column(
        db.Integer, db.ForeignKey("account.id", ondelete="CASCADE"), primary_key=True
    )
    question = db.Column(db.String(256), nullable=False)
    metric = db.Column(db.String(24), nullable=False)
    unit = db.Column(db.String(8), nullable=False)
    method = db.Column(db.JSON, nullable=False)
    initial_limit = db.Column(db.Integer, nullable=False)
    started_at = db.Column(db.String(40), nullable=False)
    change = db.Column(db.JSON)


class Entry(db.Model):
    id = db.Column(db.Integer, primary_key=True)
    account_id = db.Column(
        db.Integer,
        db.ForeignKey("study.account_id", ondelete="CASCADE"),
        nullable=False,
    )
    day = db.Column(db.Integer, nullable=False)
    kst_date = db.Column(db.Date, nullable=False)
    closed_at = db.Column(db.String(40), nullable=False)
    value = db.Column(db.Integer, nullable=False)
    limit_count = db.Column(db.Integer, nullable=False)
    proof = db.Column(db.JSON, nullable=False)
    note = db.Column(db.String(500), nullable=False)
    __table_args__ = (
        db.UniqueConstraint("account_id", "day"),
        db.UniqueConstraint("account_id", "kst_date"),
        db.CheckConstraint("day BETWEEN 1 AND 5"),
        db.CheckConstraint("value >= 0"),
    )


def mine(cls):
    """The client never chooses the account, including in list and export requests."""
    if cls in (Study, Entry, Plan):
        return cls.query.filter(cls.account_id == g.user.id)
    if cls in (Task, Version):
        return cls.query.join(Plan, cls.plan_id == Plan.id).filter(
            Plan.account_id == g.user.id
        )
    if cls is Log:
        return (
            Log.query.join(Task, Log.task_id == Task.id)
            .join(Plan, Task.plan_id == Plan.id)
            .filter(Plan.account_id == g.user.id)
        )
    raise TypeError("Unsupported resource")


def owned(cls, key):
    if not 0 < key < 2147483648:
        abort(404)
    return mine(cls).filter(cls.id == key).first_or_404()


def migrate():
    """Single transaction. Reserve pre-auth data. No first-signup assignment."""
    migrated = None
    with db.engine.begin() as c:
        postgres = c.dialect.name == "postgresql"
        if postgres:
            c.execute(text("SELECT pg_advisory_xact_lock(70642018)"))
        else:
            c.exec_driver_sql("BEGIN IMMEDIATE")
        db.metadata.create_all(c)
        cols = lambda table: {col["name"] for col in inspect(c).get_columns(table)}
        if "account_id" not in cols("plan"):
            c.execute(
                text(
                    "ALTER TABLE plan ADD COLUMN account_id INTEGER REFERENCES account(id)"
                )
            )
            if c.execute(text("SELECT 1 FROM plan LIMIT 1")).first():
                key = c.execute(
                    Account.__table__.insert().values(
                        username="~t06-reserved",
                        pw_hash=None,
                        legacy=True,
                        created=now().isoformat(),
                    )
                ).inserted_primary_key[0]
                c.execute(
                    text("UPDATE plan SET account_id=:a WHERE account_id IS NULL"),
                    {"a": key},
                )
                migrated = c.execute(
                    text(
                        """SELECT
                      (SELECT count(*) FROM plan WHERE account_id=:a),
                      (SELECT count(*) FROM task t JOIN plan p ON t.plan_id=p.id WHERE p.account_id=:a),
                      (SELECT count(*) FROM log l JOIN task t ON l.task_id=t.id JOIN plan p ON t.plan_id=p.id WHERE p.account_id=:a),
                      (SELECT count(*) FROM version v JOIN plan p ON v.plan_id=p.id WHERE p.account_id=:a)"""
                    ),
                    {"a": key},
                ).one()
            if postgres:
                c.execute(text("ALTER TABLE plan ALTER COLUMN account_id SET NOT NULL"))
            c.execute(
                text(
                    "CREATE INDEX IF NOT EXISTS ix_plan_account_id ON plan(account_id)"
                )
            )
        if "completed_at" not in cols("task"):
            c.execute(text("ALTER TABLE task ADD COLUMN completed_at VARCHAR(40)"))
        if c.execute(
            text("SELECT 1 FROM plan WHERE account_id IS NULL LIMIT 1")
        ).first():
            raise RuntimeError("Unassigned plans. Check ownership before starting.")

    if migrated:
        print(
            "T07 owner reserved; plan=%d task=%d log=%d version=%d" % tuple(migrated),
            flush=True,
        )
