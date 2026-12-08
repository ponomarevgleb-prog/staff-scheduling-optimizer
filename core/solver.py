"""Распределение официантов по позициям (OR-Tools CP-SAT).

Один расчёт сразу на все росписи смены (например 8:00, 10:00, 12:00):
  * каждая позиция каждой схемы занята ровно одним человеком из тех, кто на месте;
  * главная роспись (самая большая, обычно 12:00) — это то, что пишется в очередность.
    Номер, на котором человек был в последние BLOCK смен, — почти запрет (огромный штраф);
  * официант как можно реже меняет зону в течение смены: считается каждый переход
    между соседними росписями (8→10, 10→12, 16→20…). Освободившиеся и новые позиции
    по возможности занимают те, кто только пришёл;
  * среди разрешённых номеров предпочитаются те, где человек давно не был.
Приоритеты: очередность (не повторять номер BLOCK смен) > меньше переходов > «давно не был».
"""
import random
from dataclasses import dataclass, field

from ortools.sat.python import cp_model

BLOCK = 3                # сколько смен подряд нельзя повторять номер
W_MAIN_REPEAT = 1000     # штраф за повтор в главной росписи (за каждую «недостающую» смену)
W_SMALL_REPEAT = 20      # то же в малых росписях — мягче
W_MOVE = 100             # переход в совсем другую зону между соседними росписями
W_RESHAPE = 30           # зона расширилась/сузилась, но столы частично те же (3 → 3/4)
W_TENURE = 1             # +10% к цене перехода за каждую предыдущую роспись, где человек уже стоял
FRESH_HORIZON = 12       # насколько далеко смотрим «давно не был»
# Справедливость (проверяется на копии базы, в боте пока выключена — service.FAIR_RULES):
HOT = (5, 6, 11)         # доходные позиции; склейки «5/6», «11/12» тоже считаются
W_HOT = 6                # за каждый раз на 5/6/11 за последние 14 дней — штраф поставить туда снова
W_FREQ = 20              # та же позиция уже 2+ раза за 14 дней — штраф за каждый лишний раз


@dataclass
class Person:
    wid: int
    name: str
    times: set                # в каких росписях человек на месте (8, 10, 12…)
    history: list             # [[set(covers), …]] — по рабочим дням, сначала самый свежий
    same_day: list = field(default_factory=list)  # [set(covers)] — позиции раньше в этот же день


@dataclass
class Result:
    assign: dict              # {время: {label: wid}}
    main_time: int
    repeats: list = field(default_factory=list)   # [(wid, label, сколько смен назад; 0 — сегодня)] — только главная
    moves: list = field(default_factory=list)     # [(wid, время)] — переход вне своей позиции
    left_out: dict = field(default_factory=dict)  # {время: [wid]} — на месте, но позиций не хватило


class NotEnoughPeople(Exception):
    pass


# Склейки, которые друг другу не мешают, хотя у них общий номер:
# после «7/12» можно «11/12» и наоборот (но «7/12» после «7/12» — нельзя).
COMPATIBLE = {frozenset({(7, 12), (11, 12)})}


def conflicts(prev, covers):
    """Мешает ли прошлая позиция prev (номера) новой позиции covers."""
    a, b = tuple(sorted(prev)), tuple(sorted(covers))
    if a == b:
        return True
    if frozenset({a, b}) in COMPATIBLE:
        return False
    return bool(set(a) & set(b))


def shifts_ago(history, covers):
    """Сколько смен назад человек был на мешающей позиции (0 = прошлая смена), или None.

    history — по дням: [[set, set], [set], …]; допускается и плоский список [set, …].
    """
    for i, day in enumerate(history):
        entries = [day] if isinstance(day, (set, frozenset)) else day
        if any(conflicts(h, covers) for h in entries):
            return i
    return None


def repeat_level(person, covers):
    """-1 — та же зона уже была сегодня; 0..BLOCK-1 — сколько смен назад; None — можно."""
    if any(conflicts(h, covers) for h in person.same_day):
        return -1
    k = shifts_ago(person.history[:FRESH_HORIZON], covers)
    return k


