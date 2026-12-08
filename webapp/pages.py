"""Разделы сайта, кроме «Смены»: неделя, макеты, официанты, очередность, справедливость, журнал, доступы, печать."""
import io
import json
import re
import shutil
import tempfile
from collections import Counter
from datetime import date, datetime, timedelta
from pathlib import Path

import openpyxl
from aiohttp import web
from openpyxl.drawing.image import Image as XLImage
from openpyxl.styles import Font
from PIL import Image

from core import activity, layouts, person_report, planner, render, service, solver

ROLES = {"owner": "владелец", "manager": "менеджер зала", "viewer": "только просмотр"}


# --- роли ----------------------------------------------------------------------------
def role_of(ctx, uid):
    if uid == ctx.owner_id:
        return "owner"
    if uid == -1:  # общий «Рабочий компьютер»
        return "manager"
    return ctx.db.web_role(uid) or "manager"


def need(ctx, user, *roles):
    if role_of(ctx, user.id) not in roles:
        raise web.HTTPForbidden(text=json.dumps({"error": "Недостаточно прав для этого действия"}),
                                content_type="application/json")


def _monday(value):
    d = date.fromisoformat(value) if value else date.today()
    return d - timedelta(days=d.weekday())


# --- неделя --------------------------------------------------------------------------
def week(ctx, monday):
    days = [monday + timedelta(days=i) for i in range(7)]
    shifts = {d: ctx.db.shifts_on(d) for d in days}
    people = {}
    for i, d in enumerate(days):
        for s in shifts[d]:
            row = people.setdefault(s["waiter_id"], {"name": s["name"], "cells": [""] * 7, "long": 0})
            if s["start"] is not None:
                row["cells"][i] = f"{s['start']}-{s['end']}"
                row["long"] += (s["end"] - s["start"]) >= 12
            else:
                row["cells"][i] = s["note"] or s["raw"] or "—"
    targets = planner.learn_targets(ctx.db, monday)
    coverage = []
    for t in planner.CHECKPOINTS:
        cells = []
        for i, d in enumerate(days):
            fact = sum(1 for s in shifts[d] if s["start"] is not None and s["start"] <= t < s["end"])
            norm = targets.get((i, t))
            cells.append({"fact": fact, "norm": norm, "short": norm is not None and fact < norm and bool(shifts[d])})
        coverage.append({"t": t, "cells": cells})
    plan = ctx.plans.get(monday)
    return {
        "monday": monday.isoformat(),
        "days": [service.fmt_day(d) for d in days],
        "dates": [d.isoformat() for d in days],
        "has": any(shifts.values()),
        "people": sorted(people.values(), key=lambda r: r["name"]),
        "coverage": coverage,
        "plan": plan,
        "can_plan": ctx.make_plan is not None,
        "work_link": ctx.work_link,
    }


# --- официант ------------------------------------------------------------------------
def waiter_card(ctx, wid, days=30, today=None):
    db = ctx.db
    today = today or date.today()
    first = today - timedelta(days=days)
    name = db.waiter_names().get(wid)
    if not name:
        raise ValueError("Нет такого официанта")
    rows = db.con.execute(
        "SELECT day, kind, label, covers, source FROM assignments WHERE waiter_id=? AND day BETWEEN ? AND ? ORDER BY day",
        (wid, first.isoformat(), today.isoformat())).fetchall()
    cells = service.day_cells(db, [dict(r, waiter_id=wid) for r in rows], first, today)
    chains = service.archive_chains(db, first, today)
    by_day = {}
    for r in rows:
        by_day.setdefault(date.fromisoformat(r["day"]), []).append(r)
    per_pos, last_on, hot, repeats, moves, cal = Counter(), {}, 0, 0, 0, {}
    for d in sorted(by_day):
        entries = by_day[d]
        history = db.history(wid, d, solver.BLOCK)
        seen, rep = [], False
        for e in sorted(entries, key=lambda e: e["kind"] != "morning"):
            cov = {int(x) for x in re.findall(r"\d+", e["covers"])}
            if not cov or (e["kind"] == "evening" and e["source"] == "import"):
                continue
            for n in cov:
                per_pos[n] += 1
                last_on[n] = d
            hot += bool(cov & set(solver.HOT))
            ago = solver.shifts_ago([c for _, c in history], cov)
            if any(solver.conflicts(h, cov) for h in seen) or (ago is not None and ago < solver.BLOCK):
                rep = True
            seen.append(cov)
        repeats += rep
        m = person_report.full_moves(chains.get((wid, d), {}))
        moves += m
        short, long_ = cells.get((wid, d), ("", None))
        cal[d.isoformat()] = {"short": short or service.legacy_short({e["kind"]: e["label"] for e in entries}),
                              "long": long_ or "", "repeat": rep, "move": m > 0}
    top = layouts.max_position()
    since = {n: (today - last_on[n]).days if n in last_on else None for n in range(1, top + 1)}
    longest = max((n for n in since if n <= 12), key=lambda n: (since[n] is None, since[n] or 0))
    return {
        "wid": wid, "name": name, "first": first.isoformat(), "last": today.isoformat(),
        "shifts": len(by_day), "repeats": repeats, "moves": moves, "hot": hot,
        "positions": [{"n": n, "count": per_pos.get(n, 0), "since": since[n]} for n in range(1, 13)],
        "longest": {"n": longest, "since": since[longest]},
        "calendar": cal,
        "lateness": [{"day": r["day"], "kind": r["kind"], "at": r["at"]} for r in db.lateness_of(wid, first, today)],
    }


