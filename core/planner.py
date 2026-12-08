"""Черновик расписания на неделю по заявкам (OR-Tools CP-SAT).

Жёсткие правила:
  * каждому ровно 5 смен (4 — тем, кто просил третий выходной, если людей хватает);
    в дни отпуска — не ставить;
  * не больше 2 двенадцатичасовых смен в неделю;
  * закрыл вечером (до 24) — назавтра не с 8:00 (и через границу недели).
Мягкие (по важности):
  * людей в зале — как обычно (нормы по дням недели из прошлых расписаний);
  * выходные по заявкам — чем раньше занял (меньше номер), тем важнее;
  * смены по заявкам; заявки в целом — не меньше 80%;
  * двенашки не подряд; пожелания из комментариев («без вечеров», «без 12» и т. п.);
  * при прочих равных — 8-часовые смены.
"""
import math
import re
import statistics
from dataclasses import dataclass, field
from datetime import date, timedelta

from ortools.sat.python import cp_model

from . import names, schedule_parser

DAYS = ["ПН", "ВТ", "СР", "ЧТ", "ПТ", "СБ", "ВС"]
CHECKPOINTS = (8, 10, 12, 16, 20, 22)
STANDARD = ((8, 16), (16, 24), (8, 20), (10, 22), (12, 24))
WEEK_SHIFTS = 5
MAX_LONG = 2

# веса (чем больше — тем важнее)
W_SHORT = {8: 120, 10: 80, 12: 160, 16: 160, 20: 90, 22: 70}  # за каждого недостающего в зале
W_EXTRA = {8: 40, 10: 25, 12: 50, 16: 50, 20: 30, 22: 25}      # за каждого лишнего
W_OFF_FIRST = 400      # выходной, занятый первым; дальше дешевле
W_OFF_STEP = 40
W_OFF_MIN = 60
W_OFF_DEFAULT_PRIO = 5
W_SHIFT_CHANGED = 70   # просил одну смену — поставили другую
W_SHIFT_TO_OFF = 45    # просил смену — дали выходной
W_BELOW_80 = 300       # за каждую заявку ниже порога 80%
W_LONG_ROW = 40        # двенашки подряд
W_PREF = 60            # нарушено пожелание из комментария
W_LONG = 4             # чуть-чуть в пользу 8-часовых
W_FOURTH_OFF_BONUS = 30


def is_long(s):
    return s[1] - s[0] >= 11


def closes(s):
    return s[1] >= 23


def opens(s):
    return s[0] <= 8


def fmt_shift(s):
    return f"{s[0]}-{s[1]}"


@dataclass
class Person:
    name: str
    key: str
    req: dict = field(default_factory=dict)    # день 0–6 -> ("shift", (s, e)) | ("off", prio) | ("vac",) | ("text", str)
    comment: str = ""
    prefs: dict = field(default_factory=dict)  # no_long, no_long_weekend, want_long, no_evening, no_evening_weekdays, extra_off
    understood: list = field(default_factory=list)


@dataclass
class Plan:
    monday: date
    people: list
    shifts: dict          # (key, день) -> (s, e)
    comments: dict        # key -> текст
    coverage: dict        # день -> {час: (факт, норма)}
    fulfilled: int
    total: int
    weekly: dict          # key -> число смен


# --- заявки -------------------------------------------------------------------
DAY_WORDS = {
    "пн": 0, "пнд": 0, "понедельник": 0, "пон": 0,
    "вт": 1, "вторник": 1, "втор": 1,
    "ср": 2, "среда": 2, "среду": 2, "сре": 2,
    "чт": 3, "четверг": 3, "чет": 3,
    "пт": 4, "пятница": 4, "пятницу": 4, "пят": 4,
    "сб": 5, "суб": 5, "субб": 5, "суббота": 5, "субботу": 5,
    "вс": 6, "вск": 6, "воскресенье": 6, "воскр": 6,
}


def parse_priorities(comment, dates):
    """«Вт,Вс-2, ср-1», «Пн7,Вс8», «вых пн 4», «12.09 вых -4» -> {день: номер}."""
    out, pending = {}, []
    by_date = {(d.day, d.month): i for i, d in enumerate(dates)}
    for m in re.finditer(r"(\d{1,2})\.(\d{1,2})|([а-яё]+)|(\d+)", comment.lower()):
        if m.group(1):
            i = by_date.get((int(m.group(1)), int(m.group(2))))
            if i is not None:
                pending.append(i)
        elif m.group(3):
            if m.group(3) in DAY_WORDS:
                pending.append(DAY_WORDS[m.group(3)])
        elif pending:
            n = int(m.group(4))
            if 1 <= n <= 30:
                for i in pending:
                    out.setdefault(i, n)
            pending = []
    return out


