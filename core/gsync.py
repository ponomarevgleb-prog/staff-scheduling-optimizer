"""Синхронизация с Google Таблицами.

  fetch()            — сетевая часть: прочитать оригиналы (можно в отдельном потоке, база не нужна);
  apply(db, data)    — записать прочитанное в базу (в основном потоке);
  push_payload(db)   — собрать из базы то, что пишется в рабочую таблицу (основной поток);
  push(payload)      — записать в рабочую таблицу (сеть, можно в отдельном потоке).
"""
import os
from datetime import date, datetime

from . import gsheets, planner, rotation_import, schedule_parser, service, staff


def sources():
    return {k: os.environ.get(k, "") for k in ("GS_SCHEDULE", "GS_ROTATION", "GS_WORK", "GS_MANAGERS")}


def fetch():
    src = sources()
    data = {}
    if src["GS_SCHEDULE"]:
        data["schedule"] = gsheets.schedule_rows(src["GS_SCHEDULE"])
    if src["GS_ROTATION"]:
        data["rotation"] = gsheets.rotation_rows(src["GS_ROTATION"])
    if src["GS_SCHEDULE"]:
        try:  # заявки — только для снимка, их сбой не мешает росписи
            data["requests"] = gsheets.schedule_rows(src["GS_SCHEDULE"], "Заявки")
        except Exception:
            pass
    if src["GS_MANAGERS"]:
        try:  # расписание менеджеров — дополнительное: его сбой не должен мешать росписи
            data["managers"] = gsheets.schedule_rows(src["GS_MANAGERS"], os.environ.get("GS_MANAGERS_TAB", "расписание"))
        except Exception as e:
            data["managers_error"] = f"{type(e).__name__}: {e}"
    return data


def apply(db, data):
    """-> короткий отчёт для менеджера."""
    lines = []
    if "schedule" in data:
        days, shifts, report = schedule_parser.parse_schedule_rows(data["schedule"])
        if days:
            db.replace_shifts(days, shifts)
            lines.append(
                f"расписание: {len(report.weeks)} нед., с {days[0]:%d.%m} по {days[-1]:%d.%m}"
            )
        else:
            lines.append("расписание: в таблице не нашёл заполненных недель")
    if "rotation" in data:
        entries, problems = rotation_import.import_rotation(db, rows=data["rotation"])
        last = max((e.day for e in entries), default=None)
        lines.append(
            f"очередность: {len(entries)} записей" + (f", последняя за {last:%d.%m}" if last else "")
            + (f", не распознано {len(problems)}" if problems else "")
        )
    if "requests" in data:
        for monday, block in planner.request_blocks(data["requests"]).items():
            if planner.read_requests(block, monday):  # пустой шаблон недели не затирает снимок
                db.save_requests(monday, block)
    if "managers" in data:
        shifts = staff.parse_managers_rows(data["managers"])
        db.replace_staff("managers", shifts)
        last = max((d for d, *_ in shifts), default=None)
        lines.append(f"менеджеры: {len(shifts)} смен" + (f", до {last:%d.%m}" if last else ""))
    if "managers_error" in data:
        lines.append(f"менеджеры: не прочитал ({data['managers_error'][:100]})")
    return "; ".join(lines)


def push_payload(db):
    """Что записать в рабочую таблицу: очередность бота («утро 3/4→4, вечер 9») + по часам."""
    rows = db.all_assignments()
    days = sorted({date.fromisoformat(r["day"]) for r in rows})
    people = sorted({(r["key"], r["waiter_id"], r["name"]) for r in rows})
    cells = service.day_cells(db, rows)
    table, notes = [], {}
    for i, (_, wid, name) in enumerate(people):
        row = [name]
        for j, d in enumerate(days):
            short, long = cells.get((wid, d), ("", None))
            row.append(short)
            if long:
                notes[i, j] = long
        table.append(row)
    return {"days": days, "rows": table, "notes": notes, "time": datetime.now()}


def push(payload):
    """Рабочая таблица в оформлении оригиналов: листы копируются вместе с дизайном."""
    src = sources()
    work = src["GS_WORK"]
    if not work:
        return
    if src["GS_ROTATION"]:
        gsheets.write_rotation_like_source(
            src["GS_ROTATION"], work, "Очередность (бот)", payload["days"], payload["rows"], payload["notes"], 0
        )
    else:  # без оригинала очередности — простая таблица
        header = ["Официант"] + [service.fmt_day(d) for d in payload["days"]]
        notes = {(i + 1, j + 1): t for (i, j), t in payload["notes"].items()}
        gsheets.write_table(work, "Очередность (бот)", header, payload["rows"], notes)
    if src["GS_SCHEDULE"]:
        gsheets.copy_tab(src["GS_SCHEDULE"], "Расписание", work, "Расписание (копия)", 1)
        try:
            gsheets.copy_tab(src["GS_SCHEDULE"], "Заявки", work, "Заявки (копия)", 2)
        except Exception:  # листа «Заявки» может не быть — не страшно
            pass
    info = [
        ["Рабочая таблица бота росписи"],
        [f"Обновлено: {payload['time']:%d.%m.%Y %H:%M}"],
        [""],
        ["«Очередность (бот)» — позиции каждого официанта по дням: «утро 3/4→4, вечер 9»."],
        ["Наведите на ячейку — будет по часам (за дни, составленные в боте)."],
        ["«Расписание (копия)», «Заявки (копия)» — копии оригиналов, обновляются автоматически."],
        ["Оригиналы бот только читает и не меняет."],
    ]
    ws = gsheets.ensure_tab(work, "Инфо", 20, 2)
    ws.clear()
    ws.update(info, "A1", value_input_option="RAW")
    # пустой «Лист1», созданный вместе с таблицей, больше не нужен
    sh = ws.spreadsheet
    for w in sh.worksheets():
        if w.title in ("Лист1", "Sheet1") and len(sh.worksheets()) > 1 and not any(w.get_all_values()):
            sh.del_worksheet(w)
