"""Сайт росписи: работает внутри бота (тот же процесс, та же база, та же логика росписи).

Вход — одноразовая ссылка из бота (/sait), дальше cookie на 30 дней. Пускаем только ALLOWED_IDS.
Правки дня (перетаскивание, команды) живут в памяти у каждого менеджера, пока он не нажмёт «Утвердить» —
тогда роспись записывается в архив и очередность так же, как из бота.
"""
import copy
import io
import urllib.parse
import json
import secrets
import time
import zipfile
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta
from pathlib import Path
from types import SimpleNamespace

from aiohttp import web
from PIL import Image

from core import commands, layouts, person_report, service, solver

from . import pages

STATIC = Path(__file__).parent / "static"
COOKIE = "rospis"
SHARED_ID = -1                  # общий вход «Рабочий компьютер» (ссылка для компьютера в ресторане)
SHARED_NAME = "Рабочий компьютер"
FOREVER = "2099-12-31 23:59:59"  # постоянные ссылки — до отмены владельцем
PERMANENT_SESSION_DAYS = 365
WORK_TTL = 12 * 3600            # черновики сайта без правок дольше 12 ч — выбросить из памяти (сервер маленький)
SESSION_DAYS = 30
LOGIN_TTL = 600  # одноразовая ссылка из бота живёт 10 минут
HEADER = "X-Rospis"  # все изменения — только запросом со страницы (защита от чужих сайтов)

_logins = {}  # одноразовый ключ -> (user_id, имя, до какого времени)


def login_link(base_url, user_id, name):
    """Ссылка для входа на сайт (бот присылает её менеджеру)."""
    now = time.time()
    for k in [k for k, v in _logins.items() if v[2] < now]:
        _logins.pop(k, None)
    token = secrets.token_urlsafe(24)
    _logins[token] = (user_id, name, now + LOGIN_TTL)
    return f"{base_url.rstrip('/')}/login?t={token}"


@dataclass
class Ctx:
    db: object
    allowed: set
    log: object                  # log(user, action, day=None, details="")
    on_approved: object          # после утверждения: записать в Google и т.п.
    secure: bool = True          # cookie только по https
    owner_id: int = None
    allowed_list: list = field(default_factory=list)
    managers_tg: dict = field(default_factory=dict)   # {имя: telegram id} — кому бот шлёт напоминания
    make_plan: object = None     # async (понедельник) -> planner.Plan  (черновик расписания, пишет в Google)
    send_images: object = None   # async (user_id, [(время, png)], подпись) — прислать картинки в Telegram
    work_link: str = ""
    base_url: str = ""           # адрес сайта снаружи — для личных ссылок
    shared_names: list = field(default_factory=list)  # кто может работать с общего компьютера (менеджеры зала)
    plans: dict = field(default_factory=dict)  # понедельник -> таблица черновика (planner.plan_table)
    work: dict = field(default_factory=dict)  # (user_id, день) -> Work


@dataclass
class Work:
    draft: object
    approved: bool
    info: str
    base: dict                   # {время: {позиция: wid}} — как было при открытии (для «что изменено»)
    seed: int = 0
    history: list = field(default_factory=list)
    stamp: str = ""              # версия архива при открытии — заметить, что кто-то утвердил раньше
    alts: dict = field(default_factory=dict)  # seed -> вариант бота для сравнения
    used: float = field(default_factory=time.time)


# --- работа с днём -------------------------------------------------------------------
def _snapshot(draft):
    return {t: dict(p.result.assign[t]) for p in draft.parts for t in p.slots}


def _stamp(db, day):
    saved = db.load_archive(day)
    return saved[1] if saved else ""


def _open(ctx, day, seed=0):
    saved = service.archived_draft(ctx.db, day)
    if saved and seed == 0:
        draft, info = saved
        return Work(draft, True, info, _snapshot(draft), 0, [], _stamp(ctx.db, day))
    draft = _bot_draft(ctx, day, seed)
    return Work(draft, False, "черновик бота", _snapshot(draft), seed, [], _stamp(ctx.db, day))


_drafts_cache = {}  # (день, seed, отпечаток расписания дня) -> черновик бота (общий для всех менеджеров)


def _bot_draft(ctx, day, seed):
    """Черновик бота считается 1,5–2 с: один раз на день и расписание, всем — копия."""
    shifts = tuple((s["waiter_id"], s["start"], s["end"]) for s in ctx.db.shifts_on(day))
    # очередность до этого дня тоже влияет на черновик: утвердили другой день — считать заново
    hist = tuple(ctx.db.con.execute(
        "SELECT (SELECT count(*) FROM assignments WHERE day < ?), (SELECT max(approved_at) FROM archive)",
        (day.isoformat(),)).fetchone())
    key = (day, seed, hash((shifts, hist)))
    if key not in _drafts_cache:
        if len(_drafts_cache) > 40:
            _drafts_cache.clear()
        _drafts_cache[key] = service.make_auto_draft(ctx.db, day, seed=seed)
    return copy.deepcopy(_drafts_cache[key])


def _prune(ctx):
    """Память сервера мала: старые черновики сайта — выбросить."""
    now = time.time()
    for key, w in list(ctx.work.items()):
        if now - w.used > (WORK_TTL * 2 if w.history else WORK_TTL):
            del ctx.work[key]


