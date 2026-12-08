"""Бэктест правил расстановки: одни и те же дни проживаются заново при разных правилах.

Каждый день расстановка «утверждается» в копии базы, поэтому следующий день учитывает предыдущий — как в жизни.
"""
import json
import shutil
import statistics
import tempfile
from collections import defaultdict
from datetime import timedelta
from pathlib import Path

from core import layouts, service, solver
from core.db import DB


def random_draft(db, day, rnd):
    """Базовая линия: случайная расстановка. Человек лишь остаётся в своей зоне, если она есть в следующей схеме."""
    parts = []
    lays = layouts.load("morning")
    for period in service.PERIODS:
        counts, _, _ = service.auto_counts(db, day, service.day_times(db, day, period))
        if not counts:
            continue
        slots = {t: lays[n] for t, n in counts.items()}
        pres = service.presence(db, day, tuple(slots))
        assign, left_out, where = {}, {}, {}
        for t in sorted(slots):
            here = [w for w, ts in pres.items() if t in ts]
            rnd.shuffle(here)
            free = {p.label: set(p.covers) for p in slots[t].positions}
            assign[t] = {}
            for w in list(here):
                same = next((lb for lb, c in free.items() if w in where and where[w] & c), None)
                if same:
                    assign[t][same] = w
                    del free[same]
                    here.remove(w)
            for lb, w in zip(list(free), here):
                assign[t][lb] = w
            left = here[len(free):]
            if left:
                left_out[t] = left
            by = slots[t].by_label()
            where = {w: set(by[lb].covers) for lb, w in assign[t].items()}
        biggest = max(lay.size for lay in slots.values())
        main = period.main if period.main in slots and slots[period.main].size == biggest else max(
            slots, key=lambda t: (slots[t].size, t))
        result = solver.Result(assign=assign, main_time=main, left_out=left_out)
        result.moves = solver.compute_moves(assign, slots)
        parts.append(service.Part(period, slots, result))
    draft = service.Draft(day, parts)
    service.sync_same_day(db, draft)
    return draft


def simulate(db, first, last, rule, rnd=None):
    """rule: random | optimizer | optimizer+fair. Меняет базу db. -> показатели за период."""
    moves = repeats = main = 0
    day = first
    service.FAIR_RULES = rule == "optimizer+fair"
    try:
        while day <= last:
            draft = random_draft(db, day, rnd) if rule == "random" else service.make_auto_draft(db, day)
            moves += sum(len(p.result.moves) for p in draft.parts)
            repeats += sum(len(p.repeat_info) for p in draft.parts)
            main += sum(len(p.result.assign[p.result.main_time]) for p in draft.parts)
            service.approve(db, draft, "симуляция")
            day += timedelta(days=1)
    finally:
        service.FAIR_RULES = False
    share = hot_share(db, first, last)
    return {"дней": (last - first).days + 1, "главных позиций": main, "повторов": repeats, "повторов, %": 100 * repeats / main,
            "переходов": moves, "доход. мин, %": 100 * min(share), "доход. макс, %": 100 * max(share),
            "доход. разброс, п.п.": 100 * statistics.pstdev(share)}


def hot_share(db, first, last, min_records=6):
    """Доля «доходных» позиций у каждого, кто работал достаточно часто."""
    per = defaultdict(list)
    for r in db.con.execute("SELECT waiter_id, covers FROM assignments WHERE day BETWEEN ? AND ?",
                            (first.isoformat(), last.isoformat())):
        per[r["waiter_id"]].append(bool(set(json.loads(r["covers"])) & set(solver.HOT)))
    return [sum(v) / len(v) for v in per.values() if len(v) >= min_records]


def on_copy(path, first, last, rule, rnd=None):
    """То же на временной копии базы — исходная не меняется."""
    with tempfile.TemporaryDirectory() as tmp:
        copy = Path(tmp) / "sim.db"
        shutil.copy(path, copy)
        db = DB(copy)
        try:
            return simulate(db, first, last, rule, rnd)
        finally:
            db.close()
