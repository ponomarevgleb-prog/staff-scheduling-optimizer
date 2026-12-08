"""Вымышленные данные для демо: 24 официанта, 8 недель истории смен и позиций, заявки на следующую неделю.

    python demo/generate_demo_data.py            -> demo/demo.db

Ничего реального: имена придуманы, смены и пожелания — из генератора случайных чисел с фиксированным зерном.
"""
import random
import sys
from datetime import date, datetime, timedelta
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from core import planner  # noqa: E402
from core.db import DB  # noqa: E402
from demo.simulation import random_draft  # noqa: E402

DB_PATH = ROOT / "demo" / "demo.db"
WEEKS_BACK = 8
SIM_DAYS = 14          # последние две недели истории достраивает симуляция (run_demo.py)
NAMES = ["Абрикосов Юлий", "Васильков Тимур", "Грушина Вера", "Дубравин Лев", "Ежевикин Марк", "Жасминова Ника",
         "Земляникин Пётр", "Ивушкина Ася", "Калинина Рита", "Клёнов Фёдор", "Ландышева Инна", "Малинин Ян",
         "Незабудкин Клим", "Облепихин Гордей", "Подснежников Егор", "Рябинкина Лида", "Сиренева Злата", "Тополев Борис",
         "Укропов Семён", "Фиалкова Нина", "Хмелев Роман", "Черешнин Вадим", "Шиповников Денис", "Яблонева Клара"]
# сколько людей на каждую смену по дням недели (Пн…Вс): (8-16, 8-20, 10-22, 12-24, 16-24)
QUOTAS = [(6, 1, 1, 1, 5), (6, 1, 1, 1, 5), (6, 1, 2, 1, 6), (6, 1, 2, 1, 6), (7, 1, 2, 2, 7), (7, 1, 2, 2, 7), (7, 1, 1, 1, 6)]
SHIFTS = [(8, 16), (8, 20), (10, 22), (12, 24), (16, 24)]


def make_week(rnd, monday, closed):
    """Расписание недели: у каждого 5 смен; закрыл в 24:00 — назавтра не с 8:00."""
    need = [sum(q) for q in QUOTAS]
    left = {n: 5 for n in NAMES}
    rows = []
    for d in range(7):
        days_left = 7 - d
        # первыми выходят те, кому иначе не набрать 5 смен
        order = sorted(NAMES, key=lambda n: (-(left[n] / days_left), rnd.random()))
        today = [n for n in order if left[n] > 0][:need[d]]
        must = [n for n in order if left[n] >= days_left and n not in today]
        today = (must + today)[:max(need[d], len(must))]
        pool = [s for s, k in zip(SHIFTS, QUOTAS[d]) for _ in range(k)]
        while len(pool) < len(today):
            pool.append((16, 24))
        late = [s for s in pool if s[0] != 8]
        early = [s for s in pool if s[0] == 8]
        rnd.shuffle(today)
        today.sort(key=lambda n: n not in closed)      # вчера закрывали — выбирают из поздних смен
        rnd.shuffle(late)
        queue = late + early
        now_closed = set()
        for n, s in zip(today, queue):
            left[n] -= 1
            rows.append((monday + timedelta(days=d), n, s[0], s[1], "", f"{s[0]}-{s[1]}"))
            if s[1] == 24:
                now_closed.add(n)
        closed = now_closed
    return rows, closed


def make_requests(rnd, monday):
    """Заявки на неделю в том же виде, что и лист таблицы: ячейки по дням + комментарий с очередью на выходной.
    Пятница–воскресенье нужны почти всем — выполнить всё невозможно, решателю приходится выбирать."""
    dates = [datetime.combine(monday + timedelta(days=i), datetime.min.time()) for i in range(7)]
    rows = [["", "ОФИЦИАНТЫ"], ["", *planner.DAYS], ["", *dates]]
    queue = [0] * 7
    for n in NAMES:
        days = set()
        while len(days) < 2:
            days.add(rnd.choices(range(7), weights=[2, 2, 2, 2, 3, 5, 5])[0])
        comment = []
        cells = [""] * 7
        for d in sorted(days):
            queue[d] += 1
            cells[d] = "вых"
            comment.append(f"{planner.DAYS[d].capitalize()} вых {queue[d]}")
        for d in rnd.sample([d for d in range(7) if d not in days], 4):
            s = rnd.choices(SHIFTS, weights=[5, 1, 2, 1, 4])[0]
            cells[d] = f"{s[0]}-{s[1]}"
        extra = rnd.choices(["", "без двенашек", "двенашка в будни", "без вечеров"], weights=[8, 2, 1, 1])[0]
        rows.append([n, *cells, ", ".join(comment + ([extra] if extra else []))])
    return rows


def generate(path=DB_PATH, today=None, seed=7):
    today = today or date.today()
    monday = today - timedelta(days=today.weekday())
    path = Path(path)
    path.unlink(missing_ok=True)
    db = DB(path)
    rnd = random.Random(seed)
    closed = set()
    for w in range(-WEEKS_BACK, 1):                    # 8 прошлых недель + текущая
        start = monday + timedelta(days=7 * w)
        rows, closed = make_week(rnd, start, closed)
        db.replace_shifts([start + timedelta(days=i) for i in range(7)], rows)
    nxt = monday + timedelta(days=7)
    db.save_requests(nxt, make_requests(rnd, nxt))
    # позиции до внедрения: расстановка «как получится» — с неё начинает оптимизатор
    day = monday - timedelta(days=7 * WEEKS_BACK)
    while day < today - timedelta(days=SIM_DAYS):
        draft = random_draft(db, day, rnd)
        for part in draft.parts:
            for wid, (label, covers) in part.main_labels().items():
                db.set_assignment(day, wid, part.period.kind, label, covers, "manual")
        day += timedelta(days=1)
    db.con.commit()
    return db, monday


if __name__ == "__main__":
    db, monday = generate()
    count = lambda t: db.con.execute(f"SELECT count(*) FROM {t}").fetchone()[0]  # noqa: E731
    print(f"{DB_PATH}: официантов {count('waiters')}, смен {count('shifts')}, записей о позициях {count('assignments')}")
