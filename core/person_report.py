"""«Позиции официанта»: где человек стоял за последний месяц, повторы и переходы — для разговора
с официантом, который подошёл с вопросом «почему я так редко на 5?»."""
import re
from collections import Counter
from datetime import date, timedelta

from . import service, solver

DAYS_BACK = 30


def recent_waiters(db, today=None, days=DAYS_BACK):
    """[(id, имя)] — кто стоял в очередности за последние days дней, по алфавиту."""
    today = today or date.today()
    return db.con.execute(
        "SELECT DISTINCT w.id, w.name FROM assignments a JOIN waiters w ON w.id=a.waiter_id "
        "WHERE a.day BETWEEN ? AND ? ORDER BY w.key",
        ((today - timedelta(days=days)).isoformat(), today.isoformat()),
    ).fetchall()


def _covers(label):
    """«3/4» -> {3, 4}; «без поз.», «в1» -> set()."""
    return {int(x) for x in re.findall(r"\d+", label)} if re.fullmatch(r"\d+(/\d+)*", label) else set()


def full_moves(chain):
    """Сколько полных переходов (совсем другая зона: 3/4 → 7) в цепочке дня."""
    n = 0
    for kind in ("morning", "evening"):
        labels = [label for _, _, label in chain.get(kind, [])]
        for a, b in zip(labels, labels[1:]):
            ca, cb = _covers(a), _covers(b)
            if ca and cb and solver.change_cost(ca, cb) == solver.W_MOVE:
                n += 1
    return n


def report(db, wid, today=None, days=DAYS_BACK):
    """Текст для менеджера: день за днём + итоги."""
    today = today or date.today()
    first = today - timedelta(days=days)
    name = db.waiter_names().get(wid, "?")
    rows = db.con.execute(
        "SELECT day, kind, label, covers, source FROM assignments WHERE waiter_id=? AND day BETWEEN ? AND ? "
        "ORDER BY day", (wid, first.isoformat(), today.isoformat())).fetchall()
    if not rows:
        return f"{name}: за последние {days} дней записей в очередности нет."
    cells = service.day_cells(db, [dict(r, waiter_id=wid) for r in rows], first, today)
    by_day = {}
    for r in rows:
        by_day.setdefault(date.fromisoformat(r["day"]), []).append(r)

    chains = service.archive_chains(db, first, today)
    lines = [f"🧾 {name} — позиции за {first:%d.%m}–{today:%d.%m}", ""]
    per_pos, hot, repeats, moves = Counter(), 0, 0, 0
    for d in sorted(by_day):
        entries = by_day[d]
        short = cells.get((wid, d), ("", None))[0] or service.legacy_short({e["kind"]: e["label"] for e in entries})
        marks = []
        history = db.history(wid, d, solver.BLOCK)
        seen_today = []
        for e in sorted(entries, key=lambda e: e["kind"] != "morning"):
            cov = {int(x) for x in re.findall(r"\d+", e["covers"])}
            if not cov or (e["kind"] == "evening" and e["source"] == "import"):
                continue  # старые вечерние «в1–в5» — другая нумерация
            for n in cov:
                per_pos[n] += 1
            hot += bool(cov & set(solver.HOT))
            if any(solver.conflicts(h, cov) for h in seen_today):
                marks.append(f"⚠️ «{e['label']}» — та же зона уже была днём")
                repeats += 1
            else:
                ago = solver.shifts_ago([c for _, c in history], cov)
                if ago is not None and ago < solver.BLOCK:
                    marks.append(f"⚠️ повтор «{e['label']}»: был(а) {history[ago][0]:%d.%m}")
                    repeats += 1
            seen_today.append(cov)
        m = full_moves(chains.get((wid, d), {}))
        moves += m
        if m:
            marks.append(f"↔️ переходов в смену: {m}")
        lines.append(f"{service.fmt_day(d)}: {short}" + ("  " + "; ".join(marks) if marks else ""))

    lines += ["", f"Смен: {len(by_day)}. На 5/6/11 (со склейками): {hot} раз."]
    lines.append("По позициям (склейка «5/6» считается и на 5, и на 6): "
                 + ", ".join(f"{n} — {per_pos[n]}" for n in sorted(per_pos)))
    never = [n for n in range(1, max(per_pos, default=12) + 1) if n not in per_pos and n <= 12]
    if never:
        lines.append("Ни разу не был(а) на: " + ", ".join(map(str, never)))
    lines.append(f"Повторов (в пределах {solver.BLOCK} смен или в тот же день): {repeats}. "
                 f"Полных переходов в течение смены: {moves}.")
    lines.append("Дни, расписанные не через бота, — только позиции из очередности, без часов.")
    return "\n".join(lines)
