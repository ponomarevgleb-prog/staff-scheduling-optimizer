"""Текстовые команды менеджера для открытой росписи — по шаблонам, без ИИ.

  «поменяй Киселева и Рябинину с 10»      — поменять двоих (без часа — во всех росписях, где оба);
  «Киселев на 5 с 12», «на 7 поставь Иванова с 16» — поставить на позицию (кто там стоял —
                                              на его место или «без позиции»);
  «позиция 7 пустая с 16»                    — позицию никем не занимать (менеджер впишет сам);
  «переделай с 10 на 10 человек [без Иванова]» — роспись по схеме на другое число людей;
  «добавь Лесникова с 12 [на 3/4]»            — поставить в роспись человека сверх расписания
                                              (схема — на число людей; остальные по возможности на местах);
  «убери Иванова с 20», «Иванов ушёл в 20»   — человека больше нет с этого часа (без часа — весь день);
  «Лесников вместо Дарунова с 12»             — первый встаёт на позицию второго.
Если росписи с этого часа нет (состав не менялся), бот сам начнёт новую роспись с этого часа.

Фамилии — в любом падеже и регистре («Киселева», «киселёв»): сравнивается начало слова.
Часы — «с 12», «с 12:00», «в 12», «к 12», «с 12-ти», «с двенадцати». Позиции — «5», «5-ю», «пятую», «5/6» = «6/5».
"""
import re
from dataclasses import dataclass, field

from . import layouts, service, solver

EXAMPLES = (
    "Примеры команд для открытой росписи:\n"
    "• поменяй Киселева и Рябинину с 10\n"
    "• Киселев на 5 с 12\n"
    "• позиция 7 пустая с 16\n"
    "• переделай с 10 на 10 человек (можно добавить: без Иванова)\n"
    "• добавь Лесникова с 12 на 3/4 (позицию можно не писать — выберет бот)\n"
    "• убери Иванова с 20 (ушёл, заболел; без часа — на весь день)\n"
    "• Лесников вместо Дарунова с 12\n"
    "Час — начало росписи («с 10»). Если росписи с этого часа нет — бот её начнёт.\n"
    "Несколько команд — каждая с новой строки."
)
SWAP_WORDS = ("помен", "смени", "обмен", "махни", "местами", "перестав")
ADD_WORDS = ("добав", "допиши", "пришел", "пришла", "придет", "вышел с", "вышла с", "выходит с", "выйдет с",
             "дополнит", "сверх", "плюс ")
NOT_CAME = ("не выш", "не выход", "не выйд", "не прид", "не приш")
REMOVE_WORDS = ("убери", "убрать", "уберите", "удали", "не вышел", "не вышла", "не выйдет", "ушел", "ушла", "уйдет",
                "уходит", "отпусти", "отпустили", "заболел", "домой", "вычеркни")
EMPTY_WORDS = ("пуст", "никого", "никому", "не занимать", "не ставить", "свободн")
INSTEAD_WORDS = ("вместо", "заменит", "замени ")
NO_POSITION = "без позиции"

# порядковые и «с двенадцати» — в цифры
ORDINALS = {"перв": 1, "втор": 2, "трет": 3, "четверт": 4, "пят": 5, "шест": 6, "седьм": 7, "восьм": 8,
            "девят": 9, "десят": 10, "одиннадцат": 11, "двенадцат": 12}
HOURS = {"восьми": 8, "девяти": 9, "десяти": 10, "одиннадцати": 11, "двенадцати": 12, "полудня": 12,
         "часа": 13, "тринадцати": 13, "четырнадцати": 14, "пятнадцати": 15, "шестнадцати": 16,
         "семнадцати": 17, "восемнадцати": 18, "девятнадцати": 19, "двадцати": 20}


@dataclass
class Command:
    kind: str                      # swap | put | empty | resize | add | remove | instead
    people: list = field(default_factory=list)
    label: str = None
    time: int = None
    size: int = None
    exclude: list = field(default_factory=list)


class CommandError(ValueError):
    """Команду поняли, но выполнить нельзя (или поняли не до конца) — текст для менеджера."""


def _norm(s):
    return s.lower().replace("ё", "е")


