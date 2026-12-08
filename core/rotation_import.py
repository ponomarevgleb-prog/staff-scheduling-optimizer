"""Импорт старой очередности («Очередность росписи позиций.xlsx»).

Строка 3 — даты, столбец A — официанты. В ячейках записи вида:
  9          — утренняя позиция 9
  в1         — вечерняя позиция в1
  2\\3\\4-в1  — утром склейка 2/3/4, вечером в1
  3/4        — Excel превратил это в дату «3 апреля»; «8/9/10» — в «8 сентября 2010»
  d2         — описка (латинская d на месте «в»)
Для блокировки учитываются все номера склейки.
"""
import re
from dataclasses import dataclass, field
from datetime import date, datetime

import openpyxl

from . import layouts, names

MAX_MORNING = layouts.max_position()  # 13 — с появлением схемы на 13 человек
MAX_EVENING = 9
TOKEN_RE = re.compile(r"в\s*(\d+)|в|(\d+)")


@dataclass
class Entry:
    name: str
    day: date
    morning: list = field(default_factory=list)  # номера утренних позиций
    evening: list = field(default_factory=list)  # номера вечерних позиций (без «в»)
    evening_worked: bool = False  # «в» без номера — вечер был, позиция неизвестна
    raw: str = ""


def parse_value(v):
    """-> (morning, evening, evening_worked, problem|None)."""
    if isinstance(v, datetime):
        nums = [v.day, v.month]
        if v.year < 2020:  # «8/9/10» -> 2010-09-08
            nums.append(v.year % 100)
        return nums, [], False, None
    if isinstance(v, (int, float)):
        n = int(v)
        if 1 <= n <= MAX_MORNING:
            return [n], [], False, None
        return [], [], False, "непонятное число"
    s = str(v).strip().lower()
    if not s:
        return [], [], False, None
    if "стол" in s:
        return [], [], False, "указан стол, а не позиция"
    s = re.sub(r"[db](?=\s*\d)", "в", s)  # d2 -> в2 (раскладка)
    # Google превращает склейки в даты и показывает их с годом: «7/12» -> «7/12/2026»,
    # «2/3/4» -> «2/3/2004». Год вокруг текущего — дописан Google, убираем;
    # иначе последние две цифры года — это третий номер склейки.
    s = re.sub(r"(?<!\d)(19|20)(\d\d)(?!\d)",
               lambda m: "" if 2024 <= int(m.group(0)) <= 2027 else str(int(m.group(2))), s)
    morning, evening, worked, problem = [], [], False, None
    for m in TOKEN_RE.finditer(s):
        if m.group(0).startswith("в"):
            worked = True
            digits = m.group(1)
            if not digits:
                continue
            n = int(digits)
            if n > MAX_EVENING and len(digits) > 1:  # «в51» -> в5 и 1
                evening.append(int(digits[0]))
                morning.append(int(digits[1:]))
            else:
                evening.append(n)
        else:
            morning.append(int(m.group(2)))
    bad = [n for n in morning if not 1 <= n <= MAX_MORNING]
    if bad:
        problem = f"номера вне 1–{MAX_MORNING}: " + ", ".join(map(str, bad))
        morning = [n for n in morning if 1 <= n <= MAX_MORNING]
    if not morning and not worked and not problem:
        problem = "не распознано"
    return morning, evening, worked, problem


def label(nums, prefix=""):
    seen = []
    for n in nums:
        if n not in seen:
            seen.append(n)
    return "/".join(f"{prefix}{n}" for n in seen)


def parse_rotation(path):
    """Excel-файл -> (entries, problems), см. parse_rotation_rows."""
    wb = openpyxl.load_workbook(path, data_only=True)
    return parse_rotation_rows([list(r) for r in wb.active.iter_rows(values_only=True)])


def parse_rotation_rows(rows):
    """Строки листа очередности (Excel или Google) -> (entries, problems);
    problems = [(день, имя, значение, причина)]."""
    def cell(r, c):  # r, c — с 1, как в Excel
        row = rows[r - 1] if 0 < r <= len(rows) else []
        return row[c - 1] if 0 < c <= len(row) else None

    max_row, max_col = len(rows), max((len(r) for r in rows), default=0)
    header_row = None
    for r in range(1, 11):
        if sum(isinstance(cell(r, c), datetime) for c in range(2, 12)) >= 5:
            header_row = r
            break
    if header_row is None:
        raise ValueError("Не нашёл строку с датами в файле очередности")
    cols = {
        c: cell(header_row, c).date()
        for c in range(2, max_col + 1)
        if isinstance(cell(header_row, c), datetime)
    }
    entries, problems = [], []
    for r in range(header_row + 1, max_row + 1):
        name = cell(r, 1)
        if not isinstance(name, str) or not name.strip():
            continue
        for c, d in cols.items():
            v = cell(r, c)
            if v is None or (isinstance(v, str) and not v.strip()):
                continue
            morning, evening, worked, problem = parse_value(v)
            raw = v.strftime("%d/%m") if isinstance(v, datetime) else names.clean(v)
            if problem:
                problems.append((d, names.clean(name), raw, problem))
            if morning or worked:
                entries.append(Entry(names.clean(name), d, morning, evening, worked, raw))
    return entries, problems


def import_rotation(db, path=None, rows=None):
    """Загрузить историю в базу (из файла или готовых строк Google-таблицы).

    Дни, утверждённые в боте, не трогаются целиком: там главная — роспись бота.
    """
    entries, problems = parse_rotation_rows(rows) if rows is not None else parse_rotation(path)
    bot_days = {d for (d,) in db.con.execute("SELECT day FROM archive")}
    entries = [e for e in entries if e.day.isoformat() not in bot_days]
    problems = [p for p in problems if p[0].isoformat() not in bot_days]
    with db.con:
        for e in entries:
            wid = db.waiter_id(e.name)
            if e.morning:
                db.set_assignment(e.day, wid, "morning", label(e.morning), e.morning, "import", overwrite_bot=False)
            if e.evening_worked:
                db.set_assignment(
                    e.day, wid, "evening", label(e.evening, "в") or "в", e.evening, "import", overwrite_bot=False
                )
    return entries, problems
