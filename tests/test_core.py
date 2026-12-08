import copy
from types import SimpleNamespace
import sys
from datetime import date, datetime, timedelta
from pathlib import Path

import openpyxl
import pytest

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from core import layouts, rotation_import, schedule_parser, service, solver, stats  # noqa: E402
from core.db import DB  # noqa: E402


@pytest.mark.parametrize(
    "cell, expected",
    [
        ("8-16", (8, 16, "")),
        ("16-24", (16, 24, "")),
        ("8-16 ДЕГА", (8, 16, "ДЕГА")),
        ("ОС 16-24", (16, 24, "ОС")),
        ("8-16/корп", (8, 16, "корп")),
        ("отпуск", (None, None, "отпуск")),
        ("16-0", (16, 24, "")),
        (None, None),
        ("  ", None),
    ],
)
def test_parse_cell(cell, expected):
    assert schedule_parser.parse_cell(cell) == expected


@pytest.mark.parametrize(
    "value, morning, evening, worked",
    [
        (9.0, [9], [], False),
        ("в1", [], [1], True),
        ("2\\3\\4-в1", [2, 3, 4], [1], True),
        ("в3/9/10", [9, 10], [3], True),
        ("d2", [], [2], True),
        ("7-12-в4", [7, 12], [4], True),
        ("в", [], [], True),
        (datetime(2026, 4, 3), [3, 4], [], False),      # «3/4», превращённое в дату
        (datetime(2010, 9, 8), [8, 9, 10], [], False),  # «8/9/10»
        # Google показывает такие «даты» с годом
        ("7/12/2026", [7, 12], [], False),
        ("2/3/2004", [2, 3, 4], [], False),
        ("1/5/2006", [1, 5, 6], [], False),
        ("03.04.2026/", [3, 4], [], False),
        ("13", [13], [], False),          # позиция 13 — со схемой на 13 человек
        (13.0, [13], [], False),
        ("13/12", [13, 12], [], False),
    ],
)
def test_parse_rotation_value(value, morning, evening, worked):
    m, e, w, problem = rotation_import.parse_value(value)
    assert (m, e, w, problem) == (morning, evening, worked, None)


def test_rotation_value_problems():
    assert rotation_import.parse_value("Стол 56/57")[3]
    assert rotation_import.parse_value("28\\63")[3]


def test_layouts_are_merges_of_12():
    lays = layouts.load("morning")
    assert set(range(3, 13)) <= set(lays)
    for size, lay in lays.items():
        assert len(lay.positions) == size
        covered = set().union(*(p.covers for p in lay.positions))
        expected = set(range(1, max(12, size) + 1))  # схема на 13 — позиции 1–13
        assert covered == expected, f"схема {size} покрывает не все позиции"


def _people(n, times, history=None):
    return [solver.Person(i, f"P{i}", set(times), (history or {}).get(i, [])) for i in range(n)]


def test_solver_avoids_last_three_shifts():
    lays = layouts.load("morning")
    # каждый был на позиции i+1 все последние 3 смены — это должно быть запрещено
    hist = {i: [{i + 1}, {(i + 1) % 12 + 1}, {(i + 2) % 12 + 1}] for i in range(12)}
    res = solver.solve(_people(12, [12], hist), {12: lays[12]})
    assert not res.repeats
    for label, wid in res.assign[12].items():
        assert int(label) not in {h for s in hist[wid] for h in s}


def test_solver_keeps_people_in_their_zone():
    lays = layouts.load("morning")
    people = _people(12, [12])
    for p in people[:10]:
        p.times = {10, 12}
    res = solver.solve(people, {10: lays[10], 12: lays[12]})
    assert not res.moves
    main = {wid: label for label, wid in res.assign[12].items()}
    by10 = lays[10].by_label()
    for label, wid in res.assign[10].items():
        assert int(main[wid]) in by10[label].covers


class FakeDB:
    """Расписание одного дня: [(start, end)]."""

    def __init__(self, shifts):
        self.rows = [{"waiter_id": i, "start": s, "end": e} for i, (s, e) in enumerate(shifts)]

    def shifts_on(self, day):
        return self.rows


def test_auto_counts_from_schedule():
    # к 8:00 — 6, к 10:00 — 7, к 12:00 — 10, вечерние не считаются
    shifts = [(8, 16)] * 6 + [(10, 22)] + [(12, 24)] * 3 + [(16, 24)] * 4
    counts, avail, notes = service.auto_counts(FakeDB(shifts), date(2026, 9, 29))
    assert avail == {8: 6, 10: 7, 12: 10}
    assert counts == {8: 6, 10: 7, 12: 10}
    assert not notes


def test_auto_counts_same_people_and_limits():
    # с 10 и с 12 те же люди -> одна роспись с 10:00; к 8:00 двое -> схемы нет
    shifts = [(8, 16)] * 2 + [(10, 22)] * 5
    counts, avail, notes = service.auto_counts(FakeDB(shifts), date(2026, 9, 29))
    assert counts == {10: 7}
    assert len(notes) == 1 and "8:00" in notes[0]
    # людей ровно на самую большую схему -> она, без предупреждений
    biggest = max(layouts.load("morning"))
    counts, _, notes = service.auto_counts(FakeDB([(12, 24)] * biggest), date(2026, 9, 29))
    assert counts == {12: biggest} and not notes
    # больше -> самая большая схема и предупреждение «кто-то без позиции»
    counts, _, notes = service.auto_counts(FakeDB([(12, 24)] * (biggest + 2)), date(2026, 9, 29))
    assert counts == {12: biggest} and notes


def test_auto_counts_evening():
    # 12-часовые смены работают и вечером; 8-16 вечером нет
    shifts = [(8, 16)] * 5 + [(8, 20)] * 3 + [(10, 22)] * 2 + [(12, 24)] + [(16, 24)] * 4
    counts, avail, _ = service.auto_counts(FakeDB(shifts), date(2026, 9, 29), service.EVENING.times)
    assert avail == {16: 10, 20: 7, 22: 5}
    assert counts == {16: 10, 20: 7, 22: 5}


