"""One immutable observation per KST calendar day, up to five."""

from decimal import Decimal, ROUND_HALF_UP
from flask import Blueprint, abort, g, request, redirect, render_template, url_for
from sqlalchemy.exc import IntegrityError
from models import Account, Study, Entry, Task, db, mine, now, data

observe = Blueprint("observe", __name__)
QUESTION = (
    "하루에 계획할 할 일의 상한을 조정하면 하루 완료한 할 일 수는 어떻게 달라질까?"
)
METRIC = "하루 완료한 할 일 수"
METHOD = {
    "집계": "서울 기준 당일 완료 처리했고 기록을 마감할 때 완료 상태인 내 할 일 ID를 한 번씩 센다. 삭제한 할 일은 제외한다.",
    "결측": "저장하지 않은 날은 제외하고 다음 실제 날짜에 이어 쓴다. 직접 마감한 날 완료가 없으면 0건이다.",
    "중복": "동일 ID의 완료는 한 건으로 센다. 한 날짜에는 한 번만 저장한다.",
    "이상값": "음수나 임의 건수는 받지 않는다. 날짜가 누락된 과거 완료와 당일 범위 밖의 완료는 제외한다. 큰 값은 근거를 확인하고 그대로 둔다.",
    "반올림": "합계는 정수로 유지한다. 평균은 합계를 기록 일수로 나누고 소수 셋째 자리에서 반올림해 두 자리까지 표시한다.",
    "주 시작": "월요일 · Asia/Seoul",
}


def daily_proof(stamp, metric):
    todays = (
        mine(Task)
        .filter(
            Task.deleted.is_(False),
            Task.done.is_(True),
            Task.completed_at.startswith(stamp.date().isoformat() + "T"),
            Task.completed_at <= stamp.isoformat(),
        )
        .order_by(Task.id)
    )
    return [
        {"id": t.id, "title": t.title, "at": t.completed_at, "plan": t.plan_id}
        for t in todays
        if metric == METRIC or t.priority == "높음"
    ]


def summary(days):
    groups = []
    for label, rows in (("전체", days), ("변경 전", days[:2]), ("변경 후", days[2:])):
        total = sum(d.value for d in rows)
        avg = (
            str(
                (Decimal(total) / len(rows)).quantize(
                    Decimal(".01"), rounding=ROUND_HALF_UP
                )
            )
            if rows
            else None
        )
        groups.append(dict(label=label, count=len(rows), total=total, average=avg))
    return groups


def observation_data():
    study = mine(Study).first()
    days = mine(Entry).order_by(Entry.day).all()
    return study, days


def export_study():
    s, days = observation_data()
    return {
        "study": data(s) if s else None,
        "entries": [{**data(d), "kst_date": d.kst_date.isoformat()} for d in days],
        "totals": summary(days),
    }


def rule_limit():
    cap = int(request.form.get("limit", ""))
    if not 1 <= cap <= 99:
        abort(400)
    return cap


def required(key, size):
    s = request.form.get(key, "").strip()
    if not s or len(s) > size:
        abort(400)
    return s


@observe.route("/observe", methods=["GET", "POST"])
def observation():
    if request.method == "POST":
        Account.query.filter_by(id=g.user.id).with_for_update().one()
    stamp = now()
    today = stamp.date()
    s, days = observation_data()
    n = len(days)
    change_due = n == 2 and not s.change
    metric = s.metric if s else METRIC
    if request.method == "POST":
        if request.form.get("date") != today.isoformat():
            abort(409)
        if request.form.get("action") == "change":
            if not change_due or stamp.isoformat() <= days[1].closed_at:
                abort(409)
            cap = rule_limit()
            if cap == s.initial_limit:
                abort(400)
            s.change = {
                "when": stamp.isoformat(),
                "before": s.initial_limit,
                "after": cap,
                "reason": required("reason", 500),
                "based_on": [
                    {
                        "entry_id": d.id,
                        "day": d.day,
                        "date": d.kst_date.isoformat(),
                        "value": d.value,
                    }
                    for d in days
                ],
            }
        else:
            if (
                request.form.get("action") != "close"
                or n >= 5
                or change_due
                or (n and days[-1].kst_date >= today)
                or request.form.get("day") != str(n + 1)
            ):
                abort(409)
            if not s:
                metric = request.form.get("metric")
                if metric not in (METRIC, "하루 완료한 높은 우선순위 할 일 수"):
                    abort(400)
                method = dict(METHOD)
                if metric != METRIC:
                    method["집계"] += " 우선순위가 높은 항목만 센다."
                s = Study(
                    account_id=g.user.id,
                    question=required("question", 256),
                    metric=metric,
                    unit="건",
                    method=method,
                    initial_limit=rule_limit(),
                    started_at=stamp.isoformat(),
                )
                db.session.add(s)
                db.session.flush()
            if s.change and stamp.isoformat() <= s.change["when"]:
                abort(409)
            proof = daily_proof(stamp, metric)
            if request.form.get("checked") != "yes":
                abort(400)
            cap = s.change["after"] if s.change else s.initial_limit
            db.session.add(
                Entry(
                    account_id=g.user.id,
                    day=n + 1,
                    kst_date=today,
                    closed_at=stamp.isoformat(),
                    value=len(proof),
                    limit_count=cap,
                    proof=proof,
                    note=required("note", 500),
                )
            )
        try:
            db.session.commit()
        except IntegrityError:
            db.session.rollback()
            abort(409)
        return redirect(url_for("observe.observation"), 303)
    proof = daily_proof(stamp, metric)
    return render_template(
        "observe.html",
        study=s,
        days=days,
        n=n,
        change_due=change_due,
        can_close=n < 5 and not change_due and (not days or days[-1].kst_date < today),
        today=today,
        proof=proof,
        question=QUESTION,
        metric=metric,
        method=s.method if s else METHOD,
        totals=summary(days),
        default_metric=METRIC,
    )


@observe.get("/observe/report")
def report():
    from flask import Response

    s, days = observation_data()
    if not s:
        abort(404)
    lines = [
        "과제 7 · 5일 관찰",
        f"{len(days)}/5일 기록 · Asia/Seoul",
        s.question,
        f"지표 {s.metric} ({s.unit})",
        f"시작 {s.started_at}",
    ]
    lines += [k + " · " + v for k, v in s.method.items()]
    for d in days:
        lines.extend(
            [
                "",
                f"{d.day}일차 #{d.id}  {d.closed_at}  {d.value}건  하루 계획 상한 {d.limit_count}건",
                d.note,
                "완료 근거 ID  " + (", ".join(str(r["id"]) for r in d.proof) or "없음"),
            ]
        )
        if d.day == 2 and s.change:
            c = s.change
            lines.extend(
                [
                    "",
                    f"계획 규칙 변경  {c['when']}  하루 상한 {c['before']}건 → {c['after']}건",
                    "근거  "
                    + " / ".join(
                        f"{x['day']}일차 #{x['entry_id']} {x['date']} {x['value']}건"
                        for x in c["based_on"]
                    ),
                    "이유  " + c["reason"],
                ]
            )
    lines.append("")
    for row in summary(days):
        if row["count"]:
            lines.append(
                f"{row['label']}  {row['count']}일 합계 {row['total']}건 / 평균 {row['average']}건"
            )
    return Response(
        "\ufeff" + "\n".join(lines),
        content_type="text/plain; charset=utf-8",
        headers={"Content-Disposition": "attachment; filename=pds-observation.txt"},
    )