def parse_prefs(comment):
    c = comment.lower()
    prefs, said = {}, []
    neg12 = re.search(r"(без|не|только не)\s*(двенаш|12\s*-?\s*(к|ш|ти|час))|без\s*12\b", c)
    if neg12:
        if re.search(r"в\s*(вых|сб|субб|вс)", c[neg12.start():neg12.end() + 15]):
            prefs["no_long_weekend"] = True
            said.append("без 12-часовых в выходные")
        else:
            prefs["no_long"] = True
            said.append("без 12-часовых")
    elif re.search(r"двенаш|12\s*-?\s*(к|ш)", c):
        prefs["want_long"] = True
        said.append("хочет 12-часовые")
    if re.search(r"без\s*вечер|не\s*могу\s*вечер|только\s*утр|важн\w*\s*утр|утро\s*важн|утренн", c):
        if re.search(r"будн|с\s*пн|по\s*будням", c):
            prefs["no_evening_weekdays"] = True
            said.append("в будни без вечеров")
        else:
            prefs["no_evening"] = True
            said.append("без вечеров")
    if re.search(r"(3|тр[её]х?|трет\w*)\s*-?\s*(й\s*)?вых", c):
        prefs["extra_off"] = True
        said.append("просит 3-й выходной")
    return prefs, said


def read_requests(rows, monday):
    """Блок «ОФИЦИАНТЫ» (не черновик) на неделю monday из листа «Заявки» -> [Person]."""
    def cell(r, c):
        row = rows[r] if 0 <= r < len(rows) else []
        v = row[c] if 0 <= c < len(row) else None
        return v if v is not None else ""

    for r in range(len(rows)):
        if [str(cell(r, c)).strip().upper() for c in range(1, 8)] != DAYS:
            continue
        title = " ".join(str(cell(r - 1, c)) for c in range(0, 3)).upper()
        d0 = schedule_parser._as_date(cell(r + 1, 1))
        if "ЧЕРНОВИК" in title or d0 != monday:
            continue
        dates = [monday + timedelta(days=i) for i in range(7)]
        comment_col = 8
        people = []
        rr = r + 2
        while rr < len(rows):
            if [str(cell(rr, c)).strip().upper() for c in range(1, 8)] == DAYS:
                break
            if "ОФИЦИАНТЫ" in str(cell(rr, 1)).upper():  # начался следующий блок (черновик и т. п.)
                break
            name = cell(rr, 0)
            if isinstance(name, str) and len(names.clean(name).split(" ")) >= 2:
                p = Person(names.clean(name), names.key(name), comment=names.clean(cell(rr, comment_col)))
                for i in range(7):
                    raw = names.clean(cell(rr, 1 + i))
                    low = raw.lower()
                    if not raw:
                        continue
                    if low.startswith("вых"):
                        p.req[i] = ("off", None)
                    elif low.startswith(("отп", "больн")):
                        p.req[i] = ("vac",)
                    else:
                        parsed = schedule_parser.parse_cell(raw)
                        if parsed and parsed[0] is not None:
                            p.req[i] = ("shift", (parsed[0], parsed[1]))
                        else:
                            p.req[i] = ("text", raw)
                prio = parse_priorities(p.comment, dates)
                for i, n in prio.items():
                    if p.req.get(i, ("off",))[0] in ("off", "text") or i not in p.req:
                        p.req[i] = ("off", n)
                p.prefs, said = parse_prefs(p.comment)
                offs = [f"{DAYS[i]}({v[1]})" if v[1] else DAYS[i] for i, v in sorted(p.req.items()) if v[0] == "off"]
                if offs:
                    p.understood.append("вых " + ", ".join(offs))
                p.understood += said
                people.append(p)
            rr += 1
        return people
    return None