def test_day_times_off_grid_arrivals_and_departures():
    # пришли в 9, 11, 14; ушли в 15 и 23 — на каждый такой час своя роспись
    shifts = [(8, 16)] * 4 + [(9, 16)] + [(11, 23)] + [(14, 24)] + [(8, 15)] + [(16, 24)] * 3
    db = FakeDB(shifts)
    day = date(2026, 9, 29)
    assert service.day_times(db, day, service.MORNING) == (8, 9, 10, 11, 12, 14, 15)
    assert service.day_times(db, day, service.EVENING) == (16, 20, 22, 23)
    counts, avail, _ = service.auto_counts(db, day, service.day_times(db, day, service.MORNING))
    # 10:00 и 12:00 — тот же состав, что и раньше, отдельной росписи не будет
    assert avail == {8: 5, 9: 6, 10: 6, 11: 7, 12: 7, 14: 8, 15: 7}
    assert counts == {8: 5, 9: 6, 11: 7, 14: 8, 15: 7}
    # обычный день — часы прежние
    plain = FakeDB([(8, 16)] * 6 + [(12, 24)] * 4)
    assert service.day_times(plain, day, service.MORNING) == service.MORNING.times
    assert service.day_times(plain, day, service.EVENING) == service.EVENING.times


def test_managers_sheet_only_hall_managers_and_hours():
    from datetime import datetime as dt
    from core import staff

    def week(monday):
        return [None, None] + [dt(2026, 10, monday + i) for i in range(7)]

    rows = [
        week(5),
        [None, None, "пн", "вт", "ср", "чт", "пт", "сб", "вс"],
        [None, "Ольга", None, None, None, None, None, None, "16-24 Лаврова Анна"],  # управляющий — не берём
        [None, None, "мз"],
        [None, "Павел ", "Дегуст 16-19", "8-16", None, None, None, "8-19 Дегуст", "8-16"],
        [None, "Елена дежурный", None, "10.40-18", "инв", "10-18 ОС", " ОС 16-24"],
        [None, "Светлана", "7-15/Дегуст 16-19", "off"],
        [],  # пустая строка — конец «мз»
        [None, "Марина", None, "7-19"],  # менеджер стойки без метки
        [None, None, "мс"],
        [None, "Игорь", "7-19"],
    ]
    got = {(d.day, n): h for d, n, s, e, h in staff.parse_managers_rows(rows)}
    assert got == {
        (5, "Павел"): "16-19", (6, "Павел"): "8-16", (10, "Павел"): "8-19", (11, "Павел"): "8-16",
        (6, "Елена"): "10:40-18", (8, "Елена"): "10-18", (9, "Елена"): "16-24",
        (5, "Светлана"): "7-15, 16-19",
    }
    assert staff.parse_hours("7-15/Дегуст 16-19") == [(420, 900), (960, 1140)]
    assert staff.parse_hours("16-0") == [(960, 1440)]


def test_reminder_recipients(tmp_path):
    from core import reminders

    db = DB(tmp_path / "r.db")
    today, tomorrow = date(2026, 10, 7), date(2026, 10, 8)
    tg = reminders.parse_tg_map("Ирина=1 000 001, Светлана=1000002,Елена=1000003,Павел=1000004")
    assert tg["ирина"] == 1000001 and len(tg) == 4
    h = 60
    db.replace_staff("managers", [
        (today, "Елена", 8 * h, 16 * h, "8-16"),
        (today, "Ирина", 16 * h, 24 * h, "16-24"),
        (today, "Дарья", 16 * h, 24 * h, "16-24"),     # нет в списке — не пишем никогда
        (tomorrow, "Дарья", 7 * h, 15 * h, "7-15"),
        (tomorrow, "Павел", 8 * h, 16 * h, "8-16"),
        (tomorrow, "Светлана", 10 * h, 18 * h, "10-18"),
    ])
    # вечером — тому, кто до закрытия (Дарья тоже до 24, но её нет в списке)
    assert reminders.evening_recipients(db, today, tg)[0] == [1000001]
    # утром — кто выходит с 8 (Дарья с 7, но её нет в списке)
    assert reminders.morning_recipients(db, tomorrow, tg)[0] == [1000004]
    # составлял роспись на завтра, но не утвердил — ему, а не тому, кто до закрытия
    db.add_event("draft", 1000002, "Svetlana", tomorrow, "")
    assert reminders.evening_recipients(db, today, tg)[0] == [1000002]
    # составляла Дарья (её нет в списке) — снова по расписанию
    db.add_event("draft", 1000005, "Дарья", tomorrow, "")
    assert reminders.evening_recipients(db, today, tg)[0] == [1000001]
    # никого до 24 — тому, кто уходит позже всех; нет менеджеров — пусто (бот напишет владельцу)
    assert reminders.evening_recipients(db, tomorrow, tg)[0] == [1000002]
    assert reminders.morning_recipients(db, date(2026, 10, 9), tg)[0] == []
    assert not reminders.is_approved(db, tomorrow)


def test_merge_waiter_typo(tmp_path):
    db = DB(tmp_path / "m.db")
    real = db.waiter_id("Дардунов Антон", prefer_name=True)
    typo = db.waiter_id("Далунов Антоша", prefer_name=True)
    assert typo != real  # опечатка слишком непохожа — бот заводит «нового»
    assert db.similar_names(typo)[0] == (real, "Дардунов Антон")
    d = date(2026, 10, 12)
    db.replace_shifts([d], [(d, "Далунов Антоша", 8, 16, "", "8-16")])
    db.con.execute("INSERT INTO assignments VALUES (?, ?, 'morning', '5', '[5]', 'bot')", (d.isoformat(), typo))
    db.save_archive(d, {"day": d.isoformat(), "notes": [], "names": {str(typo): "Далунов Антоша"},
                        "parts": [{"kind": "morning", "main_time": 12, "slots": {}, "assign": {"12": {"5": typo}},
                                   "left_out": {}, "moves": [[typo, 12]], "repeats": []}]})
    assert db.merge_waiter(typo, real) == 2
    assert [h for _, h in db.history(real, date(2026, 10, 13))] == [[{5}]]
    data = db.load_archive(d)[0]
    assert data["parts"][0]["assign"]["12"]["5"] == real and data["names"] == {str(real): "Дардунов Антон"}
    # опечатка запомнена: при следующем обновлении расписания — тот же человек, имя не портится
    assert db.waiter_id("Далунов Антоша", prefer_name=True) == real
    assert db.waiter_names()[real] == "Дардунов Антон"
    # поиск по фамилии: по ключу, по запомненной опечатке и по тому, как имя видят менеджеры
    db.con.execute("UPDATE waiters SET name='Дарунов Антон' WHERE id=?", (real,))
    for typed in ("Дардунов", "далунов", "Дарунов", "Дару"):
        assert [r["id"] for r in db.find_waiter(typed)] == [real], typed