# --- очередность ---------------------------------------------------------------------
def rotation(ctx, first, last):
    rows = ctx.db.con.execute(
        "SELECT a.day, a.waiter_id, a.kind, a.label, a.source, w.name FROM assignments a JOIN waiters w ON w.id=a.waiter_id "
        "WHERE a.day BETWEEN ? AND ? ORDER BY w.key", (first.isoformat(), last.isoformat())).fetchall()
    cells = service.day_cells(ctx.db, [dict(r) for r in rows], first, last)
    names, manual = {}, set()
    for r in rows:
        names[r["waiter_id"]] = r["name"]
        if r["source"] not in ("bot",):
            manual.add((r["waiter_id"], r["day"]))
    dates = [first + timedelta(days=i) for i in range((last - first).days + 1)]
    approved = {d.isoformat() for d in ctx.db.archive_days(400) if first <= d <= last}
    out = []
    for wid, name in sorted(names.items(), key=lambda kv: kv[1]):
        out.append({"wid": wid, "name": name, "cells": [
            {"short": cells.get((wid, d), ("", None))[0], "long": cells.get((wid, d), ("", None))[1] or "",
             "src": "manual" if (wid, d.isoformat()) in manual and d.isoformat() not in approved else ""}
            for d in dates]})
    return {"dates": [d.isoformat() for d in dates], "labels": [f"{d:%d.%m}" for d in dates],
            "weekdays": [service.WEEKDAYS[d.weekday()] for d in dates], "rows": out,
            "approved": sorted(approved)}


# --- справедливость ------------------------------------------------------------------
def fairness(ctx, days=14, today=None):
    today = today or date.today()
    first = today - timedelta(days=days)
    rows = ctx.db.con.execute(
        "SELECT a.waiter_id, a.day, a.covers, a.kind, a.source, w.name FROM assignments a JOIN waiters w ON w.id=a.waiter_id "
        "WHERE a.day BETWEEN ? AND ?", (first.isoformat(), today.isoformat())).fetchall()
    stat = {}
    for r in rows:
        if r["kind"] == "evening" and r["source"] == "import":
            continue
        cov = set(json.loads(r["covers"]))
        s = stat.setdefault(r["waiter_id"], {"name": r["name"], "days": set(), "hot": 0})
        s["days"].add(r["day"])
        s["hot"] += bool(cov & set(solver.HOT))
    people = [{"wid": w, "name": s["name"], "shifts": len(s["days"]), "hot": s["hot"]} for w, s in stat.items()]
    for p in people:
        p["share"] = round(p["hot"] / p["shifts"], 2) if p["shifts"] else 0
    avg = sum(p["share"] for p in people) / len(people) if people else 0
    for p in people:
        p["level"] = "high" if p["share"] > avg * 1.5 and p["hot"] >= 3 else "low" if p["share"] < avg * 0.5 and p["shifts"] >= 4 else ""
    return {"days": days, "hot": list(solver.HOT), "avg": round(avg, 2),
            "people": sorted(people, key=lambda p: (-p["share"], p["name"])), "rule_on": False}


