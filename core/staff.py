"""Расписания других подразделений (пока — менеджеры зала из отдельной таблицы, лист «расписание»).

Формат листа менеджеров: недельные блоки. В строке заголовка блока в C..I стоят даты,
ниже строка «пн..вс», дальше люди: имя в столбце B, смены в C..I. Внутри блока группы
отмечены строкой-меткой «мз» (менеджеры зала) и «мс» (менеджеры стойки); над «мз» —
управляющий. Берём только «мз»: от метки до пустой строки или до «мс».

В ячейке учитываются только часы («8-16», «10.40-18», «7-15/Дегуст 16-19»);
подписи («Дегуст», «ИНВ», «ОС», «дежурный») — не важны.
"""
import re
from datetime import date, datetime

from . import names

HOURS_RE = re.compile(r"(\d{1,2})(?:[.:](\d{2}))?\s*[-–—]\s*(\d{1,2})(?:[.:](\d{2}))?")
SECTION = "мз"
OTHER_SECTIONS = ("мс",)
NAME_NOISE = re.compile(r"\b(дежурн\w*)\b", re.IGNORECASE)


def parse_hours(text):
    """«7-15/Дегуст 16-19» -> [(420, 900), (960, 1140)] — минуты от начала дня."""
    out = []
    for m in HOURS_RE.finditer(str(text or "")):
        h1, m1, h2, m2 = int(m.group(1)), int(m.group(2) or 0), int(m.group(3)), int(m.group(4) or 0)
        start, end = h1 * 60 + m1, h2 * 60 + m2
        if end == 0:
            end = 24 * 60
        if h1 > 24 or h2 > 24 or m1 > 59 or m2 > 59 or end <= start:
            continue
        out.append((start, end))
    return out


def fmt_time(minutes):
    h, m = divmod(minutes, 60)
    return f"{h}:{m:02d}" if m else str(h)


def fmt_hours(spans):
    return ", ".join(f"{fmt_time(a)}-{fmt_time(b)}" for a, b in spans)


def _as_date(v):
    if isinstance(v, datetime):
        return v.date()
    if isinstance(v, date):
        return v
    return None


def _text(v):
    return str(v).strip() if v is not None else ""


def parse_managers_rows(rows):
    """Строки листа -> [(day, имя, start, end, «8-16»)] — только менеджеры зала.

    start/end — начало первой и конец последней смены дня (для «кто на месте»)."""
    out = []
    dates = None
    section = None
    for row in rows:
        row = list(row) + [None] * (9 - len(row))
        ds = [_as_date(v) for v in row[2:9]]
        if sum(d is not None for d in ds) >= 5:  # заголовок недели
            dates, section = ds, None
            continue
        if dates is None:
            continue
        cells = [_text(v) for v in row]
        if not any(cells):
            if section == SECTION:
                section = "after"  # пустая строка закрывает группу «мз»
            continue
        name = cells[1]
        marks = {c.lower() for c in cells if c}
        if not name and SECTION in marks:
            section = SECTION
            continue
        if not name and marks & set(OTHER_SECTIONS):
            section = "other"
            continue
        if section != SECTION or not name:
            continue
        name = names.clean(NAME_NOISE.sub("", name))
        if not name:
            continue
        for d, cell in zip(dates, row[2:9]):
            spans = parse_hours(_text(cell))
            if d and spans:
                out.append((d, name, spans[0][0], spans[-1][1], fmt_hours(spans)))
    return out