def test_requests_snapshot(tmp_path):
    from datetime import datetime as dt
    from core import planner

    def block(title, monday, people):
        dates = [dt(2026, 10, monday) + timedelta(days=i) for i in range(7)]
        return [["В РАБОТЕ", title], [None, *planner.DAYS], [None, *dates], *people]

    rows = (block("ОФИЦИАНТЫ", 19, [["Иванов Иван", "8-16", "вых", None, None, None, None, None, "Вт вых 1"]])
            + block("ОФИЦИАНТЫ ЧЕРНОВИК", 19, [["Иванов Иван", "16-24"]])
            + block("ОФИЦИАНТЫ", 26, [["Петров Пётр", None, "12-24"]]))
    blocks = planner.request_blocks(rows)
    assert sorted(blocks) == [date(2026, 10, 19), date(2026, 10, 26)]  # черновик пропущен
    db = DB(tmp_path / "q.db")
    db.save_requests(date(2026, 10, 19), blocks[date(2026, 10, 19)])
    people = planner.read_requests(db.load_requests(date(2026, 10, 19)), date(2026, 10, 19))
    assert [p.name for p in people] == ["Иванов Иван"]
    assert people[0].req[0] == ("shift", (8, 16)) and people[0].req[1] == ("off", 1)
    assert db.load_requests(date(2026, 10, 12)) is None


def test_text_commands(tmp_path):
    from core import commands

    db = DB(tmp_path / "c.db")
    day = date(2026, 10, 20)
    surnames = ["Киселев Даниил", "Рябинина Дарья", "Иванов Иван", "Петрова Анна", "Сидоров Олег",
                "Орлова Ирина", "Зайцев Пётр", "Белова Ольга", "Гусев Илья", "Котова Вера", "Лебедев Юрий",
                "Морозова Яна"]
    db.replace_shifts([day], [(day, n, 8, 16, "", "8-16") for n in surnames])
    names = db.waiter_names()
    wid = {n.split()[0]: i for i, n in names.items()}
    draft = service.make_auto_draft(db, day)

    p = commands.parse("поменяй Киселева и Рябинину с 8", names)
    assert (p.kind, p.people, p.time) == ("swap", [wid["Киселев"], wid["Рябинина"]], 8)
    assert commands.parse("роспись на 30.09", names) is None
    assert commands.parse("завтра", names) is None
    p = commands.parse("Киселёв на 5 с 8", names)
    assert (p.kind, p.label, p.time) == ("put", "5", 8)
    p = commands.parse("позиция 7 пустая", names)
    assert (p.kind, p.label, p.time) == ("empty", "7", None)
    p = commands.parse("переделай с 8 на 10 человек без Иванова и Петровой", names)
    assert (p.kind, p.size, p.time, p.exclude) == ("resize", 10, 8, [wid["Иванов"], wid["Петрова"]])
    with pytest.raises(commands.CommandError):
        commands.parse("переделай на 10 человек", names)

    where = lambda d, w: next((l for l, x in d.parts[0].result.assign[8].items() if x == w), None)  # noqa: E731
    a, b = where(draft, wid["Киселев"]), where(draft, wid["Рябинина"])
    commands.apply(db, draft, commands.parse("поменяй Киселева и Рябинину", names))
    assert (where(draft, wid["Киселев"]), where(draft, wid["Рябинина"])) == (b, a)

    holder = draft.parts[0].result.assign[8]["5"]
    mine = where(draft, wid["Иванов"])
    commands.apply(db, draft, commands.parse("Иванов на 5", names))
    assert where(draft, wid["Иванов"]) == "5"
    if holder != wid["Иванов"]:
        assert where(draft, holder) == mine  # кто стоял на 5 — на место Иванова

    from core import person_report
    service.approve(db, draft)
    text = person_report.report(db, wid["Иванов"], today=day + timedelta(days=1))
    assert "Вт 20.10: утро 5" in text and "Смен: 1." in text

    commands.apply(db, draft, commands.parse("позиция 7 пустая с 8", names))
    assert "7" not in draft.parts[0].result.assign[8]
    assert len(draft.parts[0].result.left_out[8]) == 1

    commands.apply(db, draft, commands.parse("переделай с 8 на 10 человек без Иванова", names))
    part = draft.parts[0]
    assert part.slots[8].size == 10 and len(part.result.assign[8]) == 10
    assert wid["Иванов"] in part.result.left_out[8] and len(part.result.left_out[8]) == 2
    with pytest.raises(commands.CommandError):
        commands.apply(db, draft, commands.parse("поменяй Киселева и Рябинину с 16", names))