# --- журнал --------------------------------------------------------------------------
def journal(ctx, before_id=None, group=None):
    groups = {
        "rospis": ["approve", "command", "swap", "absent", "absent_cancel", "off", "draft", "again", "rollback", "cancel"],
        "fail": ["command_fail", "error", "sync_error", "denied", "auto_plan_error"],
        "site": ["web_login", "layouts", "role"],
    }
    rows = ctx.db.events_page(100, before_id, groups.get(group))
    labels = dict(activity.ACTIONS, rollback="вернул прежнюю версию росписи", layouts="изменил макеты схем",
                  role="поменял доступ на сайте")
    return {"events": [{"id": r["id"], "ts": r["ts"], "who": r["user_name"] or "бот", "action": r["action"],
                        "label": labels.get(r["action"], r["action"]), "day": r["day"], "details": r["details"]}
                       for r in rows]}


def versions(ctx, day):
    info = ctx.db.archive_info(day)
    return {"day": day.isoformat(), "title": service.fmt_day(day),
            "current": {"approved_at": info[0], "approved_by": info[1]} if info else None,
            "versions": [dict(r) for r in ctx.db.archive_versions(day)]}


def rollback(ctx, user, version_id):
    got = ctx.db.archive_version(version_id)
    if not got:
        raise ValueError("Такой версии нет")
    day, data = got
    draft = service.draft_from_dict(data)
    service.approve(ctx.db, draft, approved_by=f"{user.full_name} (возврат версии)")
    ctx.log(user, "rollback", day, f"сайт: версия №{version_id}")
    ctx.on_approved()
    return day


# --- доступы -------------------------------------------------------------------------
def access(ctx):
    names = ctx.db.last_web_names()
    inv = ctx.db.invite_info()
    tg = {uid: n.capitalize() for n, uid in ctx.managers_tg.items()}
    people = []
    for uid in ctx.allowed_list:
        people.append({"id": uid, "name": names.get(uid) or tg.get(uid) or f"ID {uid}",
                       "role": role_of(ctx, uid), "reminders": uid in tg, "owner": uid == ctx.owner_id,
                       "reports": uid == ctx.owner_id, "site": uid in names,
                       "invite": inv[uid][8:10] + "." + inv[uid][5:7] if uid in inv else ""})
    links = ctx.db.permalinks()
    base = getattr(ctx, "base_url", "").rstrip("/")
    perma = {"shared": f"{base}/i/{links[-1]}" if -1 in links else "",
             "admin": f"{base}/i/{links[ctx.owner_id]}" if ctx.owner_id in links else ""}
    return {"people": people, "roles": ROLES, "perma": perma}


# --- макеты --------------------------------------------------------------------------
def layouts_state():
    out = []
    for size, lay in sorted(layouts.load("morning").items()):
        with Image.open(lay.image) as im:
            w, h = im.size
        out.append({"size": size, "image": f"/layouts/{lay.image.name}", "w": w, "h": h,
                    "positions": [{"label": p.label, "covers": list(p.covers), "x": p.xy[0] / w, "y": p.xy[1] / h}
                                  for p in lay.positions]})
    return {"layouts": out, "custom": custom_sizes()}


def check_layout(size, positions):
    """-> (ошибки, предупреждения)."""
    errors, warns = [], []
    labels = [p["label"] for p in positions]
    if len(positions) != size:
        errors.append(f"Зон {len(positions)}, а схема на {size} человек — должно совпадать.")
    if len(set(labels)) != len(labels):
        errors.append("Есть одинаковые подписи зон.")
    covered = Counter(n for p in positions for n in p["covers"])
    for p in positions:
        if not p["covers"]:
            errors.append(f"У зоны «{p['label']}» не указаны номера позиций.")
        if any(not 1 <= n <= 13 for n in p["covers"]):
            errors.append(f"У зоны «{p['label']}» номер вне 1–13.")
    missing = [n for n in range(1, 13) if n not in covered]
    if missing:
        warns.append("Не покрыты номера: " + ", ".join(map(str, missing)) + " — в очередность они не попадут.")
    double = sorted(n for n, c in covered.items() if c > 1)
    if double:
        warns.append("Номер в двух зонах: " + ", ".join(map(str, double)) + " (так бывает: «5» в «3/5» и «6/5»).")
    return errors, warns


