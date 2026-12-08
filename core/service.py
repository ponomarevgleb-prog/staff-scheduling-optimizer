"""Бизнес-логика бота: всё, что не касается Telegram."""
from dataclasses import dataclass, field
from datetime import date

import openpyxl
from openpyxl.comments import Comment
from openpyxl.styles import Alignment, Font
from openpyxl.utils import get_column_letter

from . import layouts, render, rotation_import, schedule_parser, solver

WEEKDAYS = ["Пн", "Вт", "Ср", "Чт", "Пт", "Сб", "Вс"]


@dataclass(frozen=True)
class Period:
    kind: str       # morning | evening — так же называется запись в очередности
    title: str
    times: tuple    # с какого часа каждая роспись
    end: int        # до какого часа последняя
    main: int       # роспись, которая идёт в очередность


MORNING = Period("morning", "Утро", (8, 10, 12), 16, 12)
EVENING = Period("evening", "Вечер", (16, 20, 22), 24, 16)
PERIODS = (MORNING, EVENING)
MORNING_TIMES = MORNING.times

# в очередности: «позиция с 12:00 | позиция с 16:00»
DAY_SEP = " | "

# справедливость по 5/6/11 и «не чаще 2 раз за 14 дней» (solver.solve fair=…); пока только для проверки на копии
FAIR_RULES = False
# строгий порядок: сначала неповтор + переходы, только потом «давно не был» (проверка на копии)
STRICT_ORDER = False
FAIR_DAYS = 14


def fmt_day(d: date) -> str:
    return f"{WEEKDAYS[d.weekday()]} {d:%d.%m}"


def presence(db, day, times):
    """{wid: set(времён росписей, когда человек на месте)}: на месте в t, если start ≤ t < end."""
    result = {}
    for s in db.shifts_on(day):
        if s["start"] is None:
            continue
        ts = {t for t in times if s["start"] <= t < s["end"]}
        if ts:
            result[s["waiter_id"]] = ts
    return result


def day_times(db, day, period):
    """С какого часа росписи в этот день: обычные часы периода + каждый час, когда кто-то
    приходит или уходит не по сетке (9-16, 11-23, 14-24…). Если состав в такой час
    не меняется, лишнюю роспись отбросит auto_counts."""
    first = period.times[0]
    hours = set(period.times)
    for s in db.shifts_on(day):
        if s["start"] is None:
            continue
        hours |= {h for h in (s["start"], s["end"]) if first < h < period.end}
    return tuple(sorted(hours))


def availability(db, day, times=MORNING_TIMES):
    """{время: сколько человек на месте}."""
    pres = presence(db, day, times)
    return {t: sum(t in ts for ts in pres.values()) for t in times}


def auto_counts(db, day, times=MORNING_TIMES):
    """Сколько человек в каждой росписи — по расписанию.

    -> (counts {время: размер схемы}, avail {время: сколько на месте}, notes).
    Если состав не меняется (с 10:00 и с 12:00 те же люди), вторая роспись не нужна:
    остаётся более ранняя, она действует и дальше.
    """
    sizes = sorted(layouts.load("morning"))
    pres = presence(db, day, times)
    people = {t: frozenset(w for w, ts in pres.items() if t in ts) for t in times}
    avail = {t: len(people[t]) for t in times}
    counts, notes = {}, []
    prev = None
    for t in times:
        n = avail[t]
        if n == 0:
            continue
        if prev is not None and people[t] == people[prev]:
            continue  # тот же состав — роспись с prev действует дальше
        if n > sizes[-1]:
            counts[t] = sizes[-1]
            notes.append(
                f"С {t}:00 на месте {n}, а самая большая схема — на {sizes[-1]}: "
                f"кто-то останется без позиции."
            )
        elif n not in sizes:
            notes.append(f"С {t}:00 на месте {n} — схемы на {n} человек нет, эту роспись пропускаю.")
            continue
        else:
            counts[t] = n
        prev = t
    return counts, avail, notes


@dataclass
class Part:
    period: Period
    slots: dict              # {время: Layout}
    result: solver.Result
    notes: list = field(default_factory=list)
    # повторы в главной росписи: [(wid, label, дата прошлого раза | None — в этот же день, смен назад)]
    repeat_info: list = field(default_factory=list)

    def until(self, t):
        """До какого часа действует роспись с t."""
        later = [x for x in sorted(self.slots) if x > t]
        return later[0] if later else self.period.end

    def main_labels(self):
        """{wid: (label, covers)} — позиции, которые идут в очередность."""
        r = self.result
        by_label = self.slots[r.main_time].by_label()
        return {wid: (label, by_label[label].covers) for label, wid in r.assign[r.main_time].items()}