def _same_surname(word, surname):
    """«Киселева» ~ «Киселев», «Рябинину» ~ «Рябинина»: общее начало почти во всё слово."""
    w, s = _norm(word), _norm(surname)
    common = 0
    for a, b in zip(w, s):
        if a != b:
            break
        common += 1
    return common >= max(4, len(s) - 2) and abs(len(w) - len(s)) <= 3


def _match(word, wnames):
    found = [w for w, name in wnames.items() if name and _same_surname(word, name.split()[0])]
    if len(found) > 1:
        exact = [w for w in found if _norm(wnames[w].split()[0]) == _norm(word)]
        if len(exact) != 1:
            raise CommandError(f"«{word}» — похоже на нескольких: "
                               + ", ".join(wnames[w] for w in found) + ". Напишите фамилию точнее.")
        found = exact
    return found


def find_people(text, wnames, everyone=None):
    """Фамилии из текста -> [(слово, wid)] по порядку. Сначала ищем среди тех, кто в росписи,
    потом (everyone) — среди всех официантов. Несколько похожих — CommandError."""
    out = []
    for word in re.findall(r"[А-Яа-яЁё]{3,}", text):
        found = _match(word, wnames) or (_match(word, everyone) if everyone else [])
        if found and found[0] not in (w for _, w in out):
            out.append((word, found[0]))
    return out


def _clean(text):
    """Привести к одному виду: регистр, ё, «12:00»→«12», «12-ти»→«12», «пятую»→«5», «с двенадцати»→«с 12»."""
    s = _norm(text)
    s = re.sub(r"[–—]", "-", s)
    s = re.sub(r"\b(\d{1,2})[:.]00\b", r"\1", s)
    s = re.sub(r"\b(\d{1,2})\s*-?\s*(?:ти|ми|ью|ю|ую|я|ая|й|ой|ий|го|ого|ое|ым)\b", r"\1", s)
    s = re.sub(r"\b(\d{1,2})\s*(?:ч|час|часа|часов)\b", r"\1", s)
    stems = "|".join(ORDINALS)
    s = re.sub(rf"\b({stems})(?:ую|ой|ая|ый|ий|ья|ью|ье|ое|ого|ей|ую)\b", lambda m: str(ORDINALS[m.group(1)]), s)
    s = re.sub(r"\b(" + "|".join(HOURS) + r")\b", lambda m: str(HOURS[m.group(1)]), s)
    s = re.sub(r"\s*([/\\])\s*", "/", s).replace("\\", "/")
    return s


def _unknown(text, found):
    """Слова с большой буквы (кроме первого), которые не узнали как фамилию, — для подсказки."""
    known = {w for w, _ in found}
    return [m.group() for m in re.finditer(r"[А-ЯЁ][а-яё]{2,}", text) if m.start() > 0 and m.group() not in known]