def _work(ctx, uid, day):
    _prune(ctx)
    w = ctx.work.get((uid, day))
    if w is None or (not w.history and w.stamp != _stamp(ctx.db, day)):
        w = ctx.work[(uid, day)] = _open(ctx, day)  # нет правок — всегда свежая версия
    w.used = time.time()
    return w


def _remember(w):
    w.history.append(copy.deepcopy(w.draft))
    del w.history[:-15]


def _after_edit(ctx, draft):
    service.sync_same_day(ctx.db, draft)
    for part in draft.parts:
        part.result.moves = solver.compute_moves(part.result.assign, part.slots)


_sizes = {}


def _image_size(path):
    if path not in _sizes:
        with Image.open(path) as im:
            _sizes[path] = im.size
    return _sizes[path]


def _hours(ctx, day):
    return {s["waiter_id"]: f"{s['start']}-{s['end']}" for s in ctx.db.shifts_on(day) if s["start"] is not None}


def state(ctx, w):
    draft = w.draft
    names = service._names(ctx.db, draft)
    hours = _hours(ctx, draft.day)
    if draft.shifts:  # утверждённая: часы, по которым составляли
        hours.update({wid: f"{a}-{b}" for wid, (a, b) in draft.shifts.items() if wid not in hours})
    slots, people, checks, changes = [], {}, [], []
    for part in draft.parts:
        r = part.result
        for t in sorted(part.slots):
            lay = part.slots[t]
            iw, ih = _image_size(lay.image)
            assign = r.assign[t]
            # новая роспись (команда начала её с этого часа) — сравниваем с той, что действовала в этот час
            earlier = [bt for bt in w.base if bt <= t and part.period.times[0] <= bt < part.period.end]
            old = w.base.get(t) or (w.base[max(earlier)] if earlier else {})
            repeats = {(wid, label) for wid, label, _, _ in part.repeat_info} if t == r.main_time else set()
            for wid in [*assign.values(), *r.left_out.get(t, [])]:
                people[wid] = {"name": names.get(wid, "?"), "hours": hours.get(wid, "")}
            slots.append({
                "t": t, "until": part.until(t), "size": lay.size, "kind": part.period.title,
                "main": t == r.main_time, "image": f"/layouts/{lay.image.name}", "w": iw, "h": ih,
                "positions": [{"label": p.label, "x": p.xy[0] / iw, "y": p.xy[1] / ih, "wid": assign.get(p.label),
                               "changed": assign.get(p.label) is not None and old.get(p.label) != assign.get(p.label),
                               "repeat": (assign.get(p.label), p.label) in repeats}
                              for p in lay.positions],
                "left_out": list(r.left_out.get(t, [])),
            })
            empty = [p.label for p in lay.positions if p.label not in assign]
            if empty:
                checks.append({"level": "err", "title": f"С {t}:00 пустые позиции: {', '.join(empty)}",
                               "text": "Перетащите сюда человека из «Без позиции» или впишите вручную."})
            for label, wid in assign.items():
                if old.get(label) != wid:
                    was = f" (было: {names.get(old[label], '?')})" if old.get(label) else ""
                    changes.append(f"с {t}:00 — {names.get(wid, '?')} → {label}{was}")
            for wid in r.left_out.get(t, []):
                if wid in old.values():
                    changes.append(f"с {t}:00 — {names.get(wid, '?')} → без позиции")
        for wid, label, when, ago in part.repeat_info:
            checks.append({"level": "warn", "title": f"Повтор: {names.get(wid, '?')} на {label}",
                           "text": service.repeat_phrase(label, when, ago) + ". Видно только здесь — на печать не идёт."})
        if r.moves:
            checks.append({"level": "info", "title": f"{part.period.title}: переходов за смену — {len(r.moves)}",
                           "text": ", ".join(f"{names.get(wid, '?')} (с {t}:00)" for wid, t in r.moves)})
    hints = {}
    service.sync_same_day(ctx.db, draft)  # история и «утро ≠ вечер» для подсказок
    for part in draft.parts:
        t = part.result.main_time
        people_ = getattr(part, "people", None) or {}
        days_ = getattr(part, "history_days", {})
        per = {}
        for wid, person in people_.items():
            bad = {}
            for pos in part.slots[t].positions:
                k = solver.repeat_level(person, pos.covers)
                if k is not None and k < solver.BLOCK:
                    if k < 0:
                        bad[pos.label] = "та же зона была утром"
                    else:
                        when = days_.get(wid, [])[k] if k < len(days_.get(wid, [])) else None
                        bad[pos.label] = f"повтор: был(а) {when:%d.%m}" if when else "повтор"
            per[str(wid)] = bad
        hints[str(t)] = per
    late = [{"id": r["id"], "wid": r["waiter_id"], "name": names.get(r["waiter_id"], "?"), "kind": r["kind"], "at": r["at"]}
            for r in ctx.db.lateness_on(draft.day)]
    if not any(c["level"] in ("err", "warn") for c in checks):
        checks.insert(0, {"level": "ok", "title": "Повторов и пустых позиций нет", "text": "Можно утверждать."})
    return {
        "day": draft.day.isoformat(), "title": service.fmt_day(draft.day),
        "approved": w.approved and not w.history, "info": w.info, "dirty": bool(w.history),
        "slots": slots, "people": {str(k): v for k, v in people.items()},
        "checks": checks, "changes": changes, "notes": list(draft.notes),
        "hints": hints, "note": ctx.db.day_note(draft.day), "lateness": late,
        "sizes": sorted(layouts.load("morning")),
        "waiters": [{"wid": r["id"], "name": r["name"]} for r in person_report.recent_waiters(ctx.db, draft.day, 60)],
    }


