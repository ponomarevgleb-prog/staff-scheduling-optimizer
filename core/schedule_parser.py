"""Чтение листа «Расписание» (файл «расписание.xlsx»).

Формат листа: несколько недельных блоков. В строке заголовка блока в B..H стоят
ПН..ВС, в следующей строке — даты, ниже — фамилии в столбце A и смены в B..H:
«8-16», «10-22», «8-16 ДЕГА», «ОС 16-24», «отпуск» и т. п.
"""
import re
from dataclasses import dataclass, field
from datetime import date, datetime

import openpyxl

from . import names

DAY_HDR = ["ПН", "ВТ", "СР", "ЧТ", "ПТ", "СБ", "ВС"]
TIME_RE = re.compile(r"(\d{1,2})(?::\d\d)?\s*[-–—]\s*(\d{1,2})(?::\d\d)?")
OFF_WORDS = ("отпуск", "больничн")


@dataclass
class ScheduleReport:
    weeks: list = field(default_factory=list)  # [(понедельник, кол-во людей, кол-во смен)]
    notes: list = field(default_factory=list)  # [(день, имя, ячейка)] — смены с пометками
    unclear: list = field(default_factory=list)  # [(день, имя, ячейка)] — без времени


def parse_cell(value):
    """Ячейка -> (start, end, note) или None для пустой.

    start/end = None, если времени нет («отпуск», «ДЕГА»).
    """
    if value is None:
        return None
    raw = names.clean(value)
    if not raw:
        return None
    m = TIME_RE.search(raw)
    if not m:
        return None, None, raw
    start, end = int(m.group(1)), int(m.group(2))
    if end == 0:
        end = 24
    note = (raw[: m.start()] + " " + raw[m.end():]).strip(" /,;-")
    return start, end, names.clean(note)


def _as_date(v):
    if isinstance(v, datetime):
        return v.date()
    if isinstance(v, date):
        return v
    return None


def _schedule_sheet(wb):
    if "Расписание" in wb.sheetnames:
        return wb["Расписание"]
    for ws in wb.worksheets:
        for row in ws.iter_rows(min_col=2, max_col=8, max_row=40, values_only=True):
            if [str(v).strip().upper() if v else "" for v in row] == DAY_HDR:
                return ws
    raise ValueError("Не нашёл лист с расписанием (строка ПН…ВС в столбцах B–H)")


def parse_schedule(path):
    """Excel-файл -> (days, shifts, report), см. parse_schedule_rows."""
    wb = openpyxl.load_workbook(path, data_only=True)
    ws = _schedule_sheet(wb)
    return parse_schedule_rows([list(r) for r in ws.iter_rows(values_only=True)])


def parse_schedule_rows(rows):
    """Строки листа «Расписание» (Excel или Google) -> (days, shifts, report);
    shifts = [(day, name, start, end, note, raw)].

    Смены без времени (отпуск, больничный, «ДЕГА» без часов) в shifts не попадают —
    такой человек в этот день в зал не выходит; они перечислены в report.unclear.
    """
    def cell(r, c):  # r, c — с 1, как в Excel
        row = rows[r - 1] if 0 < r <= len(rows) else []
        return row[c - 1] if 0 < c <= len(row) else None

    max_row = len(rows)
    header_rows = [
        r for r in range(1, max_row + 1)
        if [str(cell(r, c) or "").strip().upper() for c in range(2, 9)] == DAY_HDR
    ]
    days, shifts, report = [], [], ScheduleReport()
    by_week = {}
    for i, hr in enumerate(header_rows):
        dates = [_as_date(cell(hr + 1, c)) for c in range(2, 9)]
        if not all(dates):
            continue
        end_row = header_rows[i + 1] - 1 if i + 1 < len(header_rows) else max_row
        week_shifts, people = [], set()
        for r in range(hr + 2, end_row + 1):
            name = cell(r, 1)
            # официант — это «Фамилия Имя»; служебные строки («Помощь», заметки) пропускаем
            if not isinstance(name, str) or len(names.clean(name).split(" ")) < 2:
                continue
            for c, d in zip(range(2, 9), dates):
                raw = cell(r, c)
                parsed = parse_cell(raw)
                if parsed is None:
                    continue
                start, end, note = parsed
                if start is None:
                    report.unclear.append((d, names.clean(name), names.clean(raw)))
                    continue
                if note:
                    report.notes.append((d, names.clean(name), names.clean(raw)))
                week_shifts.append((d, names.clean(name), start, end, note, names.clean(raw)))
                people.add(names.key(name))
        if not week_shifts:
            continue  # пустой шаблон недели
        # одна и та же неделя может встретиться дважды («В РАБОТЕ» и «ГОТОВО») —
        # берём более заполненный блок
        if dates[0] in by_week and len(by_week[dates[0]][2]) >= len(week_shifts):
            continue
        by_week[dates[0]] = (dates, len(people), week_shifts)
    for monday in sorted(by_week):
        dates, n_people, week_shifts = by_week[monday]
        report.weeks.append((monday, n_people, len(week_shifts)))
        days.extend(dates)
        shifts.extend(week_shifts)
    report.notes = [n for n in report.notes if n[0] in days]
    report.unclear = [n for n in report.unclear if n[0] in days]
    return days, shifts, report