def request_blocks(rows):
    """{понедельник: строки блока} — все блоки «ОФИЦИАНТЫ» (не черновики) листа «Заявки»;
    каждый кусок читается тем же read_requests (первая строка — заголовок блока)."""
    def cell(r, c):
        row = rows[r] if 0 <= r < len(rows) else []
        v = row[c] if 0 <= c < len(row) else None
        return v if v is not None else ""

    heads = [r for r in range(len(rows)) if [str(cell(r, c)).strip().upper() for c in range(1, 8)] == DAYS]
    out = {}
    for i, r in enumerate(heads):
        title = " ".join(str(cell(r - 1, c)) for c in range(0, 3)).upper()
        monday = schedule_parser._as_date(cell(r + 1, 1))
        if "ЧЕРНОВИК" in title or not monday:
            continue
        end = heads[i + 1] - 1 if i + 1 < len(heads) else len(rows)
        out[monday] = rows[max(r - 1, 0):end]
    return out


# --- нормы ----------------------------------------------------------------------
def learn_targets(db, monday, weeks=6):
    """Сколько людей обычно в зале по дням недели и часам — медиана за прошлые недели."""
    samples = {(wd, t): [] for wd in range(7) for t in CHECKPOINTS}
    for w in range(1, weeks + 1):
        start = monday - timedelta(days=7 * w)
        for i in range(7):
            d = start + timedelta(days=i)
            rows = db.shifts_on(d)
            if not rows:
                continue
            for t in CHECKPOINTS:
                samples[i, t].append(sum(1 for s in rows if s["start"] <= t < s["end"]))
    return {k: (round(statistics.median(v)) if v else None) for k, v in samples.items()}


# --- расстановка ------------------------------------------------------------------
def make_plan(people, monday, targets, prev_day_shifts=None, seed=0, time_limit=30.0):
    """people — [Person]; targets — {(день недели, час): норма}; prev_day_shifts — {key: (s, e)} за вс до."""
    prev_day_shifts = prev_day_shifts or {}
    m = cp_model.CpModel()
    options = {}
    for p in people:
        for d in range(7):
            req = p.req.get(d)
            if req and req[0] == "vac":
                options[p.key, d] = []
                continue
            opts = list(STANDARD)
            if req and req[0] == "shift" and req[1] not in opts:
                opts.append(req[1])  # нестандартная смена, о которой просили сами
            options[p.key, d] = opts
    x = {(p.key, d, s): m.NewBoolVar(f"x_{p.key}_{d}_{s}") for p in people for d in range(7)
         for s in options[p.key, d]}

    def works(k, d):
        return sum(x[k, d, s] for s in options[k, d])

    cost = []
    four = {}
    for p in people:
        for d in range(7):
            m.Add(works(p.key, d) <= 1)
        available = sum(1 for d in range(7) if options[p.key, d])
        need = min(WEEK_SHIFTS, available)
        total = sum(works(p.key, d) for d in range(7))
        if p.prefs.get("extra_off") and need == WEEK_SHIFTS:
            four[p.key] = m.NewBoolVar(f"four_{p.key}")
            m.Add(total == need - four[p.key])
            cost.append(-W_FOURTH_OFF_BONUS * four[p.key])
        else:
            m.Add(total == need)
        longs = [x[p.key, d, s] for d in range(7) for s in options[p.key, d] if is_long(s)]
        m.Add(sum(longs) <= MAX_LONG)
        cost.append(W_LONG * sum(longs))
        # закрыл вечером -> назавтра не с 8
        prev = prev_day_shifts.get(p.key)
        if prev and closes(prev):
            for s in options[p.key, 0]:
                if opens(s):
                    m.Add(x[p.key, 0, s] == 0)
        for d in range(6):
            for a in options[p.key, d]:
                for b in options[p.key, d + 1]:
                    if closes(a) and opens(b):
                        m.Add(x[p.key, d, a] + x[p.key, d + 1, b] <= 1)
        # двенашки подряд
        for d in range(6):
            la = [x[p.key, d, s] for s in options[p.key, d] if is_long(s)]
            lb = [x[p.key, d + 1, s] for s in options[p.key, d + 1] if is_long(s)]
            if la and lb:
                both = m.NewBoolVar(f"lr_{p.key}_{d}")
                m.Add(both >= sum(la) + sum(lb) - 1)
                cost.append(W_LONG_ROW * both)
        # пожелания из комментариев
        for d in range(7):
            for s in options[p.key, d]:
                bad = (
                    (p.prefs.get("no_long") and is_long(s))
                    or (p.prefs.get("no_long_weekend") and is_long(s) and d >= 5)
                    or (p.prefs.get("no_evening") and s[1] > 20)
                    or (p.prefs.get("no_evening_weekdays") and s[1] > 20 and d < 5)
                )
                if bad and not (p.req.get(d) == ("shift", s)):
                    cost.append(W_PREF * x[p.key, d, s])
        if p.prefs.get("want_long"):  # просил двенашку — хотя бы одну в неделю
            got_long = m.NewBoolVar(f"wl_{p.key}")
            m.Add(sum(longs) >= 1).OnlyEnforceIf(got_long)
            m.Add(sum(longs) == 0).OnlyEnforceIf(got_long.Not())
            cost.append(W_PREF * got_long.Not())

    # заявки
    sat_terms, n_req = [], 0
    for p in people:
        for d, req in p.req.items():
            if req[0] == "off":
                n_req += 1
                prio = req[1] or W_OFF_DEFAULT_PRIO
                w = max(W_OFF_MIN, W_OFF_FIRST - W_OFF_STEP * (prio - 1))
                cost.append(w * works(p.key, d))
                sat_terms.append(1 - works(p.key, d))
            elif req[0] == "shift":
                n_req += 1
                want = x[p.key, d, req[1]]
                other = works(p.key, d) - want
                cost.append(W_SHIFT_CHANGED * other + W_SHIFT_TO_OFF * (1 - works(p.key, d)))
                sat_terms.append(want)
    if n_req:
        short80 = m.NewIntVar(0, n_req, "short80")
        m.Add(short80 >= math.ceil(0.8 * n_req) - sum(sat_terms))
        cost.append(W_BELOW_80 * short80)

    # люди в зале
    for d in range(7):
        for t in CHECKPOINTS:
            target = targets.get((d, t))
            if target is None:
                continue
            present = sum(x[p.key, d, s] for p in people for s in options[p.key, d] if s[0] <= t < s[1])
            short = m.NewIntVar(0, 40, f"short_{d}_{t}")
            extra = m.NewIntVar(0, 40, f"extra_{d}_{t}")
            m.Add(present - target == extra - short)
            cost += [W_SHORT[t] * short, W_EXTRA[t] * extra]

    m.Minimize(sum(cost))
    solver = cp_model.CpSolver()
    solver.parameters.max_time_in_seconds = time_limit
    solver.parameters.num_workers = 4  # сервер маленький — 4 потоков хватает
    solver.parameters.random_seed = seed
    status = solver.Solve(m)
    if status not in (cp_model.OPTIMAL, cp_model.FEASIBLE):
        raise RuntimeError("Не удалось составить расписание: правила противоречат друг другу (проверьте отпуска).")

    shifts = {}
    for (k, d, s), v in x.items():
        if solver.Value(v):
            shifts[k, d] = s
    coverage = {}
    for d in range(7):
        coverage[d] = {}
        for t in CHECKPOINTS:
            fact = sum(1 for (k, dd), s in shifts.items() if dd == d and s[0] <= t < s[1])
            coverage[d][t] = (fact, targets.get((d, t)))
    plan = Plan(monday, people, shifts, {}, coverage, 0, n_req,
                {p.key: sum(1 for d in range(7) if (p.key, d) in shifts) for p in people})
    explain(plan, prev_day_shifts)
    return plan