def move(draft, t, wid, label):
    """Перетащили wid на label (None — «без позиции»): кто там стоял — на место wid."""
    part = next((p for p in draft.parts if t in p.slots), None)
    if part is None:
        raise ValueError(f"Росписи с {t}:00 нет")
    if label is not None and label not in part.slots[t].by_label():
        raise ValueError(f"В схеме нет позиции «{label}»")
    mine = commands._where(part, t, wid)
    if mine is None:
        raise ValueError("Этого человека нет в этой росписи — добавьте командой «добавь … с …»")
    if mine == label or (label is None and mine == commands.NO_POSITION):
        return False
    holder = part.result.assign[t].get(label) if label else None
    commands._set(part, t, wid, label)
    if holder is not None and holder != wid:
        commands._set(part, t, holder, None if mine == commands.NO_POSITION else mine)
    return True


def resize(ctx, draft, t, size):
    """Роспись с t — по схеме на size. Людей больше — лишние «без позиции» (кого — решает бот);
    меньше — остальные позиции остаются пустыми (менеджер добавит человека или перетащит). -> строки."""
    all_layouts = layouts.load("morning")
    if size not in all_layouts:
        raise ValueError(f"Схемы на {size} нет (есть на {min(all_layouts)}–{max(all_layouts)})")
    part = next((p for p in draft.parts if t in p.slots), None)
    if part is None:
        raise ValueError(f"Росписи с {t}:00 нет")
    r = part.result
    present = [*r.assign[t].values(), *r.left_out.get(t, [])]
    if size <= len(present):
        _, lines = commands.apply(ctx.db, draft, commands.Command("resize", time=t, size=size))
    else:
        old_cov = {p.label: p.covers for p in part.slots[t].positions}
        anchors = {w: [(old_cov[l], service.W_KEEP)] for l, w in r.assign[t].items()}
        people = [solver.Person(w, "", {t}, []) for w in present]
        people += [solver.Person(-1 - i, "", {t}, []) for i in range(size - len(present))]  # «пустые места»
        assign, _ = solver.resolve_slot(people, all_layouts[size], anchors)
        r.assign[t] = {label: w for label, w in assign.items() if w > 0}
        r.left_out.pop(t, None)
        part.slots[t] = all_layouts[size]
        empty = [p.label for p in all_layouts[size].positions if p.label not in r.assign[t]]
        lines = [f"С {t}:00 — схема на {size}, на месте {len(present)}: пустые позиции {', '.join(empty)}. "
                 "Добавьте человека или перетащите."]
    commands._fix_main(part)
    _after_edit(ctx, draft)
    return lines


def lateness(ctx, draft, wid, kind, at):
    """Опоздал (late) до at или ушёл раньше (early) в at — «12:20». Роспись переделывается по часам:
    опоздал до 12:20 — без него росписи до 13:00 (с 13:00 он на своём месте); ушёл в 21:10 — без него с 21:00.
    -> строки «что изменилось»."""
    hh, mm = (int(x) for x in at.split(":"))
    if not (0 <= hh <= 24 and 0 <= mm < 60):
        raise ValueError("Время — как 12:20")
    lines = []
    if kind == "early":
        _, lines = commands.apply(ctx.db, draft, commands.Command("remove", people=[wid], time=hh))
        return lines
    back = hh + (1 if mm else 0)
    have = service.slots_with(draft, wid)
    if not have:
        raise ValueError("Этого человека нет в росписи дня")
    if back > min(have) and back < max(p.period.end for p in draft.parts):
        try:
            new = commands._ensure_slot(draft, back)
        except commands.CommandError:
            new = None
        if new:
            lines.append(new)
    times = [t for t in service.slots_with(draft, wid) if t < back]
    if times:
        lines += service.rebuild_without(ctx.db, draft, wid, times, note=False)
    for part in draft.parts:
        commands._fix_main(part)
    _after_edit(ctx, draft)
    return lines or ["В росписи ничего не поменялось: в эти часы его и так нет."]


def metrics(ctx, draft):
    return {"repeats": sum(len(p.repeat_info) for p in draft.parts),
            "moves": sum(len(p.result.moves) for p in draft.parts),
            "left_out": sum(len(v) for p in draft.parts for v in p.result.left_out.values())}