def test_morning_rebuild_respects_evening_zone(tmp_path):
    """утро переделали командой «на 9 человек» — у 12-часовой смены утро стало = вечеру (9/10)."""
    from core import commands

    db = DB(tmp_path / "e.db")
    day = date(2026, 10, 27)
    fam = ["Киселев", "Петров", "Сидоров", "Орлов", "Зайцев", "Белов", "Гусев", "Котов",
           "Ефимов", "Лебедев", "Морозов", "Волков", "Соколов", "Попов", "Новиков", "Федоров", "Егоров", "Козлов"]
    shifts = [(f, 8, 16) for f in fam[:8]] + [(f, 10, 22) for f in fam[8:12]] + [(f, 16, 24) for f in fam[12:]]
    db.replace_shifts([day], [(day, f"{f} Иван", s, e, "", f"{s}-{e}") for f, s, e in shifts])
    names = db.waiter_names()
    twelve = {w for w, n in names.items() if n.split()[0] in fam[8:12]}

    def clashes(draft):
        morning, evening = (p.main_labels() for p in draft.parts)
        return [w for w in twelve & morning.keys() & evening.keys()
                if solver.conflicts(morning[w][1], evening[w][1])]

    for size in (11, 10, 9, 8):
        draft = service.make_auto_draft(db, day)
        assert not clashes(draft)
        t = draft.parts[0].result.main_time
        commands.apply(db, draft, commands.parse(f"переделай с {t} на {size} человек", names))
        assert not clashes(draft), size

    # менеджер сам ставит утром в вечернюю зону — можно, но бот подсвечивает
    draft = service.make_auto_draft(db, day)
    w = sorted(twelve)[0]
    evening_label = draft.parts[1].main_labels()[w][0]
    t = draft.parts[0].result.main_time
    if evening_label in {p.label for p in draft.parts[0].slots[t].positions}:
        commands.apply(db, draft, commands.parse(f"{names[w].split()[0]} на {evening_label} с {t}", names))
        assert clashes(draft) == [w]
        assert any(x == w and when is None for x, _, when, _ in draft.parts[1].repeat_info)

    with pytest.raises(commands.CommandError):
        commands.parse("переделай с 10 на 9 чел и с 12 на 10 чел", names)


def test_roster_changes_after_approval(tmp_path):
    db = DB(tmp_path / "s.db")
    day = date(2026, 10, 27)
    fam = ["Ветров", "Петров", "Сидоров", "Орлов", "Зайцев", "Белов", "Гусев", "Котов", "Ефимов", "Лебедев"]
    db.replace_shifts([day], [(day, f"{f} Иван", 8, 16, "", "8-16") for f in fam])
    service.approve(db, service.make_auto_draft(db, day))
    assert service.roster_changes(db, day) == []
    # Ветров убрали из расписания, Новикова добавили, Ефимов теперь до 10
    db.replace_shifts([day], [(day, f"{f} Иван", 8, 10 if f == "Ефимов" else 16, "", "") for f in fam[1:]]
                      + [(day, "Новиков Пётр", 8, 16, "", "8-16")])
    got = "\n".join(service.roster_changes(db, day))
    assert "Ветров Иван — в росписи есть, а в расписании" in got
    assert "Новиков Пётр — в расписании 8-16, а в росписи его (её) нет" in got
    assert "Ефимов Иван — смена была 8-16, теперь 8-10" in got
    assert service.roster_changes(db, day + timedelta(days=1)) == []  # без утверждённой росписи — молчим


def test_evening_avoids_same_day_position():
    lays = layouts.load("morning")
    people = _people(12, [16])
    for p in people:
        p.same_day = [{p.wid + 1}]  # днём каждый был на позиции wid+1
    res = solver.solve(people, {16: lays[12]})
    assert not res.repeats
    for label, wid in res.assign[16].items():
        assert int(label) != wid + 1


def test_7_12_and_11_12_do_not_block_each_other():
    assert not solver.conflicts({7, 12}, (11, 12))
    assert not solver.conflicts({11, 12}, (7, 12))
    assert solver.conflicts({7, 12}, (7, 12))
    assert solver.conflicts({7, 12}, (12,))        # обычная «12» по-прежнему блокируется
    assert solver.conflicts({3, 4}, (4,))          # остальные склейки блокируют все номера
    assert solver.shifts_ago([{7, 12}], (11, 12)) is None


def _moves_per_person(res, slots):
    """Сколько раз каждый меняет зону (любая смена подписи) между соседними росписями."""
    times = sorted(slots)
    where = {(w, t): l for t, a in res.assign.items() for l, w in a.items()}
    counts = {}
    for t1, t2 in zip(times, times[1:]):
        for (w, t), l in list(where.items()):
            if t == t1 and (w, t2) in where and where[w, t2] != l:
                counts[w] = counts.get(w, 0) + 1
    return counts


def test_newcomers_take_free_positions_sunday():
    """6 человек с 8, ещё 2 с 10, ещё 2 с 12 — никто не меняет зону дважды,
    новые занимают освободившиеся позиции."""
    lays = layouts.load("morning")
    people = _people(6, [8, 10, 12]) + [
        solver.Person(i, f"P{i}", {10, 12}, []) for i in (6, 7)
    ] + [solver.Person(i, f"P{i}", {12}, []) for i in (8, 9)]
    slots = {8: lays[6], 10: lays[8], 12: lays[10]}
    res = solver.solve(people, slots)
    # к 12:00 «3» и «4» сливаются в «3/4» — один переход неизбежен, и делает его
    # тот, кто пришёл к 10:00, а не тот, кто стоит с 8:00
    assert len(res.moves) <= 1
    assert all(wid in (6, 7) for wid, _ in res.moves)
    assert all(n <= 2 for n in _moves_per_person(res, slots).values())


def test_newcomers_take_free_positions_saturday():
    """8 человек с 8, ещё 2 с 12. В схеме на 10 позиции 3 и 4 слиты в «3/4»,
    поэтому один переход неизбежен, но не больше."""
    lays = layouts.load("morning")
    people = _people(8, [8, 12]) + [solver.Person(i, f"P{i}", {12}, []) for i in (8, 9)]
    slots = {8: lays[8], 12: lays[10]}
    res = solver.solve(people, slots)
    assert len(res.moves) <= 1


