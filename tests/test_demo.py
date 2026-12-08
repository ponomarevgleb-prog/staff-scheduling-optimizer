"""Сквозная проверка на вымышленных данных: генератор -> роспись -> бэктест -> черновик недели."""
import random
from datetime import date, timedelta

from core import planner, service
from demo import generate_demo_data, simulation
from demo.run_demo import week_plan

TODAY = date(2026, 12, 9)


def test_demo_end_to_end(tmp_path):
    path = tmp_path / "demo.db"
    db, monday = generate_demo_data.generate(path, today=TODAY)
    db.con.commit()
    assert monday == date(2026, 12, 7) and len(db.waiter_names()) == 24

    first, last = TODAY - timedelta(days=5), TODAY - timedelta(days=1)
    rnd = simulation.on_copy(path, first, last, "random", random.Random(1))
    opt = simulation.simulate(db, first, last, "optimizer")
    assert rnd["главных позиций"] == opt["главных позиций"]      # одни и те же смены
    assert opt["повторов"] < rnd["повторов"] / 5

    draft = service.make_auto_draft(db, TODAY)
    for part in draft.parts:
        for t, assign in part.result.assign.items():
            assert len(set(assign.values())) == len(assign) == part.slots[t].size   # один человек — одна позиция

    nxt = monday + timedelta(days=7)
    plan = week_plan(db, nxt, time_limit=10)
    assert plan.fulfilled / plan.total > 0.7
    for (key, d), (_, end) in plan.shifts.items():
        if end == 24 and (key, d + 1) in plan.shifts:
            assert plan.shifts[key, d + 1][0] != 8                # закрыл смену — назавтра не открывает
    assert len(planner.summary_text(plan)) > 50
    db.close()