def compare(ctx, w, seed):
    alt = w.alts.get(seed)
    if alt is None:
        alt = w.alts[seed] = _bot_draft(ctx, w.draft.day, seed)
    service.sync_same_day(ctx.db, w.draft)
    names = service._names(ctx.db, w.draft)
    a, b = service.day_chains(w.draft), service.day_chains(alt)
    rows = []
    for wid in sorted(set(a) | set(b), key=lambda x: names.get(x, "")):
        ca, cb = service.chain_short(a.get(wid, {})), service.chain_short(b.get(wid, {}))
        rows.append({"name": names.get(wid, "?"), "cur": ca or "—", "alt": cb or "—", "diff": ca != cb})
    return {"seed": seed, "current": metrics(ctx, w.draft), "alt": metrics(ctx, alt), "rows": rows,
            "alt_slots": [f"{t}:00 на {p.slots[t].size}" for p in alt.parts for t in sorted(p.slots)],
            "cur_slots": [f"{t}:00 на {p.slots[t].size}" for p in w.draft.parts for t in sorted(p.slots)]}


# --- HTTP ----------------------------------------------------------------------------
def _user(request):
    ctx = request.app["ctx"]
    token = request.cookies.get(COOKIE)
    got = ctx.db.web_session(token) if token else None
    if not got or not _known(ctx, got[0]):
        raise web.HTTPUnauthorized(text=json.dumps({"error": "Войдите через бота: команда /sait"}),
                                   content_type="application/json")
    if got[0] == SHARED_ID:  # общий компьютер: кто сейчас за ним (выбор в меню) — для журнала
        who = urllib.parse.unquote(request.headers.get("X-Rospis-Who", ""))
        name = f"{SHARED_NAME} · {who}" if who in ctx.shared_names else SHARED_NAME
        return SimpleNamespace(id=SHARED_ID, full_name=name)
    return SimpleNamespace(id=got[0], full_name=got[1])


def _known(ctx, uid):
    return uid in ctx.allowed or uid == SHARED_ID


def _day(value):
    try:
        return date.fromisoformat(value) if value else date.today()
    except ValueError:
        raise web.HTTPBadRequest(text="Неверная дата")


def _err(msg, status=400):
    return web.json_response({"error": str(msg)}, status=status)


def _page(name):
    async def handler(request):
        return web.FileResponse(STATIC / f"{name}.html", headers={"Cache-Control": "no-cache"})
    return handler


async def page(request):
    return web.FileResponse(STATIC / "index.html", headers={"Cache-Control": "no-cache"})


async def login(request):
    ctx = request.app["ctx"]
    got = _logins.pop(request.query.get("t", ""), None)
    if not got or got[2] < time.time() or got[0] not in ctx.allowed:
        return web.Response(text="Ссылка устарела или уже использована. Напишите боту /sait — он пришлёт новую.",
                            content_type="text/plain", charset="utf-8", status=403)
    token = secrets.token_urlsafe(32)
    expires = datetime.now() + timedelta(days=SESSION_DAYS)
    ctx.db.web_session_add(token, got[0], got[1], expires.strftime("%Y-%m-%d %H:%M:%S"))
    ctx.log(SimpleNamespace(id=got[0], full_name=got[1]), "web_login")
    resp = web.HTTPFound("/")
    resp.set_cookie(COOKIE, token, max_age=SESSION_DAYS * 86400, httponly=True, secure=ctx.secure, samesite="Lax")
    raise resp


INVITE_DAYS = 30


def make_invite(ctx, user_id, name):
    """Личная ссылка на сайт для одного человека (новая отменяет прежнюю). -> (ссылка, до какого числа)."""
    token = secrets.token_urlsafe(24)
    expires = datetime.now() + timedelta(days=INVITE_DAYS)
    ctx.db.invite_create(token, user_id, name, expires.strftime("%Y-%m-%d %H:%M:%S"))
    return f"{ctx.base_url.rstrip('/')}/i/{token}", expires


async def invite_login(request):
    """Вход по личной ссылке: можно с разных устройств, пока ссылка действует и человек в списке бота."""
    ctx = request.app["ctx"]
    got = ctx.db.invite(request.match_info["token"])
    if not got or not _known(ctx, got[0]):
        return web.Response(text="Ссылка недействительна (устарела или заменена новой). Попросите новую у администратора "
                                 "или напишите боту /sait.", content_type="text/plain", charset="utf-8", status=403)
    days = PERMANENT_SESSION_DAYS if got[2] else SESSION_DAYS
    current = ctx.db.web_session(request.cookies.get(COOKIE, "")) if request.cookies.get(COOKIE) else None
    resp = web.HTTPFound("/")
    if current and current[0] == got[0]:
        raise resp  # уже вошёл с этого браузера — просто открыть сайт (ссылку можно держать в закладках)
    token = secrets.token_urlsafe(32)
    expires = datetime.now() + timedelta(days=days)
    ctx.db.web_session_add(token, got[0], got[1], expires.strftime("%Y-%m-%d %H:%M:%S"))
    ctx.log(SimpleNamespace(id=got[0], full_name=got[1]), "web_login",
            details="постоянная ссылка" if got[2] else "личная ссылка")
    resp.set_cookie(COOKIE, token, max_age=days * 86400, httponly=True, secure=ctx.secure, samesite="Lax")
    raise resp


def make_permalink(ctx, kind):
    """Постоянная ссылка: shared — общий «Рабочий компьютер» (менеджер зала), admin — владелец. Новая отменяет прежнюю."""
    uid, name = (SHARED_ID, SHARED_NAME) if kind == "shared" else (ctx.owner_id, "Администратор")
    token = secrets.token_urlsafe(24)
    ctx.db.invite_create(token, uid, name, FOREVER)
    return f"{ctx.base_url.rstrip('/')}/i/{token}"