def test_google_rows_are_parsed_like_excel(monkeypatch):
    """Google отдаёт даты числами (46293), а склейки — текстом как в таблице («11/12»)."""
    from core import gsheets

    sched_raw = [
        ["", "ПН", "ВТ", "СР", "ЧТ", "ПТ", "СБ", "ВС"],
        ["", 46293, 46294, 46295, 46296, 46297, 46298, 46299],
        ["Иванов Иван", "8-16", "10-22", "", "отпуск", "16-24", "", ""],
    ]
    rot_raw = [
        ["", "Пн", "Вт", "Ср", "Чт", "Пт", "Сб"],
        ["Официанты", 46293, 46294, 46295, 46296, 46297, 46298],
        ["Иванов Иван", 9, 46367, "в2/9", "", 46180, "2\\3\\4-в1"],
    ]
    rot_shown = [
        ["", "Пн", "Вт", "Ср", "Чт", "Пт", "Сб"],
        ["Официанты", "28.09", "29.09", "30.09", "01.10", "02.10", "03.10"],
        ["Иванов Иван", "9", "11/12", "в2/9", "", "7/6", "2\\3\\4-в1"],
    ]
    sheets = {"Расписание": (sched_raw, [[str(x) for x in r] for r in sched_raw]), None: (rot_raw, rot_shown)}
    monkeypatch.setattr(gsheets, "read", lambda sheet, title=None: (*sheets[title], None))

    days, shifts, _ = schedule_parser.parse_schedule_rows(gsheets.schedule_rows("x"))
    assert days[0] == date(2026, 9, 28) and len(days) == 7
    assert [(d.day, s, e) for d, _, s, e, _, _ in shifts] == [(28, 8, 16), (29, 10, 22), (2, 16, 24)]

    entries, problems = rotation_import.parse_rotation_rows(gsheets.rotation_rows("x"))
    got = {e.day.day: (e.morning, e.evening) for e in entries}
    assert got == {28: ([9], []), 29: ([11, 12], []), 30: ([9], [2]), 2: ([7, 6], []), 3: ([2, 3, 4], [1])}
    assert not problems


def test_absence_survives_schedule_refresh(tmp_path):
    """«Не вышел» помнится, даже если расписание заново пришло из Google/Excel."""
    db = DB(tmp_path / "t.db")
    day = date(2026, 9, 29)
    shifts = [(day, "Иванов Иван", 8, 16, "", "8-16"), (day, "Петров Пётр", 8, 16, "", "8-16")]
    db.replace_shifts([day], shifts)
    wid = db.find_waiter("Иванов")[0]["id"]
    db.remove_shift(day, wid)
    db.replace_shifts([day], shifts)  # обновление расписания
    assert [r["name"] for r in db.shifts_on(day)] == ["Петров Пётр"]


MON = date(2026, 10, 12)
WEEK = [MON + __import__("datetime").timedelta(days=i) for i in range(7)]


@pytest.mark.parametrize(
    "comment, expected",
    [
        ("Сб вых 2, вс вых 3, без двенашек в вых", {5: 2, 6: 3}),
        ("Пожалуйста, утренние смены! Вт,Вс-2, ср-1", {1: 2, 6: 2, 2: 1}),
        ("Пн7,Вс8", {0: 7, 6: 8}),
        ("вых пн 4, двенашка в пятницу пжжж", {0: 4}),
        ("Вторник вых(3) ,четверг вых(2) и очень нужен 3 вых", {1: 3, 3: 2}),
        ("14.10 вых -4(семья)", {2: 4}),
        ("чт вых 3 пт 4, 8го и 12го важно до 16", {3: 3, 4: 4}),
        ("Пт вых 2 Сб вых 3 пт сб курсы", {4: 2, 5: 3}),
    ],
)
def test_planner_priorities(comment, expected):
    from core import planner

    assert planner.parse_priorities(comment, WEEK) == expected


def test_planner_prefs():
    from core import planner

    assert planner.parse_prefs("Сб вых 2, вс вых 3, без двенашек в вых")[0] == {"no_long_weekend": True}
    assert planner.parse_prefs("Остальное вечер, только не 12шки пжпжп")[0].get("no_long")
    assert planner.parse_prefs("двенашки в будни🙏🏻 утро")[0].get("want_long")
    assert planner.parse_prefs("по будням важно утро, так как курсы")[0].get("no_evening_weekdays")
    assert planner.parse_prefs("очень нужен 3 вых на неделе из-за курсов")[0].get("extra_off")


def _plan_people(n, reqs=None):
    from core import planner

    people = [planner.Person(f"Офиц{i} Тест", f"оф{i}") for i in range(n)]
    for i, r in (reqs or {}).items():
        people[i].req.update(r)
    return people


def test_planner_hard_rules():
    from core import planner

    targets = {(d, t): (12 if t < 16 else 9) if d < 5 else (9 if t < 16 else 7)
               for d in range(7) for t in planner.CHECKPOINTS}
    people = _plan_people(24)
    prev = {"оф0": (16, 24)}  # закрывал в воскресенье — в понедельник не с 8
    plan = planner.make_plan(people, MON, targets, prev, time_limit=20)
    for p in people:
        days = [plan.shifts.get((p.key, d)) for d in range(7)]
        assert sum(1 for s in days if s) == 5
        assert sum(1 for s in days if s and planner.is_long(s)) <= 2
        for a, b in zip(days, days[1:]):
            assert not (a and b and planner.closes(a) and planner.opens(b))
    first = plan.shifts.get(("оф0", 0))
    assert not (first and planner.opens(first))


def test_planner_earlier_priority_wins():
    """Выходной в пятницу хотят двое, а отпустить можно только одного: получает занявший раньше."""
    from core import planner

    targets = {(d, t): 6 if t < 16 else 4 for d in range(7) for t in planner.CHECKPOINTS}
    people = _plan_people(8, {0: {4: ("off", 1)}, 1: {4: ("off", 7)}})
    plan = planner.make_plan(people, MON, targets, time_limit=20)
    assert ("оф0", 4) not in plan.shifts   # занял 1-м — выходной есть
    assert "занят 7-м" in plan.comments["оф1"] or ("оф1", 4) not in plan.shifts


