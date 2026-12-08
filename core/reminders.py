"""Напоминания менеджерам зала о неутверждённой росписи.

  22:00 — роспись на завтра не утверждена → тому, кто её составлял, но не утвердил;
          иначе — менеджеру зала, который сегодня работает до закрытия (до 24:00);
          никого до 24 — тому, кто сегодня уходит позже всех.
  07:00 — роспись на сегодня так и не утверждена → менеджеру зала, который сегодня выходит
          с утра (с 8:00 или раньше); нет такого — тому, кто выходит раньше всех.
Пишем только менеджерам из MANAGERS_TG («Имя=ID,…»). Управляющему и менеджерам стойки — никогда:
их просто нет в этом списке. Никого не нашли — владельцу.
"""
from datetime import date

CLOSE = 24 * 60
MORNING_START = 8 * 60


def parse_tg_map(text):
    """«Ирина=1 000 001, Павел=1000004» -> {«ирина»: 1000001, …}."""
    out = {}
    for part in (text or "").split(","):
        if "=" not in part:
            continue
        name, uid = part.split("=", 1)
        digits = "".join(ch for ch in uid if ch.isdigit())
        if name.strip() and digits:
            out[name.strip().lower()] = int(digits)
    return out


def is_approved(db, day: date):
    return db.con.execute("SELECT 1 FROM archive WHERE day=?", (day.isoformat(),)).fetchone() is not None


def last_drafter(db, day: date):
    """Кто последним составлял роспись на этот день (id в Telegram) или None."""
    row = db.con.execute(
        "SELECT user_id FROM events WHERE day=? AND action IN ('draft', 'again') AND user_id IS NOT NULL "
        "ORDER BY id DESC LIMIT 1",
        (day.isoformat(),),
    ).fetchone()
    return row["user_id"] if row else None


def _on_shift(db, day, tg):
    """[(row, tg_id)] — менеджеры зала из списка, которые работают в этот день."""
    return [(r, tg[r["name"].lower()]) for r in db.staff_on("managers", day) if r["name"].lower() in tg]


def evening_recipients(db, today: date, tg):
    """-> ([tg_id], почему) — кому в 22:00 напомнить про роспись на завтра."""
    drafter = last_drafter(db, date.fromordinal(today.toordinal() + 1))
    if drafter in tg.values():
        return [drafter], "составлял(а) роспись, но не утвердил(а)"
    staff = _on_shift(db, today, tg)
    closing = [uid for r, uid in staff if r["end"] >= CLOSE]
    if closing:
        return closing, "сегодня работает до закрытия"
    if staff:
        latest = max(r["end"] for r, _ in staff)
        return [uid for r, uid in staff if r["end"] == latest], "сегодня уходит позже всех"
    return [], "менеджеров зала сегодня в расписании нет"


def morning_recipients(db, today: date, tg):
    """-> ([tg_id], почему) — кому в 7:00 напомнить про роспись на сегодня."""
    staff = _on_shift(db, today, tg)
    early = [uid for r, uid in staff if r["start"] <= MORNING_START]
    if early:
        return early, "сегодня выходит с утра"
    if staff:
        first = min(r["start"] for r, _ in staff)
        return [uid for r, uid in staff if r["start"] == first], "сегодня выходит раньше всех"
    return [], "менеджеров зала сегодня в расписании нет"


def on_duty_recipients(db, now, tg):
    """-> ([tg_id], почему) — менеджеры зала, которые на смене прямо сейчас (иначе — кто сегодня работает)."""
    staff = _on_shift(db, now.date(), tg)
    minute = now.hour * 60 + now.minute
    here = [uid for r, uid in staff if r["start"] <= minute < r["end"]]
    if here:
        return here, "сейчас на смене"
    if staff:
        return [uid for _, uid in staff], "сегодня работает"
    return [], "менеджеров зала сегодня в расписании нет"


def names_of(ids, tg):
    back = {uid: name.capitalize() for name, uid in tg.items()}
    return ", ".join(back.get(uid, str(uid)) for uid in ids)