def parse(text, wnames, everyone=None):
    """Текст -> Command; None — это не команда (например, просто дата). CommandError — не до конца понятно.
    wnames — кто есть в росписи; everyone — все официанты (человека в росписи ещё нет)."""
    low = _clean(text)
    rest = low
    size = None
    m = re.search(r"(?:на\s*)?(\d{1,2})\s*(?:чел|человек|официант)", rest)
    if m:
        size = int(m.group(1))
        rest = rest[:m.start()] + " " + rest[m.end():]
        if re.search(r"\d{1,2}\s*(?:чел|человек|официант)", rest):
            raise CommandError("Похоже, тут несколько команд в одной строке — напишите каждую с новой строки, "
                               "например:\nпеределай с 10 на 9 человек\nпеределай с 12 на 10 человек")
    time = None
    m = re.search(r"(?:^|[\s,(])(?:с|со|от|в|к|после|начиная с)\s*(\d{1,2})(?:\s*(?:до|-)\s*\d{1,2})?(?![\d/])", rest)
    if m:
        time = int(m.group(1))
        rest = rest[:m.start()] + " " + rest[m.end():]
    label = None
    m = re.search(r"(?:на\s+позицию|позици[яюие]|поз\.?|на)\s*(\d{1,2}(?:/\d{1,2})*)(?![\d.:])", rest) or \
        re.search(r"(?<![\d/.:])(\d{1,2}(?:/\d{1,2})*)\s*(?:позици|поз\b)", rest)
    if m:
        label = m.group(1)
        rest = rest[:m.start()] + " " + rest[m.end():]
    if time is None:  # «… 12:00» без предлога — час, если позиция уже нашлась или её нет в тексте
        m = re.search(r"(?<![\d/])(\d{1,2})(?:[:.]00)(?!\d)", _norm(text))
        if m:
            time = int(m.group(1))
    empty = any(w in low for w in EMPTY_WORDS)
    if label is None and (empty or "убери позиц" in low):
        m = re.search(r"(?<![\d/.:])(\d{1,2}(?:/\d{1,2})*)(?![\d/.:])", rest)
        if m:
            label = m.group(1)

    found = find_people(text, wnames, everyone)
    people = [w for _, w in found]
    unknown = _unknown(text, found)
    miss = f" Не нашёл фамилию: {', '.join(unknown)}." if unknown else ""

    if size is not None:
        if time is None:
            raise CommandError("Какую роспись переделать? Напишите час начала, например: «переделай с 10 на 10 человек».")
        return Command("resize", time=time, size=size, exclude=people if "без" in low else [])
    if any(w in low for w in INSTEAD_WORDS):
        if len(people) != 2:
            raise CommandError("Кто вместо кого? Например: «Лесников вместо Дарунова с 12»." + miss)
        return Command("instead", people=people, time=time)
    if any(w in low for w in NOT_CAME) and label is None:
        if len(people) != 1:
            raise CommandError("Кого убрать? Нужна одна фамилия, например: «Иванов не вышел»." + miss)
        return Command("remove", people=people, time=time)
    if any(w in low for w in ADD_WORDS):
        if len(people) != 1:
            raise CommandError("Кого добавить? Нужна одна фамилия, например: «добавь Лесникова с 12 на 3/4»." + miss)
        if time is None:
            raise CommandError("С какого часа добавить? Например: «добавь Лесникова с 12».")
        return Command("add", people=people, label=label, time=time)
    if (empty or "убери позиц" in low) and not people:
        if label is None:
            raise CommandError("Какую позицию оставить пустой? Например: «позиция 7 пустая с 16».")
        return Command("empty", label=label, time=time)
    if any(w in low for w in REMOVE_WORDS) and label is None:
        if len(people) != 1:
            raise CommandError("Кого убрать? Нужна одна фамилия, например: «убери Иванова с 20»." + miss)
        return Command("remove", people=people, time=time)
    if any(w in low for w in SWAP_WORDS) or (len(people) == 2 and label is None):
        if len(people) != 2:
            raise CommandError("Кого поменять? Нужны две фамилии, например: «поменяй Киселева и Рябинину с 10»." + miss)
        return Command("swap", people=people, time=time)
    if label is not None and len(people) == 1:
        return Command("put", people=people, label=label, time=time)
    if label is not None and len(people) > 1:
        raise CommandError("Тут несколько человек и позиция — напишите каждого с новой строки, например:\n"
                           "Киселев на 5 с 12\nИванов на 7 с 12")
    if people or label is not None or unknown and time is not None or any(
            w in low for w in ("постав", "передела", "позици", *ADD_WORDS, *REMOVE_WORDS)):
        raise CommandError("Не понял команду." + miss + "\n" + EXAMPLES)
    return None


# --- выполнение ---------------------------------------------------------------------
def _where(part, t, wid):
    """Позиция человека в росписи t, NO_POSITION — на месте, но без позиции; None — его нет."""
    for label, w in part.result.assign[t].items():
        if w == wid:
            return label
    return NO_POSITION if wid in part.result.left_out.get(t, []) else None


def _slots(draft):
    return [(t, part) for part in draft.parts for t in sorted(part.slots)]


def _has_label(layout, label):
    return _resolve(layout, label) is not None


def _resolve(layout, label):
    """Позиция схемы по тому, как её написал менеджер: «6/5» = «5/6»; «3» — если «3» есть только в одной."""
    labels = [p.label for p in layout.positions]
    if label in labels:
        return label
    want = set(label.split("/"))
    same = [l for l in labels if set(l.split("/")) == want]
    if same:
        return same[0]
    if len(want) == 1:
        near = [l for l in labels if want <= set(l.split("/"))]
        if len(near) == 1:
            return near[0]
    return None