def test_activity_report(tmp_path):
    from datetime import timedelta as td

    from core import activity

    db = DB(tmp_path / "t.db")
    d1, d2 = date.today() - td(days=2), date.today() - td(days=1)
    shifts = [(d, "Иванов Иван", 8, 16, "", "8-16") for d in (d1, d2)]
    db.replace_shifts([d1, d2], shifts)
    db.save_archive(d1, {"day": d1.isoformat(), "notes": [], "names": {}, "parts": []}, "Мария Менеджер")
    db.add_event("draft", 11, "Мария Менеджер", d1)
    db.add_event("approve", 11, "Мария Менеджер", d1)
    db.add_event("absent", 11, "Мария Менеджер", d1, "не вышел(а) Иванов Иван (с 10:00)")
    db.add_event("archive", 22, "Пётр Старший", d1)
    db.add_event("denied", 999, "Незнакомец")
    since = __import__("datetime").datetime.now() - td(days=4)
    text = activity.build_report(db, since, __import__("datetime").datetime.now() + td(minutes=1))
    assert f"✅ {service.fmt_day(d1)} — утвердил(а) Мария Менеджер" in text
    assert f"❌ {service.fmt_day(d2)} — роспись НЕ утверждена" in text
    assert "не вышел(а) Иванов Иван" in text
    assert "Мария Менеджер: " in text and "утвердил роспись — 1" in text
    assert "Пётр Старший: только просмотры" in text
    assert "ПОПЫТКА ВХОДА БЕЗ ДОСТУПА" in text
    assert all(len(p) <= 3900 for p in activity.split_message(text * 30))


def test_not_enough_people():
    lays = layouts.load("morning")
    with pytest.raises(solver.NotEnoughPeople):
        solver.solve(_people(5, [12]), {12: lays[12]})


def test_forced_repeat_is_highlighted(tmp_path):
    """Вчера все были на всех позициях сразу — повторы неизбежны, бот их подсвечивает с датой."""
    db = DB(tmp_path / "t.db")
    day = date(2026, 9, 29)
    db.replace_shifts([day], [(day, f"Официант{i:02d} Тест", 8, 16, "", "8-16") for i in range(12)])
    yesterday = date(2026, 9, 28)
    for wid in db.waiter_names():
        db.set_assignment(yesterday, wid, "morning", "все", range(1, layouts.max_position() + 1), "bot")
    draft = service.make_auto_draft(db, day)
    morning = draft.parts[0]
    assert morning.repeat_info
    assert all(when == yesterday and ago == 1 for _, _, when, ago in morning.repeat_info)
    text = service.draft_text(db, draft)
    assert "ОБРАТИТЕ ВНИМАНИЕ" in text and "28.09" in text
    service.draft_images(db, draft)
    # после «поменять двоих» подсветка пересчитывается, а не остаётся старой
    a, b = list(morning.result.assign[morning.result.main_time].values())[:2]
    service.swap(draft, a, b)
    assert {w for w, *_ in morning.repeat_info} == set(morning.result.assign[morning.result.main_time].values())


def test_add_command_new_slot(tmp_path):
    """Лесников (по расписанию с 16) вышел с 12 — «добавь Лесникова с 12 на 3»."""
    from core import commands

    db = DB(tmp_path / "a.db")
    day = date(2026, 11, 16)
    fam = ["Киселев", "Петров", "Сидоров", "Орлов", "Зайцев", "Белов", "Гусев", "Котов", "Ефимов",
           "Лесников", "Лебедев", "Морозов", "Волков", "Соколов", "Попов", "Новиков", "Федоров", "Егоров"]
    shifts = [(f, 8, 16) for f in fam[:9]] + [(f, 16, 24) for f in fam[9:]]
    db.replace_shifts([day], [(day, f"{f} Иван", s, e, "", f"{s}-{e}") for f, s, e in shifts])
    names = db.waiter_names()
    wid = {n.split()[0]: i for i, n in names.items()}
    draft = service.make_auto_draft(db, day)
    morning = draft.parts[0]
    assert sorted(morning.slots) == [8]
    before8 = dict(morning.result.assign[8])
    present = {w for p in draft.parts for t in p.slots for w in p.result.assign[t].values()}

    cmd = commands.parse("Добавь в роспись Лесникова с 12 на 3", {w: names[w] for w in present}, everyone=names)
    assert (cmd.kind, cmd.people, cmd.time, cmd.label) == ("add", [wid["Лесников"]], 12, "3")
    touched, lines = commands.apply(db, draft, cmd)
    assert touched == [12] and "Новая роспись с 12:00" in lines[0]
    assert morning.slots[12].size == 10 and morning.result.assign[12]["3"] == wid["Лесников"]
    assert morning.result.assign[8] == before8 and morning.result.main_time == 12
    moved = [w for l, w in morning.result.assign[12].items() if w != wid["Лесников"] and before8.get(l) != w]
    assert len(moved) <= 1, moved  # двигается только тот, чья зона поделилась (3/4 -> 4)
    assert any("добавлен(а) → 3" in x for x in lines)
    service.approve(db, draft)
    saved = service.archived_draft(db, day)[0]
    assert saved.parts[0].result.assign[12]["3"] == wid["Лесников"]

    with pytest.raises(commands.CommandError):
        commands.parse("добавь Лесникова", names, everyone=names)  # без часа
    with pytest.raises(commands.CommandError):
        commands.apply(db, draft, commands.parse("добавь Лесникова с 12", names, everyone=names))  # уже стоит

    # «позиция … пустая с 12» и «поменяй … с 12», когда росписи с 12 ещё нет — бот её начинает
    draft = service.make_auto_draft(db, day)
    commands.apply(db, draft, commands.parse("поменяй Киселева и Петрова с 12", names))
    a8, a12 = draft.parts[0].result.assign[8], draft.parts[0].result.assign[12]
    la = next(l for l, w in a8.items() if w == wid["Киселев"])
    assert a12[la] == wid["Петров"]


