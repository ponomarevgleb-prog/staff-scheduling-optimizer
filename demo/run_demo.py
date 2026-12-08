"""Демо одной командой: python demo/run_demo.py (меньше минуты).

1. Создаёт вымышленный зал и базу (24 официанта, 8 недель истории).
2. Бэктест: 14 дней истории заново при трёх наборах правил.
3. Роспись на сегодня — картинка в media/.
4. Черновик расписания на следующую неделю по заявкам и доля выполненных.
"""
import random
import sys
from datetime import date, timedelta
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8")

from core import names, planner, service  # noqa: E402
from demo import generate_demo_data, make_layouts, simulation  # noqa: E402


def week_plan(db, monday, time_limit=30.0):
    """Заявки из базы -> черновик недели (тот же код, что у бота, только без Google)."""
    people = planner.read_requests(db.load_requests(monday) or [], monday)
    if not people:
        raise ValueError(f"Заявок на неделю с {monday:%d.%m} нет.")
    prev = {names.key(s["name"]): (s["start"], s["end"]) for s in db.shifts_on(monday - timedelta(days=1))}
    return planner.make_plan(people, monday, planner.learn_targets(db, monday), prev, time_limit=time_limit)


def main():
    today = date.today()
    print("1. Вымышленный зал и данные")
    make_layouts.main()
    db, monday = generate_demo_data.generate(today=today)
    print(f"   24 официанта, 8 недель смен, заявки на неделю с {monday + timedelta(days=7):%d.%m}\n")

    first, last = today - timedelta(days=generate_demo_data.SIM_DAYS), today - timedelta(days=1)
    print(f"2. Бэктест {first:%d.%m}–{last:%d.%m}: одни и те же смены при разных правилах")
    db.con.commit()
    results = {
        "случайно": simulation.on_copy(generate_demo_data.DB_PATH, first, last, "random", random.Random(1)),
        "оптимизатор": None,
        "оптим.+справедл.": simulation.on_copy(generate_demo_data.DB_PATH, first, last, "optimizer+fair"),
    }
    results["оптимизатор"] = simulation.simulate(db, first, last, "optimizer")   # эта история остаётся в демо-базе
    print("   " + " " * 24 + "".join(f"{k:>18}" for k in results))
    for metric in results["оптимизатор"]:
        print(f"   {metric:24}" + "".join(f"{r[metric]:>18.1f}" if isinstance(r[metric], float) else f"{r[metric]:>18}"
                                          for r in results.values()))

    print(f"\n3. Роспись на {service.fmt_day(today)}")
    draft = service.make_auto_draft(db, today)
    (ROOT / "media").mkdir(exist_ok=True)
    for t, png in service.draft_images(db, draft):
        part = next(p for p in draft.parts if t in p.slots)
        line = f"   с {t:2}:00 до {part.until(t)}:00 — схема на {part.slots[t].size}"
        if t == draft.parts[0].result.main_time:
            (ROOT / "media" / "04-roster.png").write_bytes(png)
            line += "  -> media/04-roster.png"
        print(line)
    print(f"   повторов за 3 смены: {sum(len(p.repeat_info) for p in draft.parts)}, "
          f"переходов между зонами: {sum(len(p.result.moves) for p in draft.parts)}")

    nxt = monday + timedelta(days=7)
    print(f"\n4. Черновик расписания на {nxt:%d.%m}–{nxt + timedelta(days=6):%d.%m} (до 30 секунд)")
    plan = week_plan(db, nxt)
    offs = [(p.key, d) for p in plan.people for d, r in p.req.items() if r[0] == "off"]
    print(f"   выполнено заявок: {plan.fulfilled} из {plan.total} ({plan.fulfilled / plan.total:.0%}), "
          f"из них выходных: {sum(1 for k in offs if k not in plan.shifts)} из {len(offs)}")
    short = [(d, t) for d in range(7) for t in planner.CHECKPOINTS
             if plan.coverage[d][t][1] is not None and plan.coverage[d][t][0] < plan.coverage[d][t][1]]
    print(f"   часов, где людей меньше прогноза: {len(short)} из {7 * len(planner.CHECKPOINTS)}")
    print("   пример объяснения:", next((c.replace("\n", " ") for c in plan.comments.values() if "Не учтено" in c),
                                         next(iter(plan.comments.values())).replace("\n", " ")))
    db.close()
    print("\nСайт на этих же данных: python demo/run_site.py")


if __name__ == "__main__":
    main()