def _pick(draft, cmd, ok):
    """Росписи, к которым относится команда. ok(t, part) — подходит ли роспись."""
    if cmd.time is not None:
        t, p = next((t, p) for t, p in _slots(draft) if t == cmd.time)  # роспись уже начата _ensure_slot
        if cmd.label is not None and (not cmd.people or _where(p, t, cmd.people[0]) is not None):
            _label_in(p, t, cmd.label)  # роспись есть, а такой позиции в её схеме нет — подсказать какие есть
        return [(t, p)] if ok(t, p) else []
    return [(t, p) for t, p in _slots(draft) if ok(t, p)]


def _label_in(part, t, label):
    lay = part.slots[t]
    got = _resolve(lay, label)
    if got:
        return got
    labels = [p.label for p in lay.positions]
    want = set(label.split("/"))
    near = [l for l in labels if want & set(l.split("/"))]
    hint = f" Есть: {', '.join(near)}." if near else f" Есть: {', '.join(labels)}."
    other = [n for n, l in sorted(layouts.load('morning').items()) if _has_label(l, label)]
    if other:
        hint += (f" «{label}» есть в схеме на {', '.join(map(str, other))} — чтобы она появилась, добавьте человека "
                 f"(«добавь Фамилия с {t}») или «переделай с {t} на {other[0]} человек».")
    raise CommandError(f"В росписи с {t}:00 (схема на {lay.size}) позиции «{label}» нет.{hint}")


def _set(part, t, wid, label):
    """Поставить wid на label (None — без позиции), не трогая остальных."""
    r = part.result
    for l, w in list(r.assign[t].items()):
        if w == wid:
            del r.assign[t][l]
    out = [w for w in r.left_out.get(t, []) if w != wid]
    if label is None:
        out.append(wid)
    else:
        r.assign[t][label] = wid
    if out:
        r.left_out[t] = out
    else:
        r.left_out.pop(t, None)


def _fix_main(part):
    """Какая роспись идёт в очередность — по тому же правилу, что при расчёте (solver.solve)."""
    r, biggest = part.result, max(lay.size for lay in part.slots.values())
    main = part.period.main
    new = main if main in part.slots and part.slots[main].size == biggest else max(
        part.slots, key=lambda t: (part.slots[t].size, t))
    if new != r.main_time:
        r.main_time = new
        part.people = None  # история считалась для прежней главной — пересоберёт ensure_people


def _ensure_slot(draft, t):
    """Росписи с t нет (состав не менялся) — начать её копией той, что действует в t. -> строка или None."""
    if any(t in p.slots for p in draft.parts):
        return None
    part = next((p for p in draft.parts if min(p.slots) < t < p.period.end), None)
    if part is None:
        have = ", ".join(f"с {x}" for x, _ in _slots(draft))
        raise CommandError(f"Росписи с {t}:00 нет и начать её не из чего. Росписи дня: {have}.")
    prev = max(x for x in part.slots if x < t)
    r = part.result
    part.slots[t] = part.slots[prev]
    r.assign[t] = dict(r.assign[prev])
    if r.left_out.get(prev):
        r.left_out[t] = list(r.left_out[prev])
    _fix_main(part)
    return f"Новая роспись с {t}:00 (роспись с {prev}:00 теперь до {t}:00)."


def _add(db, draft, cmd):
    """Человек сверх расписания с cmd.time: во все росписи этой части дня с этого часа, где его нет."""
    wid, sizes = cmd.people[0], layouts.load("morning")
    part = next(p for p in draft.parts if cmd.time in p.slots)
    times = [t for t in sorted(part.slots) if t >= cmd.time and _where(part, t, wid) is None]
    if cmd.time not in times:
        raise CommandError(f"{service._names(db, draft)[wid]} уже стоит в росписи с {cmd.time}:00.")
    for t in times:
        r = part.result
        present = [*r.assign[t].values(), *r.left_out.get(t, []), wid]
        fit = [n for n in sizes if n <= len(present)]
        if not fit:
            raise CommandError(f"С {t}:00 будет {len(present)} чел. — схемы на столько нет.")
        old = part.slots[t]
        lay = old if old.size == max(fit) else sizes[max(fit)]
        part.slots[t] = lay
        _fix_main(part)  # схема стала больше — эта роспись может стать главной (идёт в очередность)
        part.slots[t] = old  # reslot сам сравнит со старой схемой
        service.reslot(db, draft, t, present, lay, keep=True)
    if cmd.label is not None:
        label = _label_in(part, cmd.time, cmd.label)
        mine, holder = _where(part, cmd.time, wid), part.result.assign[cmd.time].get(label)
        _set(part, cmd.time, wid, label)
        if holder is not None and holder != wid:
            _set(part, cmd.time, holder, None if mine == NO_POSITION else mine)
    return times