def explain(plan, prev_day_shifts):
    """Комментарий по каждому: что понял из заявки, что выполнено, что нет и почему."""
    sat = 0
    off_count = {d: sum(1 for p in plan.people if (p.key, d) not in plan.shifts) for d in range(7)}
    for p in plan.people:
        lines, misses = [], []
        if p.understood:
            lines.append("Понял: " + "; ".join(p.understood) + ".")
        # выходные, которые не дали, — куда они «переехали»
        lost_offs = [DAYS[d] for d, req in sorted(p.req.items())
                     if req[0] == "off" and (p.key, d) in plan.shifts]
        for d, req in sorted(p.req.items()):
            got = plan.shifts.get((p.key, d))
            if req[0] == "off":
                if got is None:
                    sat += 1
                else:
                    who = f"занят {req[1]}-м" if req[1] else "без номера очереди"
                    misses.append(
                        f"{DAYS[d]}: выходной не дан ({who}) — в этот день уже {off_count[d]} выходных, "
                        f"у других очередь раньше; нужны люди в зале"
                    )
            elif req[0] == "shift":
                if got == req[1]:
                    sat += 1
                elif got is None:
                    moved = f" — сюда перенесён выходной с {', '.join(lost_offs)}" if lost_offs else \
                        " — в этот день больше всего людей сверх нормы"
                    misses.append(f"{DAYS[d]}: просил {fmt_shift(req[1])}, но выходной{moved}")
                else:
                    why = "не хватало людей вечером" if got[1] > req[1][1] else (
                        "не хватало людей утром" if got[0] < req[1][0] else "так ровнее по людям в зале")
                    misses.append(f"{DAYS[d]}: просил {fmt_shift(req[1])} — поставлен {fmt_shift(got)} ({why})")
            elif req[0] == "text":
                lines.append(f"{DAYS[d]}: в заявке «{req[1]}» — проверьте вручную.")
        n = plan.weekly[p.key]
        if n == 4:
            lines.append("4 смены: дан 3-й выходной по просьбе.")
        longs = [d for d in range(7) if plan.shifts.get((p.key, d)) and is_long(plan.shifts[p.key, d])]
        for a, b in zip(longs, longs[1:]):
            if b == a + 1:
                lines.append(f"⚠ 12-часовые подряд: {DAYS[a]} и {DAYS[b]} (по-другому хуже выходило по людям в зале).")
        total_req = sum(1 for v in p.req.values() if v[0] in ("off", "shift"))
        if total_req:
            done = total_req - len(misses)
            head = "Все заявки учтены." if not misses else f"Учтено {done} из {total_req}."
            lines.insert(0, head)
        elif not any(v[0] == "vac" for v in p.req.values()):
            lines.insert(0, "Заявки не было — смены поставлены по необходимости.")
        if p.req and all(v[0] == "vac" for v in p.req.values()) and len(p.req) == 7:
            lines.insert(0, "Отпуск всю неделю.")
        lines += ["Не учтено: " + m for m in misses]
        plan.comments[p.key] = "\n".join(lines)
    plan.fulfilled = sat