@pytest.mark.parametrize("text, kind, label, time", [
    ("Добавь в роспись с 10:00 Лесников", "add", None, 10),
    ("добавь лесникова с 12-ти на 3/5", "add", "3/5", 12),
    ("Лесников вышел с 12", "add", None, 12),
    ("Добавить Лесникова с двенадцати", "add", None, 12),
    ("Поменять Киселева с Рябининой", "swap", None, None),
    ("Киселев и Рябинина местами с 10:00", "swap", None, 10),
    ("Киселева на вторую с 10", "put", "2", 10),
    ("Поставь Киселева на 2-ю позицию с 10", "put", "2", 10),
    ("Киселев на 5/6 к 12", "put", "5/6", 12),
    ("7 позицию никому с 16", "empty", "7", 16),
    ("убери позицию 7 с 16", "empty", "7", 16),
    ("Киселев ушёл в 20", "remove", None, 20),
    ("Киселев не вышел", "remove", None, None),
    ("Лесников вместо Киселева с 12", "instead", None, 12),
    ("сделай с 12 на 8 официантов", "resize", None, 12),
])
def test_command_phrasings(text, kind, label, time):
    from core import commands
    names = {1: "Киселев Даниил", 2: "Рябинина Дарья", 3: "Лесников Анатолий"}
    cmd = commands.parse(text, {1: names[1], 2: names[2]}, everyone=names)
    assert (cmd.kind, cmd.label, cmd.time) == (kind, label, time)


def test_command_label_any_order():
    from core import commands
    lay = layouts.load("morning")[10]
    assert commands._resolve(lay, "6/5") == "5/6" and commands._resolve(lay, "5") == "5/6"
    # номер поделён между двумя зонами («5» и в «3/5», и в «5/6») — угадывать нельзя
    pos = (layouts.Position("3/5", (3, 5), (0, 0)), layouts.Position("5/6", (5, 6), (0, 0)), layouts.Position("4", (4,), (0, 0)))
    shared = layouts.Layout("morning", 3, lay.image, pos)
    assert commands._resolve(shared, "5/3") == "3/5" and commands._resolve(shared, "4") == "4"
    assert commands._resolve(shared, "5") is None


def test_webapp_move_and_state(tmp_path):
    """Сайт: перетаскивание меняет двоих местами, «без позиции» снимает, state показывает изменения."""
    import webapp
    from core import commands

    db = DB(tmp_path / "w.db")
    day = date(2026, 11, 16)
    fam = ["Киселев", "Петров", "Сидоров", "Орлов", "Зайцев", "Белов", "Гусев", "Котов", "Ефимов"]
    db.replace_shifts([day], [(day, f"{f} Иван", 8, 16, "", "8-16") for f in fam])
    ctx = webapp.Ctx(db=db, allowed={1}, log=lambda *a, **k: None, on_approved=lambda: None)
    w = webapp._work(ctx, 1, day)
    part = w.draft.parts[0]
    t = part.result.main_time
    (la, a), (lb, b) = list(part.result.assign[t].items())[:2]
    assert webapp.move(w.draft, t, a, lb) is True
    assert part.result.assign[t][lb] == a and part.result.assign[t][la] == b
    assert webapp.move(w.draft, t, a, lb) is False  # уже там
    webapp.move(w.draft, t, b, None)
    assert b in part.result.left_out[t] and la not in part.result.assign[t]
    st = webapp.state(ctx, w)
    assert any(c["level"] == "err" and la in c["title"] for c in st["checks"])  # пустая позиция
    assert len(st["changes"]) == 2
    with pytest.raises(ValueError):
        webapp.move(w.draft, t, a, "99")
    service.approve(db, w.draft, approved_by="Тест")
    w2 = webapp._open(ctx, day)
    assert w2.approved and w2.draft.parts[0].result.assign[t][lb] == a
    assert commands._where(w2.draft.parts[0], t, b) == commands.NO_POSITION


def test_bot_compiles():
    """bot.py тестами не импортируется (нужен токен) — хотя бы проверить, что он без синтаксических ошибок."""
    import py_compile
    py_compile.compile(str(ROOT / "bot" / "bot.py"), doraise=True)
    py_compile.compile(str(ROOT / "webapp" / "__init__.py"), doraise=True)


def test_webapp_resize(tmp_path):
    """Сайт: «Схема на N» — больше людей, чем есть, оставляет пустые места; меньше — лишний «без позиции»."""
    import webapp

    db = DB(tmp_path / "r.db")
    day = date(2026, 11, 16)
    fam = ["Киселев", "Петров", "Сидоров", "Орлов", "Зайцев", "Белов", "Гусев", "Котов", "Ефимов"]
    db.replace_shifts([day], [(day, f"{f} Иван", 8, 16, "", "8-16") for f in fam])
    ctx = webapp.Ctx(db=db, allowed={1}, log=lambda *a, **k: None, on_approved=lambda: None)
    w = webapp._work(ctx, 1, day)
    t = w.draft.parts[0].result.main_time
    webapp.resize(ctx, w.draft, t, 10)
    part = w.draft.parts[0]
    assert part.slots[t].size == 10 and len(part.result.assign[t]) == 9
    webapp.resize(ctx, w.draft, t, 8)
    assert part.slots[t].size == 8 and len(part.result.assign[t]) == 8 and len(part.result.left_out[t]) == 1