def _remove(db, draft, cmd, names):
    """Человека нет с cmd.time (без часа — весь день): переделать эти росписи, остальные — на местах."""
    wid = cmd.people[0]
    times = [t for t in service.slots_with(draft, wid) if cmd.time is None or t >= cmd.time]
    if not times:
        when = f" с {cmd.time}:00" if cmd.time is not None else ""
        raise CommandError(f"{names[wid]} и так нет в росписи{when}.")
    try:
        service.rebuild_without(db, draft, wid, times, note=False)
    except ValueError as e:
        raise CommandError(str(e)) from None
    return times


def _instead(draft, cmd, names):
    """«X вместо Y»: X встаёт на позицию Y; если X был в росписи — меняются местами, иначе Y — без позиции."""
    x, y = cmd.people
    fit = _pick(draft, cmd, lambda t, p: _where(p, t, y) not in (None, NO_POSITION))
    if not fit:
        raise CommandError(f"{names[y]} не стоит на позиции" + (f" с {cmd.time}:00." if cmd.time else " в этот день."))
    for t, p in fit:
        ly, lx = _where(p, t, y), _where(p, t, x)
        _set(p, t, x, ly)
        _set(p, t, y, None if lx in (None, NO_POSITION) else lx)
    return [t for t, _ in fit]