@dataclass
class Draft:
    day: date
    parts: list              # [Part] — утро, вечер (пустые части пропущены)
    seed: int = 0
    notes: list = field(default_factory=list)
    names: dict = None       # {wid: имя} — снимок имён для архива; None — брать из базы
    shifts: dict = None      # {wid: (с, до)} — смены по расписанию на момент утверждения (из архива)


def _solve_part(db, day, period, seed, same_day):
    counts, avail, notes = auto_counts(db, day, day_times(db, day, period))
    head = f"{period.title}: " + (
        ", ".join(f"к {t}:00 — {n}" for t, n in avail.items() if n) or "по расписанию никого"
    )
    if not counts:
        return None, [head, *notes]
    all_layouts = layouts.load("morning")
    slots = {t: all_layouts[n] for t, n in counts.items()}
    pres = presence(db, day, tuple(slots))
    histories = {wid: db.history(wid, day, solver.FRESH_HORIZON) for wid in pres}
    people = [
        solver.Person(wid, "", ts, [c for _, c in histories[wid]], same_day=same_day.get(wid, []))
        for wid, ts in pres.items()
    ]
    fair = {} if STRICT_ORDER else None  # пустой словарь — двухшаговый расчёт без справедливости
    if FAIR_RULES:
        fair = {}
        for wid, h in histories.items():
            recent = [c for d, cs in h if (day - d).days <= FAIR_DAYS for c in cs]
            fair[wid] = (recent, sum(1 for c in recent if set(c) & set(solver.HOT)))
    result = solver.solve(people, slots, seed=seed, prefer_main=period.main, fair=fair)
    part = Part(period, slots, result, notes)
    part.people = {p.wid: p for p in people}
    part.history_days = {wid: [d for d, _ in h] for wid, h in histories.items()}
    update_repeats(part)
    return part, [head, *notes]


def update_repeats(part):
    """Пересчитать повторы главной росписи (после расчёта или после «поменять двоих»)."""
    people = getattr(part, "people", None)
    if people is None:  # роспись из архива — пересчитывать не из чего
        return
    r = part.result
    by_label = part.slots[r.main_time].by_label()
    part.repeat_info = []
    for label, wid in r.assign[r.main_time].items():
        k = solver.repeat_level(people[wid], by_label[label].covers)
        if k is not None and k < solver.BLOCK:
            ago = k + 1  # 0 — в этот же день, иначе смен назад
            when = part.history_days[wid][ago - 1] if ago > 0 else None
            part.repeat_info.append((wid, label, when, ago))


def make_auto_draft(db, day, seed=0):
    """Роспись на весь день: утро (8/10/12) и вечер (16/20/22) + часы прихода/ухода не по сетке.

    Число людей и схемы бот определяет сам по расписанию. Вечер считается после утра:
    у 12-часовой смены вечерняя позиция не должна совпадать с дневной.
    """
    parts, notes, same_day = [], [], {}
    for period in PERIODS:
        part, part_notes = _solve_part(db, day, period, seed, same_day)
        notes += part_notes
        if part:
            parts.append(part)
            for wid, (_, covers) in part.main_labels().items():
                same_day.setdefault(wid, []).append(set(covers))
    if not parts:
        raise ValueError(f"На {fmt_day(day)} не из чего составить роспись.\n" + "\n".join(notes))
    return Draft(day, parts, seed, notes)


def swap(draft, wid_a, wid_b):
    """Поменять двоих местами во всех росписях дня, где они оба стоят."""
    for part in draft.parts:
        for assign in part.result.assign.values():
            la = next((l for l, w in assign.items() if w == wid_a), None)
            lb = next((l for l, w in assign.items() if w == wid_b), None)
            if la and lb:
                assign[la], assign[lb] = wid_b, wid_a
    sync_same_day(None, draft)


def _names(db, draft):
    names = dict(db.waiter_names())
    names.update(draft.names or {})
    return names