async def api_permalink(request):
    u = _user(request)
    ctx = request.app["ctx"]
    pages.need(ctx, u, "owner")
    data = await _body(request)
    kind = data.get("kind")
    if kind not in ("shared", "admin"):
        return _err("Какая ссылка?")
    url = make_permalink(ctx, kind)
    ctx.log(u, "role", None, ("общая ссылка «Рабочий компьютер»" if kind == "shared" else "ссылка администратора")
            + " выпущена заново — прежняя больше не работает")
    return web.json_response({**pages.access(ctx), "message": "Новая ссылка готова. Прежняя больше не работает."})


async def logout(request):
    token = request.cookies.get(COOKIE)
    if token:
        request.app["ctx"].db.web_session_drop(token)
    resp = web.HTTPFound("/")
    resp.del_cookie(COOKIE)
    raise resp


async def layout_image(request):
    name = request.match_info["name"]
    path = layouts.DATA / "layouts" / name
    if "/" in name or "\\" in name or not name.endswith(".png") or not path.is_file():
        raise web.HTTPNotFound()
    return web.FileResponse(path, headers={"Cache-Control": "max-age=31536000, immutable"})


async def api_me(request):
    u = _user(request)
    ctx = request.app["ctx"]
    role = pages.role_of(ctx, u.id)
    return web.json_response({"name": u.full_name, "today": date.today().isoformat(), "role": role,
                              "shared": u.id == SHARED_ID, "shared_names": ctx.shared_names if u.id == SHARED_ID else [],
                              "role_title": pages.ROLES[role]})


async def api_day(request):
    u = _user(request)
    ctx = request.app["ctx"]
    day = _day(request.query.get("d"))
    try:
        w = _work(ctx, u.id, day)
    except ValueError as e:  # «не из чего составить роспись»
        return _err(e, 404)
    return web.json_response(state(ctx, w))


async def _body(request):
    if request.headers.get(HEADER) != "1":
        raise web.HTTPForbidden(text="Нет заголовка страницы")
    try:
        return await request.json()
    except ValueError:
        raise web.HTTPBadRequest(text="Ожидался JSON")


async def api_action(request):
    u = _user(request)
    ctx = request.app["ctx"]
    data = await _body(request)
    day = _day(data.get("d"))
    action = request.match_info["action"]
    pages.need(ctx, u, "owner", "manager")
    try:
        w = _work(ctx, u.id, day)
    except ValueError as e:
        return _err(e, 404)
    message = None
    try:
        if action == "move":
            label = data.get("label")
            before = copy.deepcopy(w.draft)
            if move(w.draft, int(data["t"]), int(data["wid"]), label if label else None):
                w.history.append(before)
                _after_edit(ctx, w.draft)
        elif action == "command":
            draft = copy.deepcopy(w.draft)
            names = service._names(ctx.db, draft)
            present = {x for p in draft.parts for t in p.slots
                       for x in [*p.result.assign[t].values(), *p.result.left_out.get(t, [])]}
            lines_all = []
            steps = [s.strip() for s in str(data.get("text", "")).replace(";", "\n").split("\n") if s.strip()]
            for line in steps:
                cmd = commands.parse(line, {x: names[x] for x in present}, everyone=names)
                if cmd is None:
                    raise commands.CommandError(f"Не понял «{line}».\n" + commands.EXAMPLES)
                _, lines = commands.apply(ctx.db, draft, cmd)
                lines_all += [commands.describe(cmd, service._names(ctx.db, draft)) + ":", *lines]
            if not steps:
                raise commands.CommandError(commands.EXAMPLES)
            _remember(w)
            w.draft = draft
            message = "\n".join(lines_all)
            ctx.log(u, "command", day, f"сайт: «{data.get('text')}»"[:500])
        elif action == "resize":
            draft = copy.deepcopy(w.draft)
            lines = resize(ctx, draft, int(data["t"]), int(data["size"]))
            _remember(w)
            w.draft = draft
            message = "\n".join(lines)
        elif action == "add":
            draft = copy.deepcopy(w.draft)
            cmd = commands.Command("add", people=[int(data["wid"])], time=int(data["t"]))
            _, lines = commands.apply(ctx.db, draft, cmd)
            _remember(w)
            w.draft = draft
            message = "\n".join(lines)
        elif action == "late":
            kind = data.get("kind")
            if kind not in ("late", "early"):
                raise ValueError("Опоздание или уход?")
            wid, at = int(data["wid"]), str(data.get("at", ""))
            draft = copy.deepcopy(w.draft)
            lines = lateness(ctx, draft, wid, kind, at)
            _remember(w)
            w.draft = draft
            ctx.db.add_lateness(day, wid, kind, at, by=u.full_name)
            who = service._names(ctx.db, draft).get(wid, "?")
            ctx.log(u, "late", day, f"{who}: {'опоздал(а) до' if kind == 'late' else 'ушёл(ла) в'} {at} (сайт)")
            message = "\n".join(lines)
        elif action == "late_drop":
            ctx.db.drop_lateness(int(data["id"]))
            message = "Отметка удалена (роспись не меняется — при необходимости «Отменить ход»)."
        elif action == "note":
            text = str(data.get("text", ""))[:600]
            ctx.db.set_day_note(day, text, u.full_name)
            ctx.log(u, "note", day, text[:200])
            message = "Заметка сохранена — она будет на листе для печати и в Telegram." if text.strip() else "Заметка удалена."
        elif action == "take_alt":
            alt = w.alts.get(int(data["seed"]))
            if alt is None:
                raise ValueError("Сначала откройте сравнение")
            _remember(w)
            w.draft = copy.deepcopy(alt)
            w.seed = int(data["seed"])
            message = "Взят вариант бота. Вернуть свой — «Отменить ход»."
        elif action == "undo":
            if w.history:
                w.draft = w.history.pop()
        elif action == "reset":
            ctx.work[(u.id, day)] = _open(ctx, day)
            w = ctx.work[(u.id, day)]
        elif action == "variant":
            nw = _open(ctx, day, seed=w.seed + 1)
            _remember(w)
            w.draft, w.seed = nw.draft, nw.seed
        elif action == "approve":
            changed = state(ctx, w)["changes"]
            service.approve(ctx.db, w.draft, approved_by=u.full_name)
            ctx.log(u, "approve", day, "сайт" + (": " + "; ".join(changed) if changed else ""))
            ctx.on_approved()
            ctx.work[(u.id, day)] = w = _open(ctx, day)
            message = "Утверждено: роспись записана в архив и очередность."
        else:
            raise web.HTTPNotFound()
    except (commands.CommandError, ValueError, KeyError, solver.NotEnoughPeople) as e:
        if action == "command":
            ctx.log(u, "command_fail", day, f"сайт: «{data.get('text')}» → {e}"[:500])
        return _err(e)
    out = state(ctx, w)
    out["message"] = message
    return web.json_response(out)