def solve(people, slots, seed=0, time_limit=10.0, prefer_main=None, fair=None):
    """slots: {время: Layout}. Главная — самая большая схема; при равенстве — prefer_main,
    иначе более поздняя.

    fair — {wid: (позиции за 14 дней [set], сколько раз на 5/6/11)}: включает справедливость.
    Тогда расчёт в два шага: сначала лучший вариант по главному (неповтор + переходы),
    потом среди не худших по главному — самый справедливый (и «давно не был»)."""
    biggest = max(layout.size for layout in slots.values())
    if prefer_main in slots and slots[prefer_main].size == biggest:
        main_time = prefer_main
    else:
        main_time = max(slots, key=lambda t: (slots[t].size, t))
    present = {t: [p for p in people if t in p.times] for t in slots}
    for t, layout in slots.items():
        if len(present[t]) < layout.size:
            raise NotEnoughPeople(
                f"{t}:00 — нужно {layout.size}, а по расписанию на месте {len(present[t])}"
            )

    rnd = random.Random(seed)
    m = cp_model.CpModel()
    x = {}
    for t, layout in slots.items():
        for p in present[t]:
            for pos in layout.positions:
                x[p.wid, t, pos.label] = m.NewBoolVar(f"x_{p.wid}_{t}_{pos.label}")
        for pos in layout.positions:
            m.AddExactlyOne(x[p.wid, t, pos.label] for p in present[t])
        for p in present[t]:
            vs = [x[p.wid, t, pos.label] for pos in layout.positions]
            if len(present[t]) == layout.size:
                m.AddExactlyOne(vs)
            else:
                m.AddAtMostOne(vs)

    cost = []       # главное: неповтор и переходы (без fair — сюда же и всё остальное)
    secondary = []  # с fair: «давно не был», справедливость, случайность «другого варианта»
    soft = secondary if fair is not None else cost
    for t, layout in slots.items():
        is_main = t == main_time
        for p in present[t]:
            for pos in layout.positions:
                k = repeat_level(p, pos.covers)
                c = s = 0
                if k is not None and k < BLOCK:
                    c += (W_MAIN_REPEAT if is_main else W_SMALL_REPEAT) * (BLOCK - k)
                if is_main:
                    s += 0 if k is None else max(0, FRESH_HORIZON - k)
                    if seed:
                        s += rnd.randint(0, 6)
                    if fair is not None and p.wid in fair:
                        recent, hot = fair[p.wid]
                        if set(pos.covers) & set(HOT):
                            s += W_HOT * hot
                        same = sum(1 for h in recent if conflicts(h, pos.covers))
                        s += W_FREQ * max(0, same - 1)
                if c:
                    cost.append(c * x[p.wid, t, pos.label])
                if s:
                    soft.append(s * x[p.wid, t, pos.label])

    # переходы между соседними росписями: каждый человек — как можно реже меняет зону
    main_layout = slots[main_time]
    times = sorted(slots)
    pairs = list(zip(times, times[1:]))
    for t1, t2 in pairs:
        both = [p for p in present[t1] if t2 in p.times]
        for p in both:
            # кто дольше стоит в зоне, тот и остаётся: переход «старожила» чуть дороже,
            # чем того, кто только что пришёл (и второй переход за смену дороже первого)
            tenure = sum(1 for t in times if t < t2 and t in p.times) - 1
            scale = 10 + W_TENURE * tenure
            tc = m.NewIntVar(0, W_MOVE * scale // 10, f"tc_{p.wid}_{t1}_{t2}")
            for a in slots[t1].positions:
                for b in slots[t2].positions:
                    c = change_cost(a.covers, b.covers) * scale // 10
                    if c:
                        # tc ≥ c, если человек в t1 на a и в t2 на b
                        m.Add(tc >= c * (x[p.wid, t1, a.label] + x[p.wid, t2, b.label] - 1))
            cost.append(tc)

    m.Minimize(sum(cost))
    solver = cp_model.CpSolver()
    solver.parameters.max_time_in_seconds = time_limit
    solver.parameters.num_workers = 4
    solver.parameters.random_seed = seed
    status = solver.Solve(m)
    if status not in (cp_model.OPTIMAL, cp_model.FEASIBLE):
        raise RuntimeError("Не удалось составить роспись (решатель не нашёл вариант)")
    if fair is not None and secondary:
        # шаг 2: главное — не хуже найденного, среди таких — самый справедливый
        m.Add(sum(cost) <= round(solver.ObjectiveValue()))
        m.Minimize(sum(secondary))
        for v in x.values():
            m.AddHint(v, solver.Value(v))
        status = solver.Solve(m)
        if status not in (cp_model.OPTIMAL, cp_model.FEASIBLE):
            raise RuntimeError("Не удалось составить роспись (второй шаг)")

    res = Result(assign={t: {} for t in slots}, main_time=main_time)
    for t, layout in slots.items():
        taken = set()
        for pos in layout.positions:
            for p in present[t]:
                if solver.Value(x[p.wid, t, pos.label]):
                    res.assign[t][pos.label] = p.wid
                    taken.add(p.wid)
        out = [p.wid for p in present[t] if p.wid not in taken]
        if out:
            res.left_out[t] = out
    by_label = main_layout.by_label()
    for label, wid in res.assign[main_time].items():
        p = next(q for q in people if q.wid == wid)
        k = repeat_level(p, by_label[label].covers)
        if k is not None and k < BLOCK:
            res.repeats.append((wid, label, k + 1))  # 0 — в этот же день
    res.moves = compute_moves(res.assign, slots)
    return res


def compute_moves(assign, slots):
    """[(wid, время)] — переходы в совсем другую зону между соседними росписями."""
    times = sorted(slots)
    where = {(wid, t): label for t, a in assign.items() for label, wid in a.items()}
    covers = {(t, p.label): p.covers for t, lay in slots.items() for p in lay.positions}
    moves = []
    for t1, t2 in zip(times, times[1:]):
        for (wid, t), l1 in where.items():
            if t != t1:
                continue
            l2 = where.get((wid, t2))
            if l2 and change_cost(covers[t1, l1], covers[t2, l2]) == W_MOVE:
                moves.append((wid, t2))
    return moves


def resolve_slot(people, layout, anchors, main=False, time_limit=10.0):
    """Переделать ОДНУ роспись (кто-то не вышел) с минимальными изменениями.

    people  — кто на месте ([Person]);
    anchors — {wid: [(covers, вес)]}: где человек стоял в этой росписи до замены (вес побольше)
              и в соседних росписях. Новые/лишние люди без якорей ставятся куда угодно.
    main    — главная роспись (идёт в очередность): тогда учитывается и очередность.
    -> ({label: wid}, [wid без позиции])
    """
    if len(people) < layout.size:
        raise NotEnoughPeople(f"нужно {layout.size}, а на месте {len(people)}")
    m = cp_model.CpModel()
    x = {(p.wid, pos.label): m.NewBoolVar(f"x_{p.wid}_{pos.label}") for p in people for pos in layout.positions}
    for pos in layout.positions:
        m.AddExactlyOne(x[p.wid, pos.label] for p in people)
    for p in people:
        vs = [x[p.wid, pos.label] for pos in layout.positions]
        m.Add(sum(vs) == 1) if len(people) == layout.size else m.AddAtMostOne(vs)
    cost = []
    for p in people:
        for pos in layout.positions:
            c = sum(change_cost(cov, pos.covers) * w for cov, w in anchors.get(p.wid, []))
            if main:
                k = repeat_level(p, pos.covers)
                if k is not None and k < BLOCK:
                    c += W_MAIN_REPEAT * (BLOCK - k)
            if c:
                cost.append(c * x[p.wid, pos.label])
        if p.wid in anchors and len(people) > layout.size:
            # лишний остаётся без позиции: пусть это будет не тот, кто уже стоял
            cost.append(W_MOVE * 3 * (1 - sum(x[p.wid, pos.label] for pos in layout.positions)))
    m.Minimize(sum(cost))
    solver = cp_model.CpSolver()
    solver.parameters.max_time_in_seconds = time_limit
    solver.parameters.num_workers = 1  # задача маленькая; один поток — одинаковый результат на одних данных
    if solver.Solve(m) not in (cp_model.OPTIMAL, cp_model.FEASIBLE):
        raise RuntimeError("Не удалось переделать роспись")
    assign = {pos.label: p.wid for p in people for pos in layout.positions if solver.Value(x[p.wid, pos.label])}
    taken = set(assign.values())
    return assign, [p.wid for p in people if p.wid not in taken]


def change_cost(a, b):
    """Цена перехода из зоны a в зону b (номера позиций): та же — 0, частично те же столы —
    W_RESHAPE, совсем другая — W_MOVE."""
    a, b = set(a), set(b)
    if a == b:
        return 0
    return W_RESHAPE if a & b else W_MOVE