def ensure_people(db, draft, part):
    """У росписи из архива нет данных об истории — восстановить, чтобы снова считать повторы."""
    if getattr(part, "people", None) is not None:
        return
    t = part.result.main_time
    present = [*part.result.assign[t].values(), *part.result.left_out.get(t, [])]
    hist = {w: db.history(w, draft.day, solver.FRESH_HORIZON) for w in present}
    part.people = {w: solver.Person(w, "", {t}, [c for _, c in hist[w]]) for w in present}
    part.history_days = {w: [d for d, _ in h] for w, h in hist.items()}


def other_part_zones(draft, part):
    """{wid: [covers]} — главная позиция человека в другой части дня (утро ↔ вечер)."""
    other = next((p for p in draft.parts if p is not part), None)
    return {w: [set(c)] for w, (_, c) in other.main_labels().items()} if other else {}


def sync_same_day(db, draft):
    """После любой правки дня: вечер заново сверяется с утром (у 12-часовой смены — разные зоны),
    повторы пересчитываются во всех частях. Совпадение показывается один раз — в вечерней части.
    db=None — только части, где история уже есть (свежий черновик)."""
    evening = next((p for p in draft.parts if p.period.kind == "evening"), None)
    zones = other_part_zones(draft, evening) if evening else {}
    for part in draft.parts:
        if db is not None:
            ensure_people(db, draft, part)
        if getattr(part, "people", None) is None:
            continue
        for w, person in part.people.items():
            person.same_day = zones.get(w, []) if part is evening else []
        update_repeats(part)


def repeat_phrase(label, when, ago):
    if when is None:
        return f"позиция {label} — та же зона, что у него(неё) утром (у 12-часовой смены утро и вечер — разные зоны)"
    back = "в прошлую смену" if ago == 1 else f"{ago} смены назад"
    return f"позиция {label} — уже был(а) на ней {when:%d.%m} ({back})"


def draft_images(db, draft, only=None):
    """-> [(время, png bytes)] от ранней росписи к поздней; only — только эти росписи."""
    # повторы на картинках не показываем — они только в тексте для менеджера
    wnames = _names(db, draft)
    out = []
    for part in draft.parts:
        for t in sorted(part.slots):
            if only is not None and t not in only:
                continue
            layout = part.slots[t]
            title = f"{fmt_day(draft.day)} · с {t}:00 до {part.until(t)}:00 · {layout.size} чел."
            left_out = part.result.left_out.get(t, [])
            footer = [("Без позиции:", ", ".join(wnames[w] for w in left_out))] if left_out else []
            footer += note_lines(db, draft.day)
            out.append((t, render.render(layout, part.result.assign[t], title, wnames, (), footer)))
    return out


def day_record(draft):
    """{wid: «3/4 | 9»} — позиции с 12:00 и с 16:00 (по ним считается правило «3 смены»)."""
    rec = {}
    for part in draft.parts:
        for wid, (label, _) in part.main_labels().items():
            rec.setdefault(wid, {})[part.period.kind] = label
    return {
        wid: DAY_SEP.join(x for x in (v.get("morning"), v.get("evening")) if x) for wid, v in rec.items()
    }


KIND_TITLE = (("morning", "утро"), ("evening", "вечер"))
NO_POSITION = "без поз."


def day_chains(draft):
    """{wid: {kind: [(с, до, позиция)]}} — где человек стоял в течение дня.
    Подряд одинаковые позиции склеиваются: 10–12 «4» и 12–16 «4» -> 10–16 «4»."""
    out = {}
    for part in draft.parts:
        for t in sorted(part.slots):
            end = part.until(t)
            spots = list(part.result.assign[t].items())
            spots += [(NO_POSITION, w) for w in part.result.left_out.get(t, [])]
            for label, w in spots:
                seq = out.setdefault(w, {}).setdefault(part.period.kind, [])
                if seq and seq[-1][2] == label and seq[-1][1] == t:
                    seq[-1] = (seq[-1][0], end, label)
                else:
                    seq.append((t, end, label))
    return out


def chain_short(chain):
    """«утро 3/4→4, вечер 9» — коротко, для ячейки и сообщения."""
    return ", ".join(
        f"{title} " + "→".join(label for _, _, label in chain[kind])
        for kind, title in KIND_TITLE if chain.get(kind)
    )