async def api_image(request):
    """PNG одной росписи или ZIP всех росписей дня — как в боте (номера на схеме, фамилии списком)."""
    u = _user(request)
    ctx = request.app["ctx"]
    day = _day(request.query.get("d"))
    w = _work(ctx, u.id, day)
    t = request.query.get("t")
    images = service.draft_images(ctx.db, w.draft, only={int(t)} if t and t != "all" else None)
    if not images:
        raise web.HTTPNotFound()
    if len(images) == 1:
        name = f"rospis_{day:%d%m}_{images[0][0]}.png"
        return web.Response(body=images[0][1], content_type="image/png",
                            headers={"Content-Disposition": f'attachment; filename="{name}"'})
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as z:
        for tt, png in images:
            z.writestr(f"rospis_{day:%d%m}_{tt:02d}.png", png)
    return web.Response(body=buf.getvalue(), content_type="application/zip",
                        headers={"Content-Disposition": f'attachment; filename="rospis_{day:%d%m}.zip"'})


@web.middleware
async def security_headers(request, handler):
    resp = await handler(request)
    resp.headers.setdefault("X-Frame-Options", "DENY")
    resp.headers.setdefault("X-Content-Type-Options", "nosniff")
    resp.headers.setdefault("Referrer-Policy", "same-origin")
    if request.path.startswith("/static/") and request.query_string:
        # файлы с версией (?v=…) не меняются — браузер берёт из своего кэша без запроса к серверу
        resp.headers["Cache-Control"] = "public, max-age=31536000, immutable"
    return resp


# --- остальные разделы ----------------------------------------------------------------
def _json(fn):
    """Обработчик GET: fn(request, ctx, user) -> dict; ValueError -> 400."""
    async def handler(request):
        u = _user(request)
        try:
            return web.json_response(fn(request, request.app["ctx"], u))
        except (ValueError, KeyError) as e:
            return _err(e)
    return handler


def _file(body, ctype, name):
    return web.Response(body=body, content_type=ctype, headers={"Content-Disposition": f'attachment; filename="{name}"'})


def planner_table(plan):
    from core import planner
    t = planner.plan_table(plan, datetime.now())
    return {"title": t["title"], "made": t["made"], "legend": t["legend"],
            "people": [{"name": n, "cells": c, "comment": cm, "marks": {str(k): v for k, v in mk.items()}}
                       for n, c, cm, mk in t["people"]],
            "coverage": [{"label": lb, "cells": c, "marks": {str(k): v for k, v in mk.items()}}
                         for lb, c, mk in t["coverage"]]}


async def api_week_plan(request):
    u = _user(request)
    ctx = request.app["ctx"]
    pages.need(ctx, u, "owner", "manager")
    data = await _body(request)
    monday = pages._monday(data.get("m"))
    if ctx.make_plan is None:
        return _err("Черновик расписания недоступен (нет Google Таблиц)")
    try:
        plan = await ctx.make_plan(monday)
    except Exception as e:  # Google, нет заявок и т. п. — показать менеджеру как есть
        return _err(f"Не получилось: {e}")
    ctx.plans[monday] = planner_table(plan)
    ctx.log(u, "plan", monday, "сайт")
    return web.json_response(pages.week(ctx, monday))


