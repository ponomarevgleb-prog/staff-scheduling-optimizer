"""Отчёт по очередности за месяц (Excel) + короткая сводка для сообщения.

Источники:
  * очередность (assignments) — позиции с 12:00 и с 16:00 за каждый день, в т. ч. до бота;
  * архив утверждённых росписей — переходы между росписями внутри смены и «без позиции»
    (есть только за дни, утверждённые в боте).
Повтор — позиция, на которой человек уже был в предыдущие 3 смены или в тот же день
(те же правила, что при составлении росписи, с исключением 7/12 ↔ 11/12).
"""
import calendar
import json
from collections import Counter, defaultdict
from datetime import date

import openpyxl
from openpyxl.styles import Alignment, Font, PatternFill
from openpyxl.utils import get_column_letter

from . import layouts, service, solver

MONTHS = ["", "январь", "февраль", "март", "апрель", "май", "июнь", "июль",
          "август", "сентябрь", "октябрь", "ноябрь", "декабрь"]
BOLD = Font(bold=True)
CENTER = Alignment(horizontal="center", vertical="center", wrap_text=True)
ORANGE = PatternFill("solid", fgColor="FFE4BE")
HEAD = PatternFill("solid", fgColor="DDEBF7")


def month_title(year, month):
    return f"{MONTHS[month].capitalize()} {year}"


def _rows(db, first, last):
    """Записи очередности за период; старые вечерние «в1–в5» — без номеров (другая нумерация)."""
    rows = db.con.execute(
        "SELECT a.day, a.waiter_id, a.kind, a.label, a.covers, a.source, w.name "
        "FROM assignments a JOIN waiters w ON w.id=a.waiter_id "
        "WHERE a.day BETWEEN ? AND ? ORDER BY a.day, a.kind DESC",
        (first.isoformat(), last.isoformat()),
    ).fetchall()
    out = []
    for r in rows:
        legacy = r["kind"] == "evening" and r["source"] == "import"
        covers = set() if legacy else set(json.loads(r["covers"]))
        out.append({
            "day": date.fromisoformat(r["day"]), "wid": r["waiter_id"], "kind": r["kind"],
            "label": r["label"], "covers": covers, "name": r["name"],
        })
    return out


def _repeats(db, rows):
    """[(запись, дата прошлого раза, прошлая позиция)] — повторы по правилам очередности."""
    by_day = defaultdict(list)
    for r in rows:
        by_day[r["wid"], r["day"]].append(r)
    found = []
    for r in rows:
        if not r["covers"]:
            continue
        prev = None
        if r["kind"] == "evening":  # тот же день, позиция с 12:00
            for o in by_day[r["wid"], r["day"]]:
                if o["kind"] == "morning" and o["covers"] and solver.conflicts(o["covers"], r["covers"]):
                    prev = (r["day"], o["label"], 0)
        if not prev:
            for i, (d, entries) in enumerate(db.history(r["wid"], r["day"], solver.BLOCK), start=1):
                if any(solver.conflicts(c, r["covers"]) for c in entries):
                    prev = (d, None, i)
                    break
        if prev:
            found.append((r, *prev))
    return found


def _archive_moves(db, first, last):
    """Из архива: [(день, wid, имя, время, откуда, куда, полный переход?)], {wid: дней без позиции}."""
    moves, left_out, days = [], Counter(), 0
    for (d,) in db.con.execute(
        "SELECT day FROM archive WHERE day BETWEEN ? AND ? ORDER BY day", (first.isoformat(), last.isoformat())
    ):
        day = date.fromisoformat(d)
        saved = service.archived_draft(db, day)
        if not saved:
            continue
        draft, _ = saved
        days += 1
        names = service._names(db, draft)
        for part in draft.parts:
            times = sorted(part.slots)
            where = {(w, t): l for t, a in part.result.assign.items() for l, w in a.items()}
            cov = {(t, p.label): p.covers for t, lay in part.slots.items() for p in lay.positions}
            for t1, t2 in zip(times, times[1:]):
                for (w, t), l1 in where.items():
                    l2 = where.get((w, t2)) if t == t1 else None
                    if l2 and l1 != l2:
                        full = solver.change_cost(cov[t1, l1], cov[t2, l2]) == solver.W_MOVE
                        moves.append((day, w, names[w], t2, l1, l2, full))
            for t, out in part.result.left_out.items():
                for w in out:
                    left_out[w] += 1
    return moves, left_out, days