def apply(db, draft, cmd):
    """Выполнить команду (draft меняется на месте). -> (затронутые росписи [t], строки «что изменилось»)."""
    names = service._names(db, draft)
    sizes_before = {t: p.slots[t].size for t, p in _slots(draft)}
    new_slot = _ensure_slot(draft, cmd.time) if cmd.time is not None else None
    note = None
    before = {(t, w): _where(p, t, w) for t, p in _slots(draft)
              for w in [*p.result.assign[t].values(), *p.result.left_out.get(t, [])]}
    if cmd.kind == "put" and cmd.time is not None:
        part = next(p for p in draft.parts if cmd.time in p.slots)
        if _where(part, cmd.time, cmd.people[0]) is None:  # «Лесников на 3/4 с 12», а его в этой росписи нет
            cmd.kind = "add"
    if cmd.kind == "resize":
        try:
            report = service.resize_slot(db, draft, cmd.time, cmd.size, exclude=cmd.exclude)
        except ValueError as e:
            hint = ("\nЕсли вышел кто-то сверх расписания — «добавь Фамилия с "
                    f"{cmd.time}», бот сам возьмёт схему побольше.") if "не хватает" in str(e) else ""
            raise CommandError(f"{e}{hint}") from None
        touched = [cmd.time]
    elif cmd.kind == "add":
        touched = _add(db, draft, cmd)
    elif cmd.kind == "remove":
        touched = _remove(db, draft, cmd, names)
    elif cmd.kind == "instead":
        touched = _instead(draft, cmd, names)
    elif cmd.kind == "swap":
        a, b = cmd.people
        fit = _pick(draft, cmd, lambda t, p: _where(p, t, a) and _where(p, t, b))
        if not fit:
            raise CommandError(f"{names[a]} и {names[b]} не стоят вместе ни в одной росписи"
                               + (f" с {cmd.time}:00." if cmd.time is not None else " этого дня."))
        for t, p in fit:
            la, lb = _where(p, t, a), _where(p, t, b)
            _set(p, t, a, None if lb == NO_POSITION else lb)
            _set(p, t, b, None if la == NO_POSITION else la)
        touched = [t for t, _ in fit]
    elif cmd.kind == "put":
        wid = cmd.people[0]
        fit = _pick(draft, cmd, lambda t, p: _where(p, t, wid) is not None and _has_label(p.slots[t], cmd.label))
        if not fit:
            raise CommandError(f"{names[wid]} не стоит ни в одной росписи с позицией «{cmd.label}». "
                               f"Если он(а) вышел(а) сверх расписания — «добавь {names[wid].split()[0]} с 12 "
                               f"на {cmd.label}» (час — свой).")
        if len(fit) > 1:
            raise CommandError("В какой росписи? Допишите час: " + ", ".join(f"«… с {t}»" for t, _ in fit) + ".")
        t, p = fit[0]
        label = _label_in(p, t, cmd.label)
        if label != cmd.label and set(label.split("/")) != set(cmd.label.split("/")):
            note = f"(позиция «{cmd.label}» в схеме на {p.slots[t].size} с {t}:00 — это «{label}»)"
        mine = _where(p, t, wid)
        holder = p.result.assign[t].get(label)
        _set(p, t, wid, label)
        if holder is not None and holder != wid:
            _set(p, t, holder, None if mine == NO_POSITION else mine)
        touched = [t]
    elif cmd.kind == "empty":
        fit = _pick(draft, cmd, lambda t, p: _has_label(p.slots[t], cmd.label))
        if not fit:
            raise CommandError(f"Позиции «{cmd.label}» нет ни в одной росписи этого дня.")
        if len(fit) > 1:
            raise CommandError("В какой росписи? Допишите час: " + ", ".join(f"«… с {t}»" for t, _ in fit) + ".")
        t, p = fit[0]
        label = _label_in(p, t, cmd.label)
        holder = p.result.assign[t].get(label)
        if holder is None:
            raise CommandError(f"Позиция «{label}» с {t}:00 и так пустая.")
        _set(p, t, holder, None)
        touched = [t]
    else:
        raise CommandError("Не понял команду.\n" + EXAMPLES)

    service.sync_same_day(db, draft)  # правка утра может совпасть с вечером того же человека
    for part in draft.parts:
        if any(t in part.slots for t in touched):
            part.result.moves = solver.compute_moves(part.result.assign, part.slots)
    if cmd.kind == "resize":
        return touched, ([new_slot] if new_slot else []) + report
    lines = [x for x in (new_slot, note) if x]
    for t, p in _slots(draft):
        if t not in touched:
            continue
        changed = []
        for w in sorted({w for (tt, w) in before if tt == t} | set(p.result.assign[t].values()),
                        key=lambda w: names.get(w, "")):
            old, new = before.get((t, w)), _where(p, t, w)
            if (t, w) not in before and new is not None:
                changed.append(f"  {names[w]}: добавлен(а) → {new}")
            elif new is None and old is not None:
                changed.append(f"  {names[w]}: убран(а) из росписи (был(а): {old})")
            elif old != new:
                changed.append(f"  {names[w]}: {old or NO_POSITION} → {new or NO_POSITION}")
        empty = [l for l in (pos.label for pos in p.slots[t].positions) if l not in p.result.assign[t]]
        was = sizes_before.get(t)
        resized = f" — теперь по схеме на {p.slots[t].size} (была на {was})" if was and was != p.slots[t].size else ""
        lines.append(f"Роспись с {t}:00 до {p.until(t)}:00{resized}:")
        lines += changed or ["  без изменений"]
        if empty:
            lines.append(f"  пустая позиция: {', '.join(empty)} — впишите вручную")
    return touched, lines


def describe(cmd, names):
    """Как бот понял команду — одной строкой."""
    when = f" с {cmd.time}:00" if cmd.time is not None else ""
    if cmd.kind == "swap":
        return f"поменять {names[cmd.people[0]]} и {names[cmd.people[1]]}" + (when or " во всех росписях дня")
    if cmd.kind == "put":
        return f"{names[cmd.people[0]]} на позицию {cmd.label}{when}"
    if cmd.kind == "empty":
        return f"позиция {cmd.label} пустая{when}"
    if cmd.kind == "add":
        return f"добавить {names[cmd.people[0]]}{when}" + (f" на позицию {cmd.label}" if cmd.label else "")
    if cmd.kind == "remove":
        return f"убрать {names[cmd.people[0]]}" + (when or " на весь день")
    if cmd.kind == "instead":
        return f"{names[cmd.people[0]]} вместо {names[cmd.people[1]]}" + (when or " во всех росписях дня")
    extra = f", без {', '.join(names[w] for w in cmd.exclude)}" if cmd.exclude else ""
    return f"роспись{when} — на {cmd.size} человек{extra}"
