"""Progress over time for the home page: weeks, active days, milestones.

Everything is derived from the learning history (nothing is stored), so it can be changed freely.
"""
from __future__ import annotations

from datetime import date, datetime, timedelta

from . import config, db, reading, study
from .i18n import tr

SLOTS = 8                       # weeks shown; until there are that many, the rest are empty slots still to come
COUNTS = (1, 3, 5, 10, 20, 30, 50, 75, 100, 150, 200, 300, 500)
HOURS = (1, 5, 10, 25, 50, 75, 100, 150, 200, 300, 500, 1000)
DAYS = (3, 7, 14, 30, 50, 75, 100, 150, 200, 300, 365, 500, 1000)
HEAT = (15, 45)                 # minutes a day: below the first — light, from the second on — dark


def _day(ts: str) -> date:
    return date.fromisoformat(ts[:10])


def word_days(con) -> list[date]:
    """For each word understood by ear now: the day it first was (its first phrase marked understood; for phrases known
    only through Anki, whose review dates aren't stored, the day the phrase was met). Sorted."""
    first = {r["id"]: r["d"] for r in db.rows(
        con, "SELECT e.id, COALESCE((SELECT MIN(cc.checked_at) FROM clip_checks cc WHERE cc.expression_id=e.id AND "
             f"cc.understood=1), e.first_seen_at) d FROM expressions e WHERE {reading.KNOWN}")}
    out = []
    for w in reading.known_words(con):
        ds = [first[i] for i in w["phrases"] if first.get(i)]
        out.append(_day(min(ds)) if ds else date.min)
    return sorted(out)


def minutes_log(con) -> list[tuple[date, float]]:
    """(day, minutes) of every finished step and conversation, in order."""
    return sorted((_day(r["t"]), r["m"] or 0) for r in db.rows(
        con, "SELECT completed_at t, seconds/60.0 m FROM attempt_steps UNION ALL "
             "SELECT completed_at, minutes FROM conversations WHERE completed_at IS NOT NULL"))


def active_days(con) -> set[date]:
    return {_day(r["t"]) for r in db.rows(
        con, "SELECT completed_at t FROM attempt_steps UNION SELECT completed_at FROM conversations "
             "WHERE completed_at IS NOT NULL UNION SELECT checked_at FROM clip_checks "
             "UNION SELECT checked_at FROM reading_checks UNION SELECT checked_at FROM order_checks") if r["t"]}


def streaks(days: set[date], today: date) -> tuple[int, int]:
    """(current, best) runs of days. Today doesn't break the run while it isn't over."""
    best = run = 0
    prev = None
    for d in sorted(days):
        run = run + 1 if prev and d - prev == timedelta(days=1) else 1
        best, prev = max(best, run), d
    return (run if prev and (today - prev).days <= 1 else 0), best


def _ladders(con, words: list[date], log: list, days: set[date]) -> list[dict]:
    passes = sorted(_day(r["t"]) for r in db.rows(con, "SELECT finished_at t FROM attempts WHERE finished_at IS NOT NULL"))
    talks = sorted(_day(r["t"]) for r in db.rows(con, "SELECT completed_at t FROM conversations WHERE completed_at IS NOT NULL"))
    hours, total = [], 0.0      # the day each full hour was reached
    for d, m in log:
        total += m
        hours += [d] * (int(total // 60) - len(hours))
    return [
        {"name": tr("слов на слух", "words by ear"), "steps": reading.STEPS, "at": words},
        {"name": tr("проходов модулей", "module passes"), "steps": COUNTS, "at": passes},
        {"name": tr("разговоров", "conversations"), "steps": COUNTS, "at": talks},
        {"name": tr("часов занятий", "hours of study"), "steps": HOURS, "at": hours},
        {"name": tr("дней с китайским", "days with Chinese"), "steps": DAYS, "at": sorted(days)},
    ]


def milestones(ladders: list[dict]) -> dict:
    """The nearest unreached step of each ladder (closest first) and the latest reached ones."""
    ahead, got = [], []
    for x in ladders:
        n = len(x["at"])
        got += [{"name": x["name"], "n": s, "day": x["at"][s - 1]} for s in x["steps"] if s <= n]
        goal = next((s for s in x["steps"] if s > n), None)
        if goal:
            ahead.append({"name": x["name"], "now": n, "goal": goal, "left": goal - n, "pct": round(100 * n / goal)})
    ahead.sort(key=lambda a: -a["pct"])
    got.sort(key=lambda g: (g["day"], g["n"]), reverse=True)
    return {"ahead": ahead[:3], "got": got[:4], "got_total": len(got)}


def first_week(log: list, days: set[date], today: date) -> date:
    d = min([*days, *(x[0] for x in log)], default=today)
    return d - timedelta(days=d.weekday())


def weeks_since_start(con) -> int:
    today = datetime.now().date()
    start = first_week(minutes_log(con), active_days(con), today)
    return (today - start).days // 7 + 1


def overview(con, today: date | None = None) -> dict:
    today = today or datetime.now().date()
    words, log, days = word_days(con), minutes_log(con), active_days(con)
    target = config.get("learner", "weekly_minutes_target") or 0
    monday = today - timedelta(days=today.weekday())
    start = max(first_week(log, days, today), monday - timedelta(weeks=SLOTS - 1))
    per_day: dict[date, float] = {}
    for d, m in log:
        per_day[d] = per_day.get(d, 0) + m

    def cell(d: date) -> dict:
        m = per_day.get(d, 0)
        level = 0 if d not in days else 1 if m < HEAT[0] else 2 if m < HEAT[1] else 3
        return {"label": d.strftime("%d.%m"), "minutes": round(m), "level": level, "today": d == today, "future": d > today}

    weeks = []
    for i in range(SLOTS):
        s = start + timedelta(weeks=i)
        e = s + timedelta(weeks=1)
        m = round(sum(v for d, v in log if s <= d < e))
        total = sum(1 for d in words if d < e)
        weeks.append({"label": s.strftime("%d.%m"), "future": s > today, "current": s == monday, "minutes": m,
                      "met": bool(target) and m >= target, "words": total, "new": sum(1 for d in words if s <= d < e),
                      "goal_frac": round(100 * target / m) if target and m > target else 100,
                      "days": [cell(s + timedelta(days=k)) for k in range(7)]})
    cur, best = streaks(days, today)
    return {"weeks": weeks, "minutes_max": max([w["minutes"] for w in weeks] + [target, 1]), "target": target,
            "words_max": max(len(words), 1), "words": len(words), "streak": cur, "best": best,
            "week_days": sum(1 for d in days if monday <= d <= today), "today_done": today in days,
            **milestones(_ladders(con, words, log, days))}