def chain_long(chain):
    """«утро: 8–10 3/4, 10–16 4\\nвечер: 16–24 9» — по часам, для примечания."""
    return "\n".join(
        f"{title}: " + ", ".join(f"{a}–{b} {label}" for a, b, label in chain[kind])
        for kind, title in KIND_TITLE if chain.get(kind)
    )


def legacy_short(labels):
    """{kind: label} записи очередности без подробностей (дни до бота) -> «утро 4, вечер в1»."""
    return ", ".join(f"{title} {labels[kind]}" for kind, title in KIND_TITLE if labels.get(kind))


def archive_chains(db, first=None, last=None):
    """{(wid, day): цепочка} по всем утверждённым в боте дням периода."""
    q, args = "SELECT day FROM archive", ()
    if first and last:
        q, args = q + " WHERE day BETWEEN ? AND ?", (first.isoformat(), last.isoformat())
    out = {}
    for (d,) in db.con.execute(q, args).fetchall():
        saved = archived_draft(db, date.fromisoformat(d))
        if saved:
            for wid, chain in day_chains(saved[0]).items():
                out[wid, saved[0].day] = chain
    return out


def note_lines(db, day, width=95):
    """Заметка менеджера к дню -> строки подвала картинки [(«Заметка:», текст), («», продолжение)…]."""
    text = db.day_note(day) if hasattr(db, "day_note") else ""
    out, line = [], ""
    for word in " ".join(text.split()).split(" "):
        if line and len(line) + 1 + len(word) > width:
            out.append(line)
            line = word
        else:
            line = f"{line} {word}".strip()
    if line:
        out.append(line)
    return [("Заметка:" if i == 0 else "", s) for i, s in enumerate(out[:4])]


def draft_text(db, draft, header=None):
    wnames = _names(db, draft)
    lines = [header or f"Роспись на {fmt_day(draft.day)} (черновик)"]
    note = db.day_note(draft.day) if hasattr(db, "day_note") else ""
    if note:
        lines.append(f"📝 {note}")
    warn_lines = [
        f"  {wnames[wid]} — {repeat_phrase(label, when, ago)}"
        for part in draft.parts
        for wid, label, when, ago in part.repeat_info
    ]
    if warn_lines:
        lines += [
            "",
            "⚠️ ОБРАТИТЕ ВНИМАНИЕ — без повторов составить не получилось, "
            "у этих людей позиция повторяется (на картинках это не показывается):",
            *warn_lines,
            "",
        ]
    lines += draft.notes
    lines.append(
        "Макеты: "
        + ", ".join(
            f"{t}–{part.until(t)} на {part.slots[t].size}" for part in draft.parts for t in sorted(part.slots)
        )
    )
    mains = " и ".join(f"с {p.result.main_time}:00" for p in draft.parts)
    lines += ["", "В очередность (кто где стоял в течение дня):"]
    for wid, chain in sorted(day_chains(draft).items(), key=lambda kv: wnames[kv[0]]):
        lines.append(f"  {wnames[wid]} — {chain_short(chain)}")
    lines.append(f"Для правила «не повторять 3 смены» считаются позиции {mains}.")
    for part in draft.parts:
        r = part.result
        if r.moves:
            lines += ["", f"↔️ {part.period.title}: меняют зону в течение смены:"]
            for wid, t in r.moves:
                lines.append(f"  {wnames[wid]} (роспись с {t}:00)")
        for t, wids in r.left_out.items():
            lines += ["", f"❔ С {t}:00 на месте, но без позиции: " + ", ".join(wnames[w] for w in wids)]
    return "\n".join(lines)


def approve(db, draft, approved_by=""):
    """Записать в очередность и сохранить роспись в архив."""
    for part in draft.parts:
        rows = [(wid, label, covers) for wid, (label, covers) in part.main_labels().items()]
        db.replace_day_assignments(draft.day, part.period.kind, rows)
    db.save_archive(draft.day, draft_to_dict(db, draft), approved_by)


# --- кто-то не вышел ---------------------------------------------------------
W_KEEP = 3       # «остаться там же, где стоял в этой росписи» — важнее всего
W_NEIGHBOR = 1   # и не уходить далеко от зоны в соседних росписях


def slots_with(draft, wid):
    """[время] — росписи дня, где человек стоит или числится без позиции."""
    out = []
    for part in draft.parts:
        for t in sorted(part.slots):
            if wid in part.result.assign[t].values() or wid in part.result.left_out.get(t, []):
                out.append(t)
    return out


