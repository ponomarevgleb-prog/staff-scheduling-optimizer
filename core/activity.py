"""Отчёт владельцу о работе бота за период: росписи по дням, замены, действия менеджеров."""
from collections import Counter, defaultdict
from datetime import date, datetime, timedelta

from . import service

# как называть действия в отчёте
ACTIONS = {
    "draft": "составил роспись",
    "again": "попросил другой вариант",
    "swap": "поменял местами",
    "cancel": "отменил черновик",
    "approve": "утвердил роспись",
    "absent": "замена «не вышел»",
    "absent_cancel": "отменил замену",
    "off": "отметил «не выходит» (/нет)",
    "upload_schedule": "загрузил расписание (Excel)",
    "upload_rotation": "загрузил очередность (Excel)",
    "export": "выгрузил очередность",
    "stats": "выгрузил статистику",
    "google": "обновил из Google вручную",
    "plan": "составил черновик расписания на неделю",
    "archive": "смотрел архив",
    "who": "смотрел «кто работает»",
    "positions": "смотрел «позиции официанта»",
    "command": "изменил роспись командой",
    "command_fail": "команда текстом не сработала",
    "web_login": "вошёл на сайт росписи",
    "late": "отметил опоздание / уход раньше",
    "note": "написал заметку к росписи",
    "denied": "ПОПЫТКА ВХОДА БЕЗ ДОСТУПА",
    "auto_plan": "бот сам составил черновик расписания",
    "auto_plan_error": "бот НЕ смог составить черновик расписания",
    "roster_changed": "расписание изменилось после утверждения росписи — бот предупредил",
    "sync_error": "ошибка обновления из Google",
    "error": "ошибка в боте",
    "remind": "бот напомнил о неутверждённой росписи",
    "new_waiter": "в расписании новое имя",
    "new_waiter_ok": "подтвердил нового официанта",
    "merge_waiter": "объединил опечатку в имени с официантом",
}
# в списке по менеджеру — только то, что важно; просмотры — одной строкой счётчиком
QUIET = {"archive", "who", "positions"}


def build_report(db, since: datetime, until: datetime):
    """-> текст отчёта (может быть длинным — бот режет на части)."""
    events = db.events_between(since, until)
    lines = [
        f"📋 Отчёт по боту росписи: {since:%d.%m %H:%M} — {until:%d.%m %H:%M}",
        "",
    ]

    # 1) росписи по дням периода
    lines.append("🗓 Росписи по дням:")
    first, last = since.date(), min(until.date(), date.today())
    approvals = defaultdict(list)  # день -> [(время, кто)]
    for e in events:
        if e["action"] == "approve" and e["day"]:
            approvals[e["day"]].append((e["ts"][11:16], e["ts"][8:10] + "." + e["ts"][5:7], e["user_name"]))
    schedule_days = set(db.schedule_days())
    d = first
    while d <= last:
        if d in schedule_days:
            info = db.archive_info(d)
            if info:
                at, by = info
                extra = ""
                times = approvals.get(d.isoformat(), [])
                if len(times) > 1:
                    extra = f" (утверждали {len(times)} раза)"
                lines.append(f"  ✅ {service.fmt_day(d)} — утвердил(а) {by or '?'} {at[8:10]}.{at[5:7]} в {at[11:16]}{extra}")
            else:
                lines.append(f"  ❌ {service.fmt_day(d)} — роспись НЕ утверждена (кнопку «Утвердить» не нажали)")
        d += timedelta(days=1)
    # заранее утверждённые будущие дни
    ahead = sorted({e["day"] for e in events if e["action"] == "approve" and e["day"] and e["day"] > last.isoformat()})
    if ahead:
        lines.append("  Заранее утверждены: " + ", ".join(service.fmt_day(date.fromisoformat(x)) for x in ahead))

    # 2) замены
    swaps = [e for e in events if e["action"] in ("absent", "off", "swap")]
    lines += ["", "🔁 Замены и перестановки:"]
    if swaps:
        for e in swaps:
            day = service.fmt_day(date.fromisoformat(e["day"])) if e["day"] else ""
            lines.append(f"  • {e['ts'][8:10]}.{e['ts'][5:7]} {e['ts'][11:16]} {e['user_name']}: "
                         f"{ACTIONS[e['action']]} — {day} {e['details']}".rstrip())
    else:
        lines.append("  не было")

    # 3) по менеджерам
    lines += ["", "👤 Кто что делал:"]
    by_user = defaultdict(list)
    for e in events:
        if e["user_id"] is not None and e["action"] not in ("denied",):
            by_user[(e["user_id"], e["user_name"])].append(e)
    if not by_user:
        lines.append("  никто ничего не делал")
    for (uid, uname), evs in sorted(by_user.items(), key=lambda kv: -len(kv[1])):
        cnt = Counter(e["action"] for e in evs)
        summary = ", ".join(f"{ACTIONS.get(a, a)} — {n}" for a, n in cnt.most_common() if a not in QUIET)
        quiet = ", ".join(f"{ACTIONS.get(a, a)} — {n}" for a, n in cnt.items() if a in QUIET)
        lines.append(f"  {uname or uid}: {summary or 'только просмотры'}" + (f" (+ {quiet})" if quiet else ""))

    # 4) тревожное
    alarms = [e for e in events if e["action"] in ("denied", "sync_error", "error")]
    if alarms:
        lines += ["", "⚠️ Обратить внимание:"]
        for e in alarms[-15:]:
            who = f"ID {e['user_id']} ({e['user_name']})" if e["user_id"] else "бот"
            lines.append(f"  • {e['ts'][8:10]}.{e['ts'][5:7]} {e['ts'][11:16]} {who}: {ACTIONS.get(e['action'], e['action'])}"
                         + (f" — {e['details'][:150]}" if e["details"] else ""))
    auto = [e for e in events if e["action"] == "auto_plan"]
    for e in auto:
        lines += ["", f"📅 {ACTIONS['auto_plan']}: {e['details']}"]
    return "\n".join(lines)


def split_message(text, limit=3900):
    """Telegram ограничивает длину сообщения — режем по строкам."""
    parts, cur = [], ""
    for line in text.split("\n"):
        if len(cur) + len(line) + 1 > limit:
            parts.append(cur)
            cur = ""
        cur += line + "\n"
    if cur.strip():
        parts.append(cur)
    return parts