async def api_rollback(request):
    u = _user(request)
    ctx = request.app["ctx"]
    pages.need(ctx, u, "owner")
    data = await _body(request)
    try:
        day = pages.rollback(ctx, u, int(data["id"]))
    except (ValueError, KeyError) as e:
        return _err(e)
    return web.json_response(pages.versions(ctx, day))


async def api_invite(request):
    u = _user(request)
    ctx = request.app["ctx"]
    pages.need(ctx, u, "owner")
    data = await _body(request)
    uid = int(data["id"])
    if uid not in ctx.allowed:
        return _err("Этого человека нет в списке бота")
    if data.get("revoke"):
        ctx.db.invite_revoke(uid)
        ctx.log(u, "role", None, f"{uid}: личная ссылка отменена")
        return web.json_response({**pages.access(ctx), "message": "Ссылка отменена."})
    name = next((p["name"] for p in pages.access(ctx)["people"] if p["id"] == uid), str(uid))
    url, until = make_invite(ctx, uid, name)
    ctx.log(u, "role", None, f"{uid}: выдана личная ссылка до {until:%d.%m}")
    return web.json_response({**pages.access(ctx), "invite": {"id": uid, "url": url, "until": f"{until:%d.%m.%Y}"}})


async def api_role(request):
    u = _user(request)
    ctx = request.app["ctx"]
    pages.need(ctx, u, "owner")
    data = await _body(request)
    uid, role = int(data["id"]), data.get("role")
    if role not in pages.ROLES or role == "owner" or uid == ctx.owner_id or uid not in ctx.allowed:
        return _err("Так нельзя: владелец один, остальные — менеджер или только просмотр")
    ctx.db.set_web_role(uid, role)
    ctx.log(u, "role", None, f"{uid}: {pages.ROLES[role]}")
    return web.json_response(pages.access(ctx))


async def api_layout_save(request):
    u = _user(request)
    ctx = request.app["ctx"]
    pages.need(ctx, u, "owner")
    data = await _body(request)
    try:
        size = int(data["size"])
        if not 2 <= size <= 16:
            raise ValueError("Схема — от 2 до 16 человек")
        positions = pages.parse_positions(data.get("positions", []))
        errors, warns = pages.check_layout(size, positions)
        if data.get("check_only") or errors:
            return web.json_response({"errors": errors, "warns": warns, "saved": False})
        pages.save_layout(size, positions, data.get("from"))
    except (ValueError, KeyError, TypeError) as e:
        return _err(e)
    ctx.log(u, "layouts", None, f"схема на {size}: " + ", ".join(p["label"] for p in positions))
    out = pages.layouts_state()
    out.update(errors=[], warns=warns, saved=True)
    return web.json_response(out)


async def api_layout_reset(request):
    u = _user(request)
    ctx = request.app["ctx"]
    pages.need(ctx, u, "owner")
    data = await _body(request)
    pages.reset_layout(int(data["size"]))
    ctx.log(u, "layouts", None, f"схема на {data['size']}: вернул как в Excel")
    return web.json_response(pages.layouts_state())


async def api_layout_file(request):
    _user(request)
    kind = request.match_info["kind"]
    if kind == "png":
        size = int(request.query.get("size", 0))
        if size not in layouts.load("morning"):
            raise web.HTTPNotFound()
        return _file(pages.layout_png(size), "image/png", f"shema_{size}.png")
    if kind == "pdf":
        return _file(pages.layouts_pdf(), "application/pdf", "shemy_zala.pdf")
    if kind == "xlsx":
        return _file(pages.layouts_xlsx(), "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
                     "makety_rospisi.xlsx")
    raise web.HTTPNotFound()


async def api_rotation_xlsx(request):
    _user(request)
    import tempfile
    with tempfile.TemporaryDirectory() as tmp:
        path = Path(tmp) / "ochered.xlsx"
        service.export_rotation(request.app["ctx"].db, path)
        body = path.read_bytes()
    return _file(body, "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet", "ocherednost.xlsx")


async def api_day_pdf(request):
    u = _user(request)
    ctx = request.app["ctx"]
    day = _day(request.query.get("d"))
    w = _work(ctx, u.id, day)
    return _file(pages.day_pdf(ctx, w.draft), "application/pdf", f"rospis_{day:%d%m}.pdf")


async def api_send(request):
    u = _user(request)
    ctx = request.app["ctx"]
    data = await _body(request)
    day = _day(data.get("d"))
    if ctx.send_images is None:
        return _err("Отправка в Telegram недоступна")
    w = _work(ctx, u.id, day)
    images = service.draft_images(ctx.db, w.draft)
    status = "утверждена" if w.approved and not w.history else "ЧЕРНОВИК — ещё не утверждена"
    try:
        await ctx.send_images(u.id, images, f"Роспись на {service.fmt_day(day)} ({status}) — с сайта")
    except Exception as e:  # Telegram не принял — сказать как есть
        return _err(f"Telegram не принял картинки: {e}")
    return web.json_response({"message": "Отправлено вам в Telegram."})