def rebuild_without(db, draft, absent, times, note=True):
    """Человек absent не вышел: переделать только росписи times, остальным — минимум изменений.

    Меняет draft на месте. -> строки «что изменилось» для менеджера.
    """
    all_layouts = layouts.load("morning")
    names = _names(db, draft)
    report = []
    for t in sorted(times):
        part = next(p for p in draft.parts if t in p.slots)
        r = part.result
        old_lay = part.slots[t]
        present = [w for w in r.assign[t].values() if w != absent]
        present += [w for w in r.left_out.get(t, []) if w != absent]
        size = min(old_lay.size, len(present))
        if size == old_lay.size:
            lay = old_lay
        elif size in all_layouts:
            lay = all_layouts[size]
        else:
            raise ValueError(f"С {t}:00 остаётся {len(present)} чел., а схемы на {size} нет")
        report += reslot(db, draft, t, present, lay, skip={absent})
    for part in draft.parts:
        part.result.moves = solver.compute_moves(part.result.assign, part.slots)
    when = ", ".join(f"с {t}:00" for t in sorted(times))
    if note:
        draft.notes.append(f"🤒 {names[absent]} не вышел(а) — переделаны росписи {when}.")
    return report


def resize_slot(db, draft, t, size, exclude=()):
    """Роспись с t — по схеме на size человек (кого убрать, решает бот, или exclude — названные
    менеджером). Остальные по возможности на своих местах. Меняет draft. -> строки «что изменилось»."""
    all_layouts = layouts.load("morning")
    if size not in all_layouts:
        raise ValueError(f"Схемы на {size} человек нет (есть на {min(all_layouts)}–{max(all_layouts)})")
    part = next(p for p in draft.parts if t in p.slots)
    r = part.result
    present = [w for w in [*r.assign[t].values(), *r.left_out.get(t, [])] if w not in exclude]
    if len(present) < size:
        raise ValueError(f"С {t}:00 на месте {len(present)} чел. — на {size} не хватает людей")
    report = reslot(db, draft, t, present, all_layouts[size])
    if exclude:
        r.left_out[t] = list(dict.fromkeys([*r.left_out.get(t, []), *exclude]))
    part.result.moves = solver.compute_moves(r.assign, part.slots)
    return report


def reslot(db, draft, t, present, lay, skip=(), keep=False):
    """Переделать одну роспись (с t) для людей present по схеме lay с минимумом изменений:
    каждый держится за свою позицию в этой росписи и за зону в соседних. -> строки для менеджера.
    keep — остальных не двигать ради очередности (команда «добавь»: менеджер решил сам)."""
    names = _names(db, draft)
    part = next(p for p in draft.parts if t in p.slots)
    r = part.result
    old_lay, old = part.slots[t], dict(r.assign[t])
    old_where = {w: l for l, w in old.items()}
    times_sorted = sorted(part.slots)
    i = times_sorted.index(t)
    neighbors = [times_sorted[j] for j in (i - 1, i + 1) if 0 <= j < len(times_sorted)]
    old_cov = {p.label: p.covers for p in old_lay.positions}
    anchors = {}
    for w in present:
        a = []
        if w in old_where:
            a.append((old_cov[old_where[w]], W_KEEP))
        for nt in neighbors:
            nl = next((l for l, x in r.assign[nt].items() if x == w), None)
            if nl:
                a.append((part.slots[nt].by_label()[nl].covers, W_NEIGHBOR))
        if a:
            anchors[w] = a

    is_main = t == r.main_time
    # у 12-часовой смены утро и вечер — разные зоны: в обе стороны (утро переделывают и после вечера)
    same_day = other_part_zones(draft, part) if is_main else {}
    histories = {w: db.history(w, draft.day, solver.FRESH_HORIZON) for w in present} if is_main else {}
    people = [
        solver.Person(w, "", {t}, [c for _, c in histories.get(w, [])], same_day=same_day.get(w, []))
        for w in present
    ]
    assign, left_out = solver.resolve_slot(people, lay, anchors, main=is_main and not keep)
    r.assign[t] = assign
    part.slots[t] = lay
    if left_out:
        r.left_out[t] = left_out
    else:
        r.left_out.pop(t, None)
    if is_main:
        part.people = {p.wid: p for p in people}
        part.history_days = {w: [d for d, _ in h] for w, h in histories.items()}
    sync_same_day(db, draft)

    new_where = {w: l for l, w in assign.items()}
    head = f"Роспись с {t}:00 до {part.until(t)}:00"
    if lay.size != old_lay.size:
        head += f" — теперь по схеме на {lay.size} (была на {old_lay.size})"
    lines = [
        f"  {names[w]}: {old_where.get(w, 'без позиции')} → {new_where.get(w, 'без позиции')}"
        for w in sorted(set(old_where) | set(new_where), key=lambda w: names[w])
        if w not in skip and old_where.get(w) != new_where.get(w)
    ]
    return [head + ":", *(lines or ["  остальные остались на своих позициях"])]