def test_webapp_pages(tmp_path):
    """Разделы сайта: проверка схемы, версии росписей (откат), роли, журнал, справедливость, карточка."""
    import webapp
    from webapp import pages

    errs, warns = pages.check_layout(3, [{"label": "1/2", "covers": [1, 2], "x": .1, "y": .1},
                                         {"label": "1/2", "covers": [], "x": .2, "y": .2}])
    assert any("совпадать" in e for e in errs) and any("одинаковые" in e for e in errs) and warns

    db = DB(tmp_path / "p.db")
    day = date(2026, 11, 16)
    fam = ["Киселев", "Петров", "Сидоров", "Орлов", "Зайцев", "Белов", "Гусев", "Котов", "Ефимов"]
    db.replace_shifts([day], [(day, f"{f} Иван", 8, 16, "", "8-16") for f in fam])
    ctx = webapp.Ctx(db=db, allowed={1, 2}, log=lambda *a, **k: None, on_approved=lambda: None, owner_id=1, allowed_list=[1, 2])
    assert pages.role_of(ctx, 1) == "owner" and pages.role_of(ctx, 2) == "manager"
    db.set_web_role(2, "viewer")
    assert pages.role_of(ctx, 2) == "viewer"

    w = webapp._work(ctx, 1, day)
    service.approve(db, w.draft, approved_by="А")
    t = w.draft.parts[0].result.main_time
    first = dict(w.draft.parts[0].result.assign[t])
    (la, a), (lb, b) = list(first.items())[:2]
    webapp.move(w.draft, t, a, lb)
    service.approve(db, w.draft, approved_by="Б")
    v = pages.versions(ctx, day)
    assert v["current"]["approved_by"] == "Б" and len(v["versions"]) == 1
    pages.rollback(ctx, SimpleNamespace(id=1, full_name="Павел"), v["versions"][0]["id"])
    assert service.archived_draft(db, day)[0].parts[0].result.assign[t] == first

    assert pages.fairness(ctx, 14, today=day + timedelta(days=1))["people"]
    card = pages.waiter_card(ctx, a, 30, today=day + timedelta(days=1))
    assert card["shifts"] == 1 and day.isoformat() in card["calendar"]
    assert pages.rotation(ctx, day, day)["rows"]
    assert pages.week(SimpleNamespace(db=db, plans={}, make_plan=None, work_link=""), day)["has"]


def test_webapp_late_note_compare(tmp_path):
    """Сайт: опоздание до 10:20 — без него росписи до 11:00; уход в 14:10 — без него с 14:00; заметка; сравнение."""
    import webapp

    db = DB(tmp_path / "l.db")
    day = date(2026, 11, 16)
    fam = ["Киселев", "Петров", "Сидоров", "Орлов", "Зайцев", "Белов", "Гусев", "Котов", "Ефимов"]
    db.replace_shifts([day], [(day, f"{f} Иван", 8, 16, "", "8-16") for f in fam])
    ctx = webapp.Ctx(db=db, allowed={1}, log=lambda *a, **k: None, on_approved=lambda: None)
    w = webapp._work(ctx, 1, day)
    a = next(iter(w.draft.parts[0].result.assign[8].values()))
    webapp.lateness(ctx, w.draft, a, "late", "10:20")
    assert service.slots_with(w.draft, a)[0] == 11
    b = next(x for x in w.draft.parts[0].result.assign[11].values() if x != a)
    webapp.lateness(ctx, w.draft, b, "early", "14:10")
    assert max(service.slots_with(w.draft, b)) < 14
    db.set_day_note(day, "Банкет у 3/5 с 19:00")
    assert service.note_lines(db, day)[0] == ("Заметка:", "Банкет у 3/5 с 19:00")
    st = webapp.state(ctx, w)
    assert st["note"] and str(w.draft.parts[0].result.main_time) in st["hints"]
    c = webapp.compare(ctx, w, 1)
    assert c["rows"] and set(c["current"]) == {"repeats", "moves", "left_out"}


def test_webapp_week_drafts(tmp_path):
    """«Неделя»: черновик дня составляется по кнопке, утверждается; день без смен — «нет расписания»."""
    import webapp

    db = DB(tmp_path / "wk.db")
    day = date(2026, 11, 16)
    fam = ["Киселев", "Петров", "Сидоров", "Орлов", "Зайцев", "Белов", "Гусев", "Котов", "Ефимов"]
    db.replace_shifts([day], [(day, f"{f} Иван", 8, 16, "", "8-16") for f in fam])
    ctx = webapp.Ctx(db=db, allowed={1}, log=lambda *a, **k: None, on_approved=lambda: None)
    assert webapp.day_summary(ctx, 1, day)["status"] == "none"
    s = webapp.day_summary(ctx, 1, day, make=True)
    assert s["status"] == "draft" and s["slots"]
    service.approve(db, ctx.work[(1, day)].draft)
    assert webapp.day_summary(ctx, 1, day)["status"] == "approved"
    assert webapp.day_summary(ctx, 1, day + timedelta(days=1), make=True)["status"] == "empty"


def test_webapp_invites(tmp_path):
    """Личная ссылка: действует, новая отменяет прежнюю, «Отменить» — гасит."""
    import webapp

    db = DB(tmp_path / "i.db")
    ctx = webapp.Ctx(db=db, allowed={7}, log=lambda *a, **k: None, on_approved=lambda: None, base_url="https://x")
    url1, _ = webapp.make_invite(ctx, 7, "Вика")
    t1 = url1.rsplit("/", 1)[1]
    assert url1.startswith("https://x/i/") and db.invite(t1) == (7, "Вика", False)
    url2, _ = webapp.make_invite(ctx, 7, "Вика")
    assert db.invite(t1) is None and db.invite(url2.rsplit("/", 1)[1])
    db.invite_revoke(7)
    assert db.invite(url2.rsplit("/", 1)[1]) is None


def test_webapp_permalinks(tmp_path):
    """Постоянные ссылки: общая «Рабочий компьютер» (менеджер) и администратора (владелец); замена гасит прежнюю."""
    import webapp
    from webapp import pages

    db = DB(tmp_path / "pl.db")
    ctx = webapp.Ctx(db=db, allowed={5}, log=lambda *a, **k: None, on_approved=lambda: None, owner_id=5,
                     allowed_list=[5], base_url="https://x", shared_names=["Ирина"])
    shared = webapp.make_permalink(ctx, "shared")
    admin = webapp.make_permalink(ctx, "admin")
    ts, ta = shared.rsplit("/", 1)[1], admin.rsplit("/", 1)[1]
    assert db.invite(ts) == (webapp.SHARED_ID, webapp.SHARED_NAME, True) and db.invite(ta)[0] == 5
    assert pages.role_of(ctx, webapp.SHARED_ID) == "manager" and webapp._known(ctx, webapp.SHARED_ID)
    assert pages.access(ctx)["perma"] == {"shared": shared, "admin": admin}
    again = webapp.make_permalink(ctx, "shared")
    assert db.invite(ts) is None and db.invite(again.rsplit("/", 1)[1])