def plan_table(plan, made_at):
    """Черновик для Google в раскладке недельного блока «Расписания».

    -> dict: title, dates, people [(имя, [7 ячеек], комментарий, {день: 'off'|'missed'})],
             coverage [(подпись, [7 ячеек], {день: 'short'})], legend.
    """
    sunday = plan.monday + timedelta(days=6)
    people = []
    for p in plan.people:
        cells, marks = [], {}
        for d in range(7):
            s = plan.shifts.get((p.key, d))
            req = p.req.get(d)
            if s:
                cells.append(fmt_shift(s))
            elif req and req[0] == "vac":
                cells.append("отпуск")
                marks[d] = "off"
            else:
                cells.append("")
                marks[d] = "off"
            if (req and req[0] == "off" and s) or (req and req[0] == "shift" and s != req[1]):
                marks[d] = "missed"  # заявка не выполнена
        people.append((p.name, cells, plan.comments.get(p.key, ""), marks))
    coverage = []
    for t in CHECKPOINTS:
        cells, marks = [], {}
        for d in range(7):
            fact, norm = plan.coverage[d][t]
            cells.append(f"{fact} / {norm}" if norm is not None else str(fact))
            if norm is not None and fact < norm:
                marks[d] = "short"
        coverage.append((f"в {t}:00", cells, marks))
    pct = plan.fulfilled / plan.total if plan.total else 1
    return {
        "title": f"ЧЕРНОВИК: ОФИЦИАНТЫ {plan.monday:%d.%m}–{sunday:%d.%m}",
        "made": f"составил бот {made_at:%d.%m %H:%M}",
        "dates": [f"{plan.monday + timedelta(days=i):%d.%m.%Y}" for i in range(7)],
        "people": people,
        "coverage": coverage,
        "legend": (f"Заявки выполнены: {pct:.0%} ({plan.fulfilled} из {plan.total}). "
                   "Серым — выходной, оранжевым — заявка не выполнена (почему — в комментарии), "
                   "красным — людей меньше обычного."),
    }


def summary_text(plan):
    pct = plan.fulfilled / plan.total if plan.total else 1
    short = [
        f"{DAYS[d]} в {t}:00 — {f}/{n}"
        for d in range(7) for t in CHECKPOINTS
        for f, n in [plan.coverage[d][t]] if n is not None and f < n
    ]
    unmet = sum(1 for p in plan.people if "Не учтено" in plan.comments.get(p.key, ""))
    lines = [
        f"📅 Черновик расписания на {plan.monday:%d.%m}–{plan.monday + timedelta(days=6):%d.%m}",
        f"Заявки выполнены: {pct:.0%} ({plan.fulfilled} из {plan.total})",
        f"У {unmet} чел. учтено не всё — причины в столбце «Комментарии».",
        "Людей меньше обычного: " + ("; ".join(short) if short else "нет"),
    ]
    return "\n".join(lines)