# --- архив -------------------------------------------------------------------
PERIOD_BY_KIND = {p.kind: p for p in PERIODS}


def draft_to_dict(db, draft):
    wnames = _names(db, draft)
    parts = []
    wids = set()
    for part in draft.parts:
        r = part.result
        for assign in r.assign.values():
            wids |= set(assign.values())
        for out in r.left_out.values():
            wids |= set(out)
        parts.append({
            "kind": part.period.kind,
            "main_time": r.main_time,
            "slots": {str(t): lay.to_dict() for t, lay in part.slots.items()},
            "assign": {str(t): a for t, a in r.assign.items()},
            "left_out": {str(t): w for t, w in r.left_out.items()},
            "moves": [list(m) for m in r.moves],
            "repeats": [
                [wid, label, when.isoformat() if when else None, ago]
                for wid, label, when, ago in part.repeat_info
            ],
        })
    hours = {s["waiter_id"]: [s["start"], s["end"]] for s in db.shifts_on(draft.day) if s["start"] is not None}
    return {
        "day": draft.day.isoformat(),
        "notes": draft.notes,
        "names": {str(w): wnames[w] for w in wids},
        "parts": parts,
        # смены, по которым роспись составлена — чтобы потом заметить, что расписание поменяли
        "shifts": {str(w): hours[w] for w in wids if w in hours},
    }


def draft_from_dict(data):
    parts = []
    for p in data["parts"]:
        period = PERIOD_BY_KIND[p["kind"]]
        slots = {int(t): layouts.Layout.from_dict(d) for t, d in p["slots"].items()}
        result = solver.Result(
            assign={int(t): a for t, a in p["assign"].items()},
            main_time=p["main_time"],
            moves=[tuple(m) for m in p["moves"]],
            left_out={int(t): w for t, w in p["left_out"].items()},
        )
        part = Part(period, slots, result)
        part.repeat_info = [
            (wid, label, date.fromisoformat(when) if when else None, ago) for wid, label, when, ago in p["repeats"]
        ]
        parts.append(part)
    names = {int(w): n for w, n in data["names"].items()}
    shifts = {int(w): tuple(h) for w, h in data["shifts"].items()} if "shifts" in data else None
    return Draft(date.fromisoformat(data["day"]), parts, notes=data["notes"], names=names, shifts=shifts)


def archived_draft(db, day):
    """-> (Draft, «утверждена 28.09 21:40, Иван») или None."""
    saved = db.load_archive(day)
    if not saved:
        return None
    data, approved_at, approved_by = saved
    info = f"утверждена {approved_at[8:10]}.{approved_at[5:7]} в {approved_at[11:16]}"
    if approved_by:
        info += f", {approved_by}"
    return draft_from_dict(data), info