def save_layout(size, positions, from_size=None):
    """Схема с сайта -> data/layouts_custom.json (поверх Excel; прежний файл — в data/layouts_backup).
    Картинка — та же или от схемы from_size (новая схема, например на 13)."""
    current = layouts.load("morning")
    src = current.get(from_size or size)
    if src is None:
        raise ValueError(f"Схемы на {from_size or size} нет")
    with Image.open(src.image) as im:
        w, h = im.size
    path = layouts.DATA / layouts.CUSTOM
    raw = json.loads(path.read_text("utf-8")) if path.exists() else {}
    if path.exists():
        backup = layouts.DATA / "layouts_backup"
        backup.mkdir(exist_ok=True)
        shutil.copy2(path, backup / f"custom_{datetime.now():%Y%m%d_%H%M%S}.json")
    raw.setdefault("morning", {})[str(size)] = {"image": src.image.name, "positions": {
        p["label"]: {"covers": sorted(int(n) for n in p["covers"]), "xy": [round(p["x"] * w), round(p["y"] * h)]}
        for p in positions}}
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(raw, ensure_ascii=False, indent=1), "utf-8")
    tmp.replace(path)


def reset_layout(size):
    """Убрать правку с сайта — снова схема из Excel."""
    path = layouts.DATA / layouts.CUSTOM
    if not path.exists():
        return
    raw = json.loads(path.read_text("utf-8"))
    raw.get("morning", {}).pop(str(size), None)
    path.write_text(json.dumps(raw, ensure_ascii=False, indent=1), "utf-8")


def custom_sizes():
    path = layouts.DATA / layouts.CUSTOM
    return sorted(int(k) for k in json.loads(path.read_text("utf-8")).get("morning", {})) if path.exists() else []


def parse_positions(data):
    out = []
    for p in data:
        label = str(p.get("label", "")).strip()
        covers = [int(n) for n in re.findall(r"\d+", str(p.get("covers", label)))] if not isinstance(p.get("covers"), list) \
            else [int(n) for n in p["covers"]]
        x, y = float(p["x"]), float(p["y"])
        if not label or len(label) > 12 or not (0 <= x <= 1 and 0 <= y <= 1):
            raise ValueError(f"Неверная зона «{label}»")
        out.append({"label": label, "covers": covers, "x": x, "y": y})
    return out


def layout_png(size):
    lay = layouts.load("morning")[size]
    return render.render(lay, {}, f"Схема на {size} человек", {}, (), ())


def layouts_pdf():
    pages = []
    for size in sorted(layouts.load("morning")):
        im = Image.open(io.BytesIO(layout_png(size))).convert("RGB")
        page = Image.new("RGB", (3508, 2480), "white")  # A4 альбомный, 300 dpi
        im.thumbnail((3308, 2280))
        page.paste(im, ((3508 - im.width) // 2, (2480 - im.height) // 2))
        pages.append(page)
    buf = io.BytesIO()
    pages[0].save(buf, "PDF", save_all=True, append_images=pages[1:], resolution=300)
    return buf.getvalue()


def layouts_xlsx():
    wb = openpyxl.Workbook()
    ws = wb.active
    ws.title = "ШАБЛОНЫ"
    row = 1
    with tempfile.TemporaryDirectory() as tmp:
        for size in sorted(layouts.load("morning")):
            ws.cell(row, 1, f"{size} официантов").font = Font(size=20, bold=True)
            png = Path(tmp) / f"{size}.png"
            png.write_bytes(layout_png(size))
            img = XLImage(str(png))
            scale = 1100 / img.width
            img.width, img.height = int(img.width * scale), int(img.height * scale)
            ws.add_image(img, f"A{row + 1}")
            row += int(img.height / 20) + 4
        lay_rows = [["Схема", "Зона", "Номера позиций"]]
        for size, lay in sorted(layouts.load("morning").items()):
            for p in lay.positions:
                lay_rows.append([size, p.label, "/".join(map(str, p.covers))])
        z = wb.create_sheet("Зоны")
        for r in lay_rows:
            z.append(r)
        buf = io.BytesIO()
        wb.save(buf)
    return buf.getvalue()


def day_pdf(ctx, draft):
    pages = []
    for _, png in service.draft_images(ctx.db, draft):
        im = Image.open(io.BytesIO(png)).convert("RGB")
        page = Image.new("RGB", (3508, 2480), "white")
        im.thumbnail((3308, 2280))
        page.paste(im, ((3508 - im.width) // 2, 100))
        pages.append(page)
    buf = io.BytesIO()
    pages[0].save(buf, "PDF", save_all=True, append_images=pages[1:], resolution=300)
    return buf.getvalue()