def day_summary(ctx, uid, day, make=False):
    """Коротко о росписи дня для «Недели»: утверждена / черновик / нет расписания.
    make=True — составить черновик, если его ещё нет (один день за запрос: расчёт держит бота несколько секунд)."""
    out = {"day": day.isoformat(), "title": service.fmt_day(day)}
    if not any(s["start"] is not None for s in ctx.db.shifts_on(day)):
        return {**out, "status": "empty", "text": "нет расписания"}
    w = ctx.work.get((uid, day))
    info = ctx.db.archive_info(day)
    if w is None and not make:
        if info:
            return {**out, "status": "approved", "text": f"утверждена {info[0][8:10]}.{info[0][5:7]} {info[0][11:16]}, {info[1]}"}
        return {**out, "status": "none", "text": "роспись не составлена"}
    try:
        w = _work(ctx, uid, day)
    except ValueError as e:
        return {**out, "status": "empty", "text": str(e).split("\n")[0]}
    st = state(ctx, w)
    m = metrics(ctx, w.draft)
    empty = sum(1 for s in st["slots"] for p in s["positions"] if p["wid"] is None)
    return {**out, "status": "approved" if st["approved"] else "draft", "text": st["info"] if st["approved"] else
            ("есть неутверждённые правки" if st["dirty"] else "черновик бота"),
            "slots": [f"{s['t']}:00 · {s['size']}" for s in st["slots"]], "main": [s["t"] for s in st["slots"] if s["main"]],
            "repeats": m["repeats"], "moves": m["moves"], "left_out": m["left_out"], "empty": empty}


async def api_weekday(request):
    u = _user(request)
    ctx = request.app["ctx"]
    pages.need(ctx, u, "owner", "manager")
    data = await _body(request)
    return web.json_response(day_summary(ctx, u.id, _day(data.get("d")), make=True))


def _q_day(request, key, default):
    v = request.query.get(key)
    return date.fromisoformat(v) if v else default


def create_app(ctx):
    app = web.Application(middlewares=[security_headers], client_max_size=64 * 1024)
    app["ctx"] = ctx
    app.router.add_get("/", page)
    app.router.add_get("/login", login)
    app.router.add_get("/i/{token}", invite_login)
    app.router.add_get("/logout", logout)
    app.router.add_get("/layouts/{name}", layout_image)
    app.router.add_get("/api/me", api_me)
    app.router.add_get("/api/day", api_day)
    app.router.add_get("/api/image", api_image)
    for name in ("week", "layouts", "waiters", "rotation", "fairness", "journal", "access"):
        app.router.add_get(f"/{name}", _page(name))
    today = date.today
    app.router.add_get("/api/week", _json(lambda r, c, u: pages.week(c, pages._monday(r.query.get("m")))))
    app.router.add_get("/api/waiters", _json(lambda r, c, u: {"waiters": [
        {"wid": x["id"], "name": x["name"]} for x in person_report.recent_waiters(c.db, today(), 120)]}))
    app.router.add_get("/api/waiter", _json(lambda r, c, u: pages.waiter_card(
        c, int(r.query["wid"]), min(int(r.query.get("days", 30)), 180))))
    app.router.add_get("/api/rotation", _json(lambda r, c, u: pages.rotation(
        c, _q_day(r, "first", today() - timedelta(days=13)), _q_day(r, "last", today()))))
    app.router.add_get("/api/fairness", _json(lambda r, c, u: pages.fairness(c, min(int(r.query.get("days", 14)), 90))))
    app.router.add_get("/api/journal", _json(lambda r, c, u: pages.need(c, u, "owner") or pages.journal(
        c, int(r.query["before"]) if r.query.get("before") else None, r.query.get("group") or None)))
    app.router.add_get("/api/compare", _json(lambda r, c, u: compare(
        c, _work(c, u.id, _day(r.query.get("d"))), max(1, min(int(r.query.get("seed", 1)), 50)))))
    app.router.add_get("/api/versions", _json(lambda r, c, u: pages.need(c, u, "owner") or pages.versions(
        c, _day(r.query.get("d")))))
    app.router.add_get("/api/access", _json(lambda r, c, u: pages.need(c, u, "owner") or pages.access(c)))
    app.router.add_get("/api/layouts", _json(lambda r, c, u: pages.layouts_state()))
    app.router.add_get("/api/layouts/{kind}", api_layout_file)
    app.router.add_get("/api/rotation.xlsx", api_rotation_xlsx)
    app.router.add_get("/api/day.pdf", api_day_pdf)
    app.router.add_post("/api/week/plan", api_week_plan)
    app.router.add_post("/api/weekday", api_weekday)
    app.router.add_get("/api/weekdays", _json(lambda r, c, u: {"days": [
        day_summary(c, u.id, pages._monday(r.query.get("m")) + timedelta(days=i)) for i in range(7)]}))
    app.router.add_post("/api/rollback", api_rollback)
    app.router.add_post("/api/role", api_role)
    app.router.add_post("/api/invite", api_invite)
    app.router.add_post("/api/permalink", api_permalink)
    app.router.add_post("/api/layouts/save", api_layout_save)
    app.router.add_post("/api/layouts/reset", api_layout_reset)
    app.router.add_post("/api/send", api_send)
    app.router.add_post("/api/{action}", api_action)
    app.router.add_static("/static/", STATIC)
    return app


async def start(ctx, host, port):
    runner = web.AppRunner(create_app(ctx), access_log=None)
    await runner.setup()
    await web.TCPSite(runner, host, port).start()
    return runner