def roster_changes(db, day):
    """Утверждённая роспись против расписания, каким оно стало потом. -> строки (пусто — всё сходится).

    Ловим: в росписи есть человек, которого в расписании больше нет; в расписании есть тот, кого нет
    в росписи; человек стоит в росписи в часы, когда по расписанию уже не работает. (Обратное —
    «работает дольше, чем стоит в росписи» — не ловим: так бывает после «кто-то не вышел» на часть дня.)
    """
    saved = archived_draft(db, day)
    if not saved:
        return []
    draft = saved[0]
    names = _names(db, draft)
    shifts = {s["waiter_id"]: s for s in db.shifts_on(day) if s["start"] is not None}
    in_roster = {}  # wid -> {время}
    for part in draft.parts:
        for t in part.slots:
            for w in [*part.result.assign[t].values(), *part.result.left_out.get(t, [])]:
                in_roster.setdefault(w, set()).add(t)
    out = []
    for w in sorted(set(in_roster) - set(shifts), key=lambda w: names.get(w, "")):
        out.append(f"• {names.get(w, '?')} — в росписи есть, а в расписании на этот день его (её) больше нет")
    for w in sorted(set(shifts) - set(in_roster), key=lambda w: names.get(w, "")):
        s = shifts[w]
        out.append(f"• {names.get(w, s['name'])} — в расписании {s['start']}-{s['end']}, а в росписи его (её) нет")
    for w in sorted(set(in_roster) & set(shifts), key=lambda w: names.get(w, "")):
        s = shifts[w]
        now = (s["start"], s["end"])
        if draft.shifts is not None:  # знаем, по каким часам составляли
            was = draft.shifts.get(w)
            if was and tuple(was) != now:
                out.append(f"• {names.get(w, s['name'])} — смена была {was[0]}-{was[1]}, теперь {now[0]}-{now[1]}")
            continue
        extra = sorted(t for t in in_roster[w] if not s["start"] <= t < s["end"])  # старые записи архива
        if extra:
            out.append(f"• {names.get(w, s['name'])} — в расписании теперь {s['start']}-{s['end']}, а в росписи стоит "
                       + ", ".join(f"с {t}:00" for t in extra))
    return out


def load_schedule(db, path):
    days, shifts, report = schedule_parser.parse_schedule(path)
    db.replace_shifts(days, shifts)
    return report


def load_rotation(db, path):
    return rotation_import.import_rotation(db, path)


def day_cells(db, rows, first=None, last=None):
    """Тексты для таблиц очередности: {(wid, day): (коротко, подробно по часам | None)}.

    rows — записи assignments (day, waiter_id, kind, label). За дни, утверждённые в боте,
    берётся полная цепочка из архива; за дни до бота — только позиции из очередности.
    """
    chains = archive_chains(db, first, last)
    labels = {}
    for r in rows:
        day = r["day"] if isinstance(r["day"], date) else date.fromisoformat(r["day"])
        labels.setdefault((r["waiter_id"], day), {})[r["kind"]] = r["label"]
    out = {}
    for key in set(labels) | set(chains):
        chain = chains.get(key)
        if chain:
            out[key] = (chain_short(chain), chain_long(chain))
        else:
            out[key] = (legacy_short(labels[key]), None)
    return out


def put_day_cell(ws, row, col, short, long=None):
    """Ячейка очередности: коротко в тексте, по часам — в примечании (видно при наведении)."""
    c = ws.cell(row, col, short)
    c.number_format = "@"  # текст: Excel не превратит «3/4» в дату
    c.alignment = Alignment(horizontal="center", vertical="center")
    if long:
        note = Comment(long, "Бот росписи")
        note.width, note.height = 260, 24 + 18 * (long.count("\n") + 1)
        c.comment = note
    return c


def export_rotation(db, path):
    """Очередность в Excel: строки — люди, столбцы — даты.

    В ячейке коротко: «утро 3/4→4, вечер 9»; в примечании — по часам:
    «утро: 8–10 3/4, 10–16 4 / вечер: 16–24 9».
    """
    rows = db.all_assignments()
    days = sorted({date.fromisoformat(r["day"]) for r in rows})
    people = sorted({(r["key"], r["waiter_id"], r["name"]) for r in rows})
    cells = day_cells(db, rows)
    wb = openpyxl.Workbook()
    ws = wb.active
    ws.title = "Очередность"
    ws.cell(1, 1, "Официанты").font = Font(bold=True)
    for j, d in enumerate(days, start=2):
        c = ws.cell(1, j, fmt_day(d))
        c.font = Font(bold=True)
        c.alignment = Alignment(horizontal="center")
        ws.column_dimensions[get_column_letter(j)].width = 20
    for i, (_, wid, name) in enumerate(people, start=2):
        ws.cell(i, 1, name)
        for j, d in enumerate(days, start=2):
            if (wid, d) in cells:
                put_day_cell(ws, i, j, *cells[wid, d])
    ws.cell(len(people) + 3, 1, "«утро 3/4→4, вечер 9» — позиции по порядку в течение дня. "
                                "Наведите на ячейку — будет по часам (за дни, составленные в боте).")
    ws.column_dimensions["A"].width = 26
    ws.freeze_panes = "B2"
    wb.save(path)