def _style_header(ws, row=1):
    for c in ws[row]:
        c.font, c.alignment, c.fill = BOLD, CENTER, HEAD


def _autowidth(ws, first=26, rest=None):
    ws.column_dimensions["A"].width = first
    for i in range(2, ws.max_column + 1):
        ws.column_dimensions[get_column_letter(i)].width = rest or 14


def month_report(db, year, month, path):
    """Сохранить отчёт в path. -> текст сводки или None, если за месяц данных нет."""
    first = date(year, month, 1)
    last = date(year, month, calendar.monthrange(year, month)[1])
    rows = _rows(db, first, last)
    if not rows:
        return None
    repeats = _repeats(db, rows)
    moves, left_out, archive_days = _archive_moves(db, first, last)

    people = sorted({(r["wid"], r["name"]) for r in rows}, key=lambda x: x[1])
    shifts = Counter((r["wid"]) for r in {(r["wid"], r["day"]): r for r in rows}.values())
    kinds = Counter((r["wid"], r["kind"]) for r in rows)
    long_shifts = Counter()
    for (w, d), n in Counter((r["wid"], r["day"]) for r in rows).items():
        if n > 1:
            long_shifts[w] += 1
    rep_cnt = Counter(r["wid"] for r, *_ in repeats)
    full_moves = Counter(w for _, w, _, _, _, _, full in moves if full)
    reshapes = Counter(w for _, w, _, _, _, _, full in moves if not full)
    num_cnt = defaultdict(Counter)
    label_cnt = defaultdict(Counter)
    for r in rows:
        for n in r["covers"]:
            num_cnt[r["wid"]][n] += 1
        if r["covers"]:
            label_cnt[r["wid"]][r["label"]] += 1

    wb = openpyxl.Workbook()

    # 1. Сводка
    ws = wb.active
    ws.title = "Сводка"
    ws.append([f"Очередность позиций — {month_title(year, month)}"])
    ws["A1"].font = Font(bold=True, size=14)
    ws.append([
        f"Дней с данными: {len({r['day'] for r in rows})}; из них составлено и утверждено в боте: "
        f"{archive_days} (переходы и «без позиции» считаются только по ним)."
    ])
    ws.append([])
    ws.append([
        "Официант", "Смен", "Утро (поз. с 12:00)", "Вечер (поз. с 16:00)", "12-часовых смен",
        "Разных номеров", "Повторов", "Переходов в другую зону", "Изменений зоны (частично те же столы)",
        "Без позиции (раз)", "Чаще всего на",
    ])
    _style_header(ws, 4)
    for w, name in people:
        top = ", ".join(f"{l} ({n})" for l, n in label_cnt[w].most_common(3))
        ws.append([
            name, shifts[w], kinds[w, "morning"], kinds[w, "evening"], long_shifts[w],
            len(num_cnt[w]), rep_cnt[w], full_moves[w], reshapes[w], left_out[w], top,
        ])
        if rep_cnt[w]:
            ws.cell(ws.max_row, 7).fill = ORANGE
    _autowidth(ws, 26, 13)
    ws.column_dimensions["K"].width = 30
    ws.freeze_panes = "B5"

    # 2. Позиции: сколько раз на каждом номере
    ws = wb.create_sheet("Позиции")
    numbers = range(1, layouts.max_position() + 1)  # 1–13 (со схемой на 13)
    ws.append(["Официант"] + [f"№{n}" for n in numbers] + ["Всего"])
    _style_header(ws)
    for w, name in people:
        vals = [num_cnt[w][n] for n in numbers]
        ws.append([name] + [v or "" for v in vals] + [sum(vals)])
        mx = max(vals) if vals else 0
        for i, v in enumerate(vals, start=2):
            ws.cell(ws.max_row, i).alignment = CENTER
            if mx >= 3 and v == mx:
                ws.cell(ws.max_row, i).fill = ORANGE
    ws.append([])
    ws.append(["Склейка («3/4») засчитывается в каждый свой номер. Оранжевым — номер, на котором человек был чаще всего (от 3 раз)."])
    _autowidth(ws, 26, 7)
    ws.freeze_panes = "B2"

    # 3. По дням
    ws = wb.create_sheet("По дням")
    days = [first.replace(day=i) for i in range(1, last.day + 1)]
    ws.append(["Официант"] + [service.fmt_day(d) for d in days])
    _style_header(ws)
    cells = service.day_cells(
        db, [{"waiter_id": r["wid"], "day": r["day"], "kind": r["kind"], "label": r["label"]} for r in rows],
        first, last,
    )
    rep_keys = {(r["wid"], r["day"]) for r, *_ in repeats}
    for w, name in people:
        ws.append([name])
        for i, d in enumerate(days, start=2):
            if (w, d) in cells:
                c = service.put_day_cell(ws, ws.max_row, i, *cells[w, d])
                if (w, d) in rep_keys:
                    c.fill = ORANGE
    ws.append([])
    ws.append(["«утро 3/4→4, вечер 9» — позиции по порядку в течение дня; наведите на ячейку — будет по часам. "
               "Оранжевым — день с повтором позиции."])
    _autowidth(ws, 26, 20)
    ws.freeze_panes = "B2"

    # 4. Повторы
    ws = wb.create_sheet("Повторы")
    ws.append(["Дата", "Официант", "Смена", "Позиция", "Уже был(а) на ней", "Когда"])
    _style_header(ws)
    for r, prev_day, prev_label, shifts_back in sorted(repeats, key=lambda x: (x[0]["day"], x[0]["name"])):
        if prev_day == r["day"]:
            when = "в тот же день днём"
        else:
            back = "в прошлую смену" if shifts_back == 1 else f"{shifts_back} смены назад"
            when = f"{back} ({(r['day'] - prev_day).days} дн.)"
        ws.append([
            service.fmt_day(r["day"]), r["name"], "вечер (с 16:00)" if r["kind"] == "evening" else "день (с 12:00)",
            r["label"], prev_label or service.fmt_day(prev_day), when,
        ])
    if not repeats:
        ws.append(["Повторов за месяц нет 👍"])
    _autowidth(ws, 12, 18)
    ws.column_dimensions["B"].width = 26

    # 5. Переходы
    ws = wb.create_sheet("Переходы")
    ws.append(["Дата", "Официант", "С какого часа", "Было", "Стало", "Тип"])
    _style_header(ws)
    for day, w, name, t, l1, l2, full in sorted(moves, key=lambda x: (x[0], x[2], x[3])):
        ws.append([service.fmt_day(day), name, f"{t}:00", l1, l2, "другая зона" if full else "та же зона, другие границы"])
        if full:
            ws.cell(ws.max_row, 6).fill = ORANGE
    if not moves:
        ws.append(["Переходов нет (или за месяц нет росписей, утверждённых в боте)"])
    _autowidth(ws, 12, 16)
    ws.column_dimensions["B"].width = 26
    ws.column_dimensions["F"].width = 28

    wb.save(path)

    # сводка для сообщения
    def top(counter, n=5):
        return ", ".join(f"{dict(people)[w]} — {c}" for w, c in counter.most_common(n) if c) or "нет"

    return "\n".join([
        f"📊 Очередность — {month_title(year, month)}",
        f"Дней с данными: {len({r['day'] for r in rows})}, утверждено в боте: {archive_days}",
        f"Официантов: {len(people)}",
        "",
        f"Повторов позиции всего: {len(repeats)}",
        f"  больше всего: {top(rep_cnt)}",
        f"Переходов в другую зону за смену: {sum(full_moves.values())}",
        f"  больше всего: {top(full_moves)}",
        "",
        f"Подробно по каждому — в файле: сводка, позиции 1–{layouts.max_position()}, календарь, повторы, переходы.",
    ])


def months_with_data(db, limit=4):
    rows = db.con.execute(
        "SELECT DISTINCT substr(day, 1, 7) AS ym FROM assignments ORDER BY ym DESC LIMIT ?", (limit,)
    ).fetchall()
    return [(int(r["ym"][:4]), int(r["ym"][5:7])) for r in rows]
