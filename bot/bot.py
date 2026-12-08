"""Telegram-бот росписи официантов.

Запуск: python bot/bot.py (настройки — в .env, образец — .env.example).
"""
import asyncio
import copy
import logging
import os
import re
import sys
import tempfile
from datetime import date, datetime, timedelta
from pathlib import Path

from aiogram import Bot, Dispatcher, F, Router
from aiogram.client.session.aiohttp import AiohttpSession
from aiogram.exceptions import TelegramNetworkError
from aiogram.filters import Command, CommandObject, CommandStart
from aiogram.fsm.context import FSMContext
from aiogram.fsm.state import State, StatesGroup
from aiogram.types import (
    BufferedInputFile,
    CallbackQuery,
    ErrorEvent,
    FSInputFile,
    InlineKeyboardButton,
    InlineKeyboardMarkup,
    InputMediaPhoto,
    KeyboardButton,
    Message,
    ReplyKeyboardMarkup,
)

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from core import activity, commands, gsheets, gsync, names, person_report, planner, reminders, service, solver, stats
from core.db import DB
import webapp

SETTINGS_FILES = (ROOT / ".env",)


def load_env():
    for path in SETTINGS_FILES:
        if path.exists():
            for line in path.read_text("utf-8-sig").splitlines():
                if "=" in line and not line.strip().startswith("#"):
                    k, v = line.split("=", 1)
                    os.environ.setdefault(k.strip(), v.strip())


def parse_ids(text):
    """«1 000 004, 1000002» -> [1000004, 1000002]: пробелы внутри номера допустимы."""
    return [int(re.sub(r"\D", "", part)) for part in re.split(r"[,;]", text) if re.search(r"\d", part)]


def find_proxy():
    """Прокси для Telegram: PROXY из настроек, переменные окружения или прокси Windows (VPN)."""
    for name in ("PROXY", "HTTPS_PROXY", "https_proxy", "ALL_PROXY", "HTTP_PROXY", "http_proxy"):
        if os.environ.get(name):
            return os.environ[name]
    if os.name == "nt":
        try:
            import winreg

            with winreg.OpenKey(
                winreg.HKEY_CURRENT_USER, r"Software\Microsoft\Windows\CurrentVersion\Internet Settings"
            ) as k:
                if winreg.QueryValueEx(k, "ProxyEnable")[0]:
                    server = winreg.QueryValueEx(k, "ProxyServer")[0]
                    # формат бывает «host:port» или «http=host:port;https=host:port»
                    parts = dict(p.split("=", 1) for p in server.split(";") if "=" in p)
                    server = parts.get("https") or parts.get("http") or server
                    return server if "://" in server else f"http://{server}"
        except OSError:
            pass
    return None


load_env()
TOKEN = os.environ.get("BOT_TOKEN", "")
ALLOWED_LIST = parse_ids(os.environ.get("ALLOWED_IDS", ""))
ALLOWED = set(ALLOWED_LIST)
# кому по воскресеньям слать резервную копию базы: BACKUP_TO или первый из ALLOWED_IDS
BACKUP_TO = (parse_ids(os.environ.get("BACKUP_TO", "")) or ALLOWED_LIST or [None])[0]
# владелец: ему — черновик расписания по средам и отчёты о работе бота (OWNER_ID или первый из ALLOWED_IDS)
OWNER_ID = (parse_ids(os.environ.get("OWNER_ID", "")) or ALLOWED_LIST or [None])[0]
REPORT_DAYS = (2, 6)   # среда и воскресенье
REPORT_HOUR = 21
# менеджеры зала, которым можно писать напоминания: «Имя как в таблице менеджеров=ID,…»
MANAGERS_TG = reminders.parse_tg_map(os.environ.get("MANAGERS_TG", ""))
REMIND_EVENING_HOUR = 22  # роспись на завтра не утверждена
REMIND_MORNING_HOUR = 7   # роспись на сегодня так и не утверждена
db = DB(os.environ.get("DB_PATH", ROOT / "data" / "rospis.db"))
drafts = {}  # chat_id -> service.Draft
BOT = None   # для сообщений из фоновых задач (задаётся в main)


def log(user, action, day=None, details=""):
    """Записать действие в журнал (для отчёта владельцу). Ошибка записи не мешает работе."""
    try:
        name = (user.full_name if user else "") or ""
        db.add_event(action, user.id if user else None, name, day, details)
    except Exception:
        logging.exception("Не записал событие в журнал")

router = Router()

BTN_ROSPIS = "🗓 Роспись"
BTN_EXPORT = "📤 Очередность"
BTN_WHO = "👥 Кто работает"
BTN_HELP = "❓ Помощь"
BTN_ARCHIVE = "📚 Архив"
BTN_STATS = "📊 Статистика"
BTN_GOOGLE = "🔄 Обновить из Google"
BTN_PLAN = "📅 Расписание на неделю"
BTN_TABLE = "📗 Таблица «Роспись-бот»"
BTN_POSITIONS = "🧾 Позиции официанта"
BTN_SITE = "🌐 Сайт росписи"
# сайт росписи (webapp): работает внутри бота; WEB_URL — адрес снаружи, WEB_PORT — порт на 127.0.0.1
WEB_URL = os.environ.get("WEB_URL", "").strip()
WEB_PORT = int(os.environ.get("WEB_PORT", "0") or 0)
MENU = ReplyKeyboardMarkup(
    keyboard=[
        [KeyboardButton(text=BTN_ROSPIS), KeyboardButton(text=BTN_ARCHIVE)],
        [KeyboardButton(text=BTN_PLAN), KeyboardButton(text=BTN_WHO)],
        [KeyboardButton(text=BTN_STATS), KeyboardButton(text=BTN_EXPORT)],
        [KeyboardButton(text=BTN_GOOGLE), KeyboardButton(text=BTN_HELP)],
        [KeyboardButton(text=BTN_POSITIONS), KeyboardButton(text=BTN_TABLE)],
        *([[KeyboardButton(text=BTN_SITE)]] if WEB_URL and WEB_PORT else []),
    ],
    resize_keyboard=True,
)
HELP = (
    "Как пользоваться:\n"
    "• Расписание и очередность бот сам берёт из Google Таблиц — перед каждой росписью и раз в час "
    f"(или сразу по кнопке «{BTN_GOOGLE}»). Очередность бота — в рабочей таблице «Роспись-бот».\n"
    "• Можно по-старому прислать файл xlsx с расписанием или очередностью.\n"
    f"• {BTN_ROSPIS} или просто дата сообщением («30.09», «завтра») — бот сам посчитает "
    "по расписанию, сколько людей к 8, 10, 12, 16, 20 и 22 (и к нестандартным часам прихода/ухода), "
    "подберёт схемы и пришлёт все макеты дня. "
    "В очередность пишется позиция с 12:00 и с 16:00 («4 | 9» у 12-часовых смен) — "
    "только после «✅ Утвердить». Если без повтора позиции не получилось — "
    "бот напишет в тексте под картинками, у кого и когда он уже был на этой позиции.\n"
    f"• {BTN_ARCHIVE} или прошедшая дата сообщением («28.09») — утверждённая роспись за тот день.\n"
    f"• {BTN_WHO} — кто по расписанию выходит в выбранный день: официанты или менеджеры зала.\n"
    f"• {BTN_EXPORT} — очередность файлом Excel.\n"
    f"• {BTN_STATS} — подробный отчёт за месяц: кто сколько раз на какой позиции, повторы, переходы.\n"
    f"• {BTN_PLAN} — черновик расписания на следующую неделю по заявкам (вкладка «Черновик расписания» "
    "в таблице «Роспись-бот»). В среду после 16:00 бот составляет и присылает его сам.\n"
    f"• {BTN_TABLE} — ссылка на рабочую таблицу бота (очередность, черновик расписания, копии).\n"
    f"• {BTN_POSITIONS} — выбрать официанта: где он стоял каждый день за месяц, повторы, переходы, "
    "сколько раз на каждой позиции.\n"
    "• 🤒 Кто-то не вышел — кнопка под росписью: бот переделает только нужные росписи "
    "(например, с 10 до 12), остальные официанты по возможности остаются на своих местах.\n"
    "• /нет Фамилия 30.09 — человек в этот день не выходит (до составления росписи).\n"
    "• Команды текстом для открытой росписи (черновика или утверждённой): «поменяй Киселева и Рябинину с 10», "
    "«Киселев на 5 с 12», «позиция 7 пустая с 16», «переделай с 10 на 10 человек», «добавь Лесникова с 12 на 3/4», «убери Иванова с 20», «Лесников вместо Дарунова с 12» (если росписи с этого часа нет — бот её начнёт). Бот покажет, что изменится, "
    "и спросит «Применить?».\n"
    "• Если роспись на завтра не утверждена к 22:00, бот напомнит менеджеру зала (тому, кто её составлял, "
    "или тому, кто работает до закрытия); если и к 7:00 не утверждена — тому, кто выходит с утра."
)
OWNER_HELP = (
    "\n\n👑 Вы — владелец и администратор бота. Только вам:\n"
    "• отчёт о работе бота: сам в среду и воскресенье в 21:00, или /otchet в любой момент;\n"
    "• черновик расписания в среду после 16:00 и резервная копия базы по воскресеньям;\n"
    "• /napomnit — кому бот напишет, если роспись на завтра не утвердят (сам ничего не отправляет)."
)


class Flow(StatesGroup):
    swap = State()
    absent = State()   # ждём фамилию того, кто не вышел


# --- доступ ---------------------------------------------------------------
@router.message.outer_middleware()
@router.callback_query.outer_middleware()
async def only_allowed(handler, event, data):
    user = event.from_user
    if user and user.id in ALLOWED:
        return await handler(event, data)
    log(user, "denied", details=f"@{user.username}" if user and user.username else "")
    text = f"Нет доступа. Ваш Telegram ID: {user.id if user else '?'} — передайте его администратору бота."
    if isinstance(event, Message):
        await event.answer(text)
    else:
        await event.answer(text, show_alert=True)


# --- вспомогательное ------------------------------------------------------
def parse_day(text):
    """«30.09» / «30.09.2026» / «завтра» -> date (ближайшая такая дата)."""
    low = (text or "").lower()
    for word, shift in (("послезавтра", 2), ("завтра", 1), ("сегодня", 0)):
        if word in low:
            return date.today() + timedelta(days=shift)
    m = re.search(r"(\d{1,2})[./](\d{1,2})(?:[./](\d{2,4}))?", low)
    if not m:
        return None
    d, mth = int(m.group(1)), int(m.group(2))
    today = date.today()
    year = int(m.group(3)) if m.group(3) else today.year
    if year < 100:
        year += 2000
    try:
        result = date(year, mth, d)
    except ValueError:
        return None
    if not m.group(3) and result < today - timedelta(days=180):
        result = result.replace(year=year + 1)
    return result


def days_keyboard(prefix, known=None):
    today = date.today()
    known = set(db.schedule_days()) if known is None else known
    buttons = []
    for i in range(0, 4):
        d = today + timedelta(days=i)
        if d in known:
            label = {0: "Сегодня", 1: "Завтра"}.get(i, service.fmt_day(d))
            buttons.append(InlineKeyboardButton(text=f"{label} {d:%d.%m}", callback_data=f"{prefix}:{d.isoformat()}"))
    if not buttons:
        return None
    return InlineKeyboardMarkup(inline_keyboard=[buttons[:2], buttons[2:]] if len(buttons) > 2 else [buttons])


DRAFT_KB = InlineKeyboardMarkup(
    inline_keyboard=[
        [
            InlineKeyboardButton(text="✅ Утвердить", callback_data="d:ok"),
            InlineKeyboardButton(text="🔄 Другой вариант", callback_data="d:again"),
        ],
        [
            InlineKeyboardButton(text="🔁 Поменять двоих", callback_data="d:swap"),
            InlineKeyboardButton(text="🤒 Кто-то не вышел", callback_data="abs:draft"),
        ],
        [InlineKeyboardButton(text="❌ Отмена", callback_data="d:cancel")],
    ]
)
FIX_KB = InlineKeyboardMarkup(
    inline_keyboard=[[
        InlineKeyboardButton(text="✅ Сохранить", callback_data="fix:ok"),
        InlineKeyboardButton(text="❌ Отмена", callback_data="fix:cancel"),
    ]]
)
fixes = {}  # chat_id -> незавершённая замена: {draft, wid, src, times}
open_roster = {}  # chat_id -> "draft" (черновик в drafts) | date (утверждённая роспись) — к чему относятся команды
pending_cmd = {}  # chat_id -> {draft, src, desc, text} — команда ждёт «Применить»
CMD_KB = InlineKeyboardMarkup(
    inline_keyboard=[[
        InlineKeyboardButton(text="✅ Применить", callback_data="cmd:ok"),
        InlineKeyboardButton(text="❌ Отмена", callback_data="cmd:no"),
    ]]
)


def remake_kb(day):
    """Под утверждённой росписью."""
    return InlineKeyboardMarkup(inline_keyboard=[[
        InlineKeyboardButton(text="🤒 Кто-то не вышел", callback_data=f"abs:{day.isoformat()}"),
        InlineKeyboardButton(text="🔄 Составить заново", callback_data=f"new:{day.isoformat()}"),
    ]])


IMAGE_TIMEOUT = 120  # секунд на загрузку картинок (обычно меньше секунды)


async def send_images(message: Message, images, prefix):
    """Картинки росписей одним альбомом. Telegram иногда не принимает загрузку:
    одна повторная попытка, потом — честное сообщение, а роспись текстом с кнопками всё равно уйдёт."""
    for attempt in (1, 2):
        media = [InputMediaPhoto(media=BufferedInputFile(png, f"{prefix}_{t}.png")) for t, png in images]
        try:
            if len(media) == 1:
                await message.answer_photo(media[0].media, request_timeout=IMAGE_TIMEOUT)
            elif media:
                await message.answer_media_group(media, request_timeout=IMAGE_TIMEOUT)
            return True
        except TelegramNetworkError:
            logging.exception("Картинки не загрузились (попытка %s)", attempt)
    await message.answer("⚠️ Картинки не отправились — Telegram сейчас не принимает файлы. Роспись составлена: "
                         "список ниже, кнопки работают. Картинки можно получить позже — откройте этот день ещё раз.")
    return False


async def send_draft(message: Message, draft, header=None, reply_markup=DRAFT_KB):
    await send_images(message, service.draft_images(db, draft), f"rospis_{draft.day:%d%m}")
    await message.answer(service.draft_text(db, draft, header)[:4000], reply_markup=reply_markup)


async def show_day(message: Message, day, user=None):
    """Дата от менеджера: есть утверждённая — показать её; прошлое без архива — что есть;
    иначе — составить новую роспись. user — кто спросил (для журнала)."""
    saved = service.archived_draft(db, day)
    if saved:
        log(user, "archive", day)
        draft, info = saved
        open_roster[message.chat.id] = day
        await send_draft(
            message, draft, header=f"📚 Роспись за {service.fmt_day(day)} ({info})", reply_markup=remake_kb(day)
        )
        return
    if day < date.today():
        rows = db.day_assignments(day)
        kb = remake_kb(day) if day in set(db.schedule_days()) else None
        if not rows:
            await message.answer(f"За {service.fmt_day(day)} сохранённой росписи нет.", reply_markup=kb)
            return
        rec = {}
        for r in rows:
            rec.setdefault(r["name"], {})[r["kind"]] = r["label"]
        lines = [
            f"За {service.fmt_day(day)} картинок нет — роспись делалась до бота.",
            "По очередности в тот день:",
            *(f"  {name} — {service.legacy_short(labels)}" for name, labels in rec.items()),
        ]
        await message.answer("\n".join(lines)[:4000], reply_markup=kb)
        return
    await make_and_send(message, day, seed=0, user=user)


# --- команды ---------------------------------------------------------------
@router.message(CommandStart())
@router.message(F.text == BTN_HELP)
async def start(message: Message, state: FSMContext):
    await state.clear()
    text = HELP
    if message.from_user.id == OWNER_ID:
        text += OWNER_HELP
    await message.answer(text, reply_markup=MENU)


@router.message(F.document)
async def on_file(message: Message, state: FSMContext):
    await state.clear()
    doc = message.document
    if not (doc.file_name or "").lower().endswith((".xlsx", ".xlsm")):
        await message.answer("Нужен файл Excel (.xlsx).")
        return
    with tempfile.TemporaryDirectory() as tmp:
        path = Path(tmp) / "file.xlsx"
        await message.bot.download(doc, destination=path)
        before = max_waiter_id()
        try:
            report = service.load_schedule(db, path)
        except Exception:
            report = None
        if max_waiter_id() > before:
            asyncio.create_task(ask_about_new_waiters(before))
        if report and report.weeks:
            log(message.from_user, "upload_schedule", details=doc.file_name or "")
            lines = ["📥 Расписание загружено:"]
            for monday, people, n in report.weeks:
                lines.append(f"  неделя {monday:%d.%m}–{monday + timedelta(days=6):%d.%m}: {people} чел., {n} смен")
            if report.unclear:
                lines.append("\nНе выходят в зал (нет часов в ячейке):")
                lines += [f"  {service.fmt_day(d)} {n}: {v}" for d, n, v in report.unclear]
            if report.notes:
                lines.append("\nСмены с пометками (в роспись попадают):")
                lines += [f"  {service.fmt_day(d)} {n}: {v}" for d, n, v in report.notes]
            await message.answer("\n".join(lines)[:4000])
            return
        try:
            entries, problems = service.load_rotation(db, path)
        except Exception as e:
            await message.answer(f"Не понял, что это за файл: {e}")
            return
        log(message.from_user, "upload_rotation", details=doc.file_name or "")
        lines = [f"📥 Очередность загружена: {len(entries)} записей."]
        if problems:
            lines.append(f"\nНе распознано ({len(problems)}), эти ячейки пропущены:")
            lines += [f"  {d:%d.%m} {n}: «{v}» — {why}" for d, n, v, why in problems]
        await message.answer("\n".join(lines)[:4000])


@router.message(F.text == BTN_ROSPIS)
async def rospis(message: Message, state: FSMContext):
    await state.clear()
    kb = days_keyboard("r")
    if not kb:
        await message.answer("На ближайшие дни нет расписания — пришлите файл с расписанием.")
        return
    await message.answer("На какой день роспись? Или просто напишите дату, например: 30.09", reply_markup=kb)


@router.callback_query(F.data.startswith("r:"))
@router.callback_query(F.data.startswith("a:"))
async def on_day(cb: CallbackQuery):
    await cb.answer()
    await show_day(cb.message, date.fromisoformat(cb.data[2:]), user=cb.from_user)


@router.callback_query(F.data.startswith("new:"))
async def on_remake(cb: CallbackQuery):
    await cb.answer()
    await cb.message.edit_reply_markup(reply_markup=None)
    await make_and_send(cb.message, date.fromisoformat(cb.data[4:]), seed=0, user=cb.from_user)


@router.message(F.text == BTN_ARCHIVE)
async def archive(message: Message, state: FSMContext):
    await state.clear()
    days = db.archive_days(8)
    if not days:
        await message.answer("В архиве пока пусто: туда попадают утверждённые росписи.")
        return
    buttons = [
        InlineKeyboardButton(text=service.fmt_day(d), callback_data=f"a:{d.isoformat()}") for d in days
    ]
    rows = [buttons[i:i + 2] for i in range(0, len(buttons), 2)]
    await message.answer(
        "Последние утверждённые росписи. Или напишите любую дату, например: 28.09",
        reply_markup=InlineKeyboardMarkup(inline_keyboard=rows),
    )


# --- Google Таблицы -----------------------------------------------------------
async def google_sync():
    """Свежие расписание и очередность из Google в базу. -> отчёт или None (Google не подключён)."""
    if not gsheets.configured():
        return None
    data = await asyncio.to_thread(gsync.fetch)  # сеть — в отдельном потоке
    before = max_waiter_id()
    report = gsync.apply(db, data)               # база — в основном
    if max_waiter_id() > before:
        asyncio.create_task(ask_about_new_waiters(before))
    return report


def max_waiter_id():
    return db.con.execute("SELECT COALESCE(MAX(id), 0) FROM waiters").fetchone()[0]


async def ask_about_new_waiters(since_id):
    """Новое имя в расписании — владельцу вопрос: новый официант или опечатка в имени известного.
    Опечатка без этого вопроса = «новый человек» без истории, и очередность для него не работает."""
    if BOT is None or not OWNER_ID:
        return
    for r in db.con.execute("SELECT id, name FROM waiters WHERE id>? ORDER BY id", (since_id,)).fetchall():
        similar = db.similar_names(r["id"])
        buttons = [[InlineKeyboardButton(text=f"✏️ Опечатка, это {n}", callback_data=f"nw:m:{r['id']}:{i}")]
                   for i, n in similar]
        buttons.append([InlineKeyboardButton(text="✅ Это новый официант", callback_data=f"nw:ok:{r['id']}")])
        text = f"🆕 В расписании новое имя: «{r['name']}».\n" + (
            "Это опечатка в имени того, кто уже работает, или новый официант?" if similar
            else "Похожих имён нет — видимо, новый официант.")
        log(None, "new_waiter", details=r["name"])
        try:
            await BOT.send_message(OWNER_ID, text, reply_markup=InlineKeyboardMarkup(inline_keyboard=buttons))
        except Exception:
            logging.exception("Не спросил про новое имя %s", r["name"])


@router.callback_query(F.data.startswith("nw:"))
async def on_new_waiter(cb: CallbackQuery):
    await cb.answer()
    if cb.from_user.id != OWNER_ID:
        return
    parts = cb.data.split(":")
    src = int(parts[2])
    row = db.con.execute("SELECT name FROM waiters WHERE id=?", (src,)).fetchone()
    if row is None:
        await cb.message.edit_text("Уже разобрано.")
        return
    if parts[1] == "ok":
        log(cb.from_user, "new_waiter_ok", details=row["name"])
        await cb.message.edit_text(f"✅ «{row['name']}» — новый официант. Записал.")
        return
    dst = int(parts[3])
    target = db.con.execute("SELECT name FROM waiters WHERE id=?", (dst,)).fetchone()
    if target is None:
        await cb.message.edit_text("Этого официанта уже нет в базе — ничего не менял.")
        return
    moved = db.merge_waiter(src, dst)
    log(cb.from_user, "merge_waiter", details=f"{row['name']} → {target['name']}")
    await cb.message.edit_text(
        f"✏️ «{row['name']}» — это {target['name']}. Перенёс записей: {moved}; "
        f"очередность и архив теперь у {target['name']}. Это написание бот запомнил.")
    push_later()


async def google_push():
    """Очередность бота и копии оригиналов — в рабочую таблицу «Роспись-бот»."""
    if not gsheets.configured() or not os.environ.get("GS_WORK"):
        return
    payload = gsync.push_payload(db)
    await asyncio.to_thread(gsync.push, payload)


def push_later():
    """Записать в рабочую таблицу в фоне — менеджер ответ не ждёт."""
    async def run():
        try:
            await google_push()
        except Exception:
            logging.exception("Не удалось записать в рабочую Google-таблицу")
    asyncio.create_task(run())


SA_EMAIL = os.environ.get("GS_SA_EMAIL", "служебный аккаунт бота")


def google_error_text(e, writing):
    """Понятное объяснение ошибки Google для менеджера."""
    if "403" in str(e) or "permission" in str(e).lower():
        if writing:
            return ("у бота нет права записи в таблицу «Роспись-бот». Откройте её → «Поделиться» → "
                    f"{SA_EMAIL} → роль «Редактор».")
        return ("у бота нет доступа к одной из исходных таблиц (расписание или очередность). "
                f"Откройте её → «Поделиться» → {SA_EMAIL} → роль «Читатель».")
    return f"{type(e).__name__}: {e}"


def next_monday(today=None):
    today = today or date.today()
    return today + timedelta(days=7 - today.weekday())


def work_link():
    return f"https://docs.google.com/spreadsheets/d/{gsheets.sheet_id(os.environ.get('GS_WORK', ''))}"


async def make_week_plan(monday):
    """Черновик расписания на неделю -> в рабочую таблицу. -> planner.Plan"""
    await google_sync()  # свежее расписание: нормы и «кто закрывал в воскресенье»
    rows = await asyncio.to_thread(gsheets.schedule_rows, gsync.sources()["GS_SCHEDULE"], "Заявки")
    people = planner.read_requests(rows, monday)
    if not people:
        raise ValueError(f"В «Заявках» нет блока «ОФИЦИАНТЫ» на неделю с {monday:%d.%m}.")
    targets = planner.learn_targets(db, monday)
    prev = {names.key(s["name"]): (s["start"], s["end"]) for s in db.shifts_on(monday - timedelta(days=1))}
    plan = await asyncio.to_thread(planner.make_plan, people, monday, targets, prev)
    table = planner.plan_table(plan, datetime.now())
    await asyncio.to_thread(gsheets.write_schedule_draft, os.environ["GS_WORK"], "Черновик расписания", table, 0)
    return plan


@router.message(F.text == BTN_PLAN)
async def on_plan(message: Message, state: FSMContext):
    await state.clear()
    if not gsheets.configured() or not os.environ.get("GS_WORK"):
        await message.answer("Для черновика расписания нужны подключённые Google Таблицы.")
        return
    first = next_monday()
    buttons = [[InlineKeyboardButton(text=f"{m:%d.%m}–{m + timedelta(days=6):%d.%m}",
                                     callback_data=f"plan:{m.isoformat()}")]
               for m in (first, first + timedelta(days=7))]
    await message.answer("На какую неделю черновик?", reply_markup=InlineKeyboardMarkup(inline_keyboard=buttons))


@router.callback_query(F.data.startswith("plan:"))
async def on_plan_week(cb: CallbackQuery):
    await cb.answer()
    await cb.message.edit_reply_markup(reply_markup=None)
    message = cb.message
    monday = date.fromisoformat(cb.data[5:])
    await message.answer(f"Составляю черновик расписания на {monday:%d.%m}–{monday + timedelta(days=6):%d.%m} "
                         "по заявкам… (до минуты)")
    try:
        plan = await make_week_plan(monday)
    except (ValueError, RuntimeError) as e:
        await message.answer(f"⚠️ {e}")
        return
    except Exception as e:  # ошибки Google (нет доступа и т. п.)
        log(cb.from_user, "sync_error", details=f"черновик расписания: {type(e).__name__}: {e}")
        await message.answer(f"⚠️ Не получилось: {google_error_text(e, writing=True)}")
        return
    db.set_meta("plan_week", monday.isoformat())
    pct = plan.fulfilled / plan.total if plan.total else 1
    log(cb.from_user, "plan", details=f"неделя {monday:%d.%m}, заявки {pct:.0%}")
    await message.answer(planner.summary_text(plan) + f"\n\nЧерновик: {work_link()}\n(вкладка «Черновик расписания»)")


async def send_owner(bot, text):
    """Сообщение владельцу (длинное — по частям)."""
    if not OWNER_ID:
        return
    for part in activity.split_message(text):
        await bot.send_message(OWNER_ID, part)


def report_period(now):
    """С прошлого отчёта до now (если отчётов не было — за последние 4 дня)."""
    last = db.get_meta("report_at")
    since = datetime.fromisoformat(last) if last else now - timedelta(days=4)
    return since, now


GOOGLE_ALERT_AFTER = 3600  # столько секунд Google не работает — пишем владельцу


async def google_failed(bot, now, e, writing):
    """Google не работает: запомнить с какого времени; дольше часа — один раз сказать владельцу."""
    since = db.get_meta("gfail_since")
    if not since:
        db.set_meta("gfail_since", now.isoformat(timespec="minutes"))
        return
    if db.get_meta("gfail_alerted") or (now - datetime.fromisoformat(since)).total_seconds() < GOOGLE_ALERT_AFTER:
        return
    db.set_meta("gfail_alerted", "1")
    what = "записать в таблицу «Роспись-бот»" if writing else "прочитать расписание и очередность из Google"
    await send_owner(bot, f"⚠️ С {since[8:10]}.{since[5:7]} {since[11:16]} бот не может {what}.\n"
                          f"Причина: {google_error_text(e, writing)}\n"
                          "Росписи составляются (по сохранённым данным), но таблица не обновляется, "
                          "а черновик расписания на неделю не запишется. Как только заработает — напишу.")


async def google_ok(bot, now):
    """Google снова работает — если владельцу писали о сбое, сказать, что всё в порядке."""
    since = db.get_meta("gfail_since")
    if not since:
        return
    if db.get_meta("gfail_alerted"):
        await send_owner(bot, f"✅ Связь с Google восстановлена (не работала с {since[8:10]}.{since[5:7]} "
                              f"{since[11:16]} по {now:%d.%m %H:%M}). Таблица «Роспись-бот» обновлена.")
    db.set_meta("gfail_since", "")
    db.set_meta("gfail_alerted", "")


async def check_roster_changes(bot, now):
    """Расписание поменяли после утверждения росписи (сегодня и ближайшие 3 дня) — сказать менеджеру
    зала на смене (как напоминания: только MANAGERS_TG; никого — владельцу). Одно и то же — один раз."""
    for i in range(4):
        day = now.date() + timedelta(days=i)
        key = f"roster_chg_{day.isoformat()}"
        lines = service.roster_changes(db, day)
        sign = "\n".join(lines)
        if not lines or db.get_meta(key) == sign:
            if not lines and db.get_meta(key):
                db.set_meta(key, "")
            continue
        db.set_meta(key, sign)
        ids, why = reminders.on_duty_recipients(db, now, MANAGERS_TG) if MANAGERS_TG else ([], "")
        if not ids:
            ids, why = [OWNER_ID], (why + " — пишу владельцу").strip(" —")
        text = (f"⚠️ Расписание на {service.fmt_day(day)} изменилось после того, как роспись утвердили:\n"
                + "\n".join(lines)
                + "\n\nПроверьте роспись: «🤒 Кто-то не вышел» переделает только нужные росписи, "
                  "«🔄 Составить заново» — весь день.")
        sent = []
        for uid in dict.fromkeys(ids):
            try:
                await bot.send_message(uid, text[:4000], reply_markup=remake_kb(day))
                sent.append(uid)
            except Exception:
                logging.exception("Не смог написать %s", uid)
        log(None, "roster_changed", day,
            f"{len(lines)} расхождений; кому: {reminders.names_of(sent, MANAGERS_TG) or 'никому'} ({why})")


def plan_due(now):
    """Пора составлять черновик на следующую неделю: со среды 16:00 и до конца недели (если не вышло сразу)."""
    return (now.weekday() == 2 and now.hour >= 16) or now.weekday() > 2


async def auto_week_plan(bot, now):
    """Черновик на следующую неделю. Неделя отмечается сделанной только после записи в таблицу;
    при сбое — повтор раз в час до воскресенья, владельцу — один раз, что не получилось и почему."""
    monday = next_monday(now.date())
    if not (gsheets.configured() and os.environ.get("GS_WORK") and plan_due(now)):
        return
    if db.get_meta("plan_week") == monday.isoformat():
        return
    tried = db.get_meta("plan_try")
    if tried and (now - datetime.fromisoformat(tried)).total_seconds() < 3600:
        return
    db.set_meta("plan_try", now.isoformat(timespec="minutes"))
    try:
        plan = await make_week_plan(monday)
    except Exception as e:
        log(None, "auto_plan_error", details=f"неделя {monday:%d.%m}: {type(e).__name__}: {e}"[:300])
        if db.get_meta("plan_fail_week") != monday.isoformat():
            db.set_meta("plan_fail_week", monday.isoformat())
            reason = google_error_text(e, writing=True) if "403" in str(e) else str(e)
            await send_owner(bot, f"⚠️ Не получилось составить черновик расписания на неделю с {monday:%d.%m}.\n"
                                  f"Причина: {reason}\nБуду пробовать раз в час до воскресенья; "
                                  f"можно и вручную — кнопка «{BTN_PLAN}».")
        raise
    db.set_meta("plan_week", monday.isoformat())
    pct = plan.fulfilled / plan.total if plan.total else 1
    log(None, "auto_plan", details=f"неделя {monday:%d.%m}, заявки выполнены {pct:.0%}")
    await send_owner(bot, planner.summary_text(plan) + f"\n\nЗаявки закрыты — бот составил черновик.\n"
                     f"{work_link()}\n(вкладка «Черновик расписания»). Пересоставить — кнопка «{BTN_PLAN}».")


async def google_loop(bot):
    """Каждые 10 минут проверка: раз в час — обновление из Google и рабочей таблицы
    (не работает дольше часа — владельцу); со среды 16:00 — черновик расписания на следующую неделю
    (владельцу; при сбое — повтор раз в час);
    в среду и воскресенье в 21:00 — отчёт владельцу о работе бота."""
    last_sync = None
    sync_failed = False
    while True:
        now = datetime.now()
        try:
            if gsheets.configured() and (last_sync is None or (now - last_sync).total_seconds() >= 3600):
                writing = False
                try:
                    report = await google_sync()
                    writing = True
                    await google_push()
                    sync_failed = False
                    logging.warning("Google: %s", report)
                    await google_ok(bot, now)
                    await check_roster_changes(bot, now)
                except Exception as e:
                    if not sync_failed:  # в журнал — один раз, а не каждый час
                        log(None, "sync_error", details=f"{'запись' if writing else 'чтение'}: {type(e).__name__}: {e}")
                    sync_failed = True
                    await google_failed(bot, now, e, writing)
                    raise
                finally:
                    last_sync = now
        except Exception:
            logging.exception("Обновление из Google не удалось")
        try:
            await auto_week_plan(bot, now)
        except Exception:
            logging.exception("Черновик расписания не составлен")
        try:
            key = now.date().isoformat()
            if now.weekday() in REPORT_DAYS and now.hour >= REPORT_HOUR and db.get_meta("report_day") != key:
                db.set_meta("report_day", key)
                since, until = report_period(now)
                await send_owner(bot, activity.build_report(db, since, until))
                db.set_meta("report_at", until.isoformat(timespec="seconds"))
        except Exception:
            logging.exception("Отчёт владельцу не отправлен")
        try:
            await remind_unapproved(bot, now)
        except Exception:
            logging.exception("Напоминание о росписи не отправлено")
        await asyncio.sleep(600)


async def remind_unapproved(bot, now):
    """22:00 — про роспись на завтра, 7:00 — про роспись на сегодня, если её не утвердили."""
    if not MANAGERS_TG:
        return
    today = now.date()
    jobs = []
    if now.hour >= REMIND_EVENING_HOUR and db.get_meta("remind_evening") != today.isoformat():
        db.set_meta("remind_evening", today.isoformat())  # один раз за вечер
        jobs.append((today + timedelta(days=1), "evening"))
    if REMIND_MORNING_HOUR <= now.hour < 12 and db.get_meta("remind_morning") != today.isoformat():
        db.set_meta("remind_morning", today.isoformat())
        jobs.append((today, "morning"))
    known = set(db.schedule_days())
    for day, kind in jobs:
        if day not in known or reminders.is_approved(db, day):
            continue
        if kind == "evening":
            ids, why = reminders.evening_recipients(db, today, MANAGERS_TG)
            text = f"⏰ Роспись на завтра, {service.fmt_day(day)}, ещё не утверждена."
        else:
            ids, why = reminders.morning_recipients(db, today, MANAGERS_TG)
            text = f"⏰ Роспись на сегодня, {service.fmt_day(day)}, так и не утверждена!"
        text += "\nСоставьте её кнопкой ниже и нажмите «✅ Утвердить»."
        if not ids:
            ids, why = [OWNER_ID], f"{why} — пишу владельцу"
        kb = InlineKeyboardMarkup(inline_keyboard=[[
            InlineKeyboardButton(text=f"🗓 Роспись на {service.fmt_day(day)}", callback_data=f"r:{day.isoformat()}")]])
        sent = []
        for uid in dict.fromkeys(ids):
            try:
                await bot.send_message(uid, text, reply_markup=kb)
                sent.append(uid)
            except Exception:
                logging.exception("Не смог написать %s", uid)
        log(None, "remind", day, f"{'вечер' if kind == 'evening' else 'утро'}: "
            f"{reminders.names_of(sent, MANAGERS_TG) or 'никому'} ({why})")


@router.message(Command("napomnit", "напомнить"))
async def on_remind_preview(message: Message):
    """Владельцу: кому бот напишет, если роспись не утвердят. Сам ничего не отправляет."""
    if message.from_user.id != OWNER_ID:
        await message.answer("Это доступно только владельцу бота.")
        return
    if not MANAGERS_TG:
        await message.answer("Список менеджеров для напоминаний (MANAGERS_TG) не задан.")
        return
    today = date.today()
    tomorrow = today + timedelta(days=1)
    ev, ev_why = reminders.evening_recipients(db, today, MANAGERS_TG)
    mo, mo_why = reminders.morning_recipients(db, tomorrow, MANAGERS_TG)
    status = "утверждена ✅" if reminders.is_approved(db, tomorrow) else "НЕ утверждена"
    await message.answer(
        f"Роспись на {service.fmt_day(tomorrow)}: {status}.\n"
        f"• Сегодня в {REMIND_EVENING_HOUR}:00, если не утвердят: "
        f"{reminders.names_of(ev, MANAGERS_TG) or 'владельцу'} ({ev_why}).\n"
        f"• Завтра в {REMIND_MORNING_HOUR}:00, если так и не утвердят: "
        f"{reminders.names_of(mo, MANAGERS_TG) or 'владельцу'} ({mo_why}).\n"
        f"Напоминания получают только: {reminders.names_of(list(MANAGERS_TG.values()), MANAGERS_TG)}."
    )


@router.message(Command("otchet", "отчет", "отчёт", "report"))
async def on_report(message: Message):
    """Отчёт владельцу прямо сейчас (за время с прошлого отчёта). Плановые отчёты это не сдвигает."""
    if message.from_user.id != OWNER_ID:
        await message.answer("Отчёт доступен только владельцу бота.")
        return
    since, until = report_period(datetime.now())
    for part in activity.split_message(activity.build_report(db, since, until)):
        await message.answer(part)


@router.message(F.text == BTN_GOOGLE)
async def on_google(message: Message, state: FSMContext):
    await state.clear()
    if not gsheets.configured():
        await message.answer("Google Таблицы не подключены.")
        return
    await message.answer("Обновляю из Google…")
    try:
        report = await google_sync()  # чтение оригиналов
    except Exception as e:
        log(message.from_user, "sync_error", details=f"чтение: {type(e).__name__}: {e}")
        await message.answer(f"⚠️ Не удалось прочитать Google Таблицы: {google_error_text(e, writing=False)}")
        return
    log(message.from_user, "google")
    try:
        await google_push()  # запись в «Роспись-бот»
    except Exception as e:
        log(message.from_user, "sync_error", details=f"запись: {type(e).__name__}: {e}")
        await message.answer(
            f"✅ Расписание и очередность из Google обновлены — {report}.\n"
            f"⚠️ А в рабочую таблицу записать не получилось: {google_error_text(e, writing=True)}"
        )
        return
    await google_ok(message.bot, datetime.now())
    await message.answer(f"✅ Обновлено из Google — {report}.\nРабочая таблица «Роспись-бот» тоже обновлена.")


def table_kb():
    """Кнопка-ссылка на рабочую таблицу «Роспись-бот»."""
    return InlineKeyboardMarkup(inline_keyboard=[[InlineKeyboardButton(text="📗 Открыть «Роспись-бот»", url=work_link())]])


@router.message(Command("sait"))
@router.message(F.text == BTN_SITE)
async def on_site(message: Message, state: FSMContext):
    await state.clear()
    if not (WEB_URL and WEB_PORT):
        await message.answer("Сайт росписи пока не включён.")
        return
    link = webapp.login_link(WEB_URL, message.from_user.id, message.from_user.full_name)
    await message.answer(
        "Сайт росписи: роспись дня с перетаскиванием фамилий, команды, утверждение.\n"
        "Ссылка для входа — одноразовая, действует 10 минут; дальше браузер запомнит вас на 30 дней. "
        "Никому её не пересылайте.",
        reply_markup=InlineKeyboardMarkup(inline_keyboard=[[InlineKeyboardButton(text="🌐 Открыть сайт", url=link)]]),
    )


@router.message(F.text == BTN_TABLE)
async def on_table(message: Message, state: FSMContext):
    await state.clear()
    if not os.environ.get("GS_WORK"):
        await message.answer("Рабочая таблица «Роспись-бот» не подключена.")
        return
    await message.answer(
        "Таблица «Роспись-бот»: очередность бота, черновик расписания, копии расписания и заявок.",
        reply_markup=table_kb(),
    )


async def make_and_send(message: Message, day, seed, user=None):
    google_note = ""
    try:
        await google_sync()  # свежее расписание: правки в Google учитываются сразу
    except Exception as e:
        logging.exception("Google недоступен")
        google_note = f"\n(Google сейчас недоступен — беру расписание, сохранённое ранее: {type(e).__name__})"
    if day not in set(db.schedule_days()):
        await message.answer(f"На {service.fmt_day(day)} в расписании никого нет.{google_note}")
        return
    await message.answer(f"Составляю роспись на {service.fmt_day(day)}…{google_note}")
    try:
        # считается за доли секунды — в том же потоке, что и база (SQLite не любит чужие потоки)
        draft = service.make_auto_draft(db, day, seed)
    except (ValueError, solver.NotEnoughPeople) as e:
        await message.answer(f"⚠️ {e}")
        return
    drafts[message.chat.id] = draft
    open_roster[message.chat.id] = "draft"
    log(user, "again" if seed else "draft", day)
    await send_draft(message, draft)


@router.errors()
async def on_error(event: ErrorEvent):
    """Любая неожиданная ошибка — сообщить в чат, а не молчать."""
    logging.exception("Ошибка при обработке сообщения", exc_info=event.exception)
    update = event.update
    who = (update.message or update.callback_query)
    log(who.from_user if who else None, "error", details=f"{type(event.exception).__name__}: {event.exception}")
    chat = (update.message or (update.callback_query and update.callback_query.message))
    if chat:
        await chat.answer(
            f"❌ Ошибка: {type(event.exception).__name__}: {event.exception}\n"
            "Перешлите это сообщение администратору."
        )
    return True


@router.callback_query(F.data.startswith("d:"))
async def on_draft_action(cb: CallbackQuery, state: FSMContext):
    draft = drafts.get(cb.message.chat.id)
    if not draft:
        await cb.answer("Черновик устарел, сделайте роспись заново", show_alert=True)
        return
    action = cb.data[2:]
    await cb.answer()
    await cb.message.edit_reply_markup(reply_markup=None)
    if action == "ok":
        service.approve(db, draft, approved_by=cb.from_user.full_name)
        drafts.pop(cb.message.chat.id, None)
        open_roster[cb.message.chat.id] = draft.day
        log(cb.from_user, "approve", draft.day)
        push_later()
        await cb.message.answer(
            f"✅ Роспись на {service.fmt_day(draft.day)} утверждена, записана в очередность "
            f"и сохранена в архив.\nЕсли кто-то не выйдет — нажмите кнопку ниже "
            f"(или найдите роспись в «{BTN_ARCHIVE}»).",
            reply_markup=remake_kb(draft.day),
        )
    elif action == "again":
        await make_and_send(cb.message, draft.day, seed=draft.seed + 1, user=cb.from_user)
    elif action == "swap":
        await state.set_state(Flow.swap)
        await cb.message.answer("Кого поменять местами? Напишите две фамилии через пробел.")
    else:
        drafts.pop(cb.message.chat.id, None)
        open_roster.pop(cb.message.chat.id, None)
        log(cb.from_user, "cancel", draft.day)
        await cb.message.answer("Отменено, в очередность ничего не записано.")


@router.message(Flow.swap, F.text)
async def on_swap(message: Message, state: FSMContext):
    draft = drafts.get(message.chat.id)
    words = message.text.split()
    if not draft or len(words) != 2:
        await message.answer("Напишите две фамилии через пробел, например: Иванов Петрова")
        return
    found = []
    for w in words:
        rows = db.find_waiter(w)
        if len(rows) != 1:
            await message.answer(f"«{w}»: " + ("не нашёл" if not rows else "несколько совпадений, уточните"))
            return
        found.append(rows[0]["id"])
    service.swap(draft, *found)
    log(message.from_user, "swap", draft.day, " ↔ ".join(r["name"] for w in words for r in db.find_waiter(w)[:1]))
    await state.clear()
    await send_draft(message, draft)


# --- кто-то не вышел -------------------------------------------------------
@router.callback_query(F.data.startswith("abs:"))
async def on_absent_start(cb: CallbackQuery, state: FSMContext):
    src = cb.data[4:]  # draft — текущий черновик, иначе дата утверждённой росписи
    if src == "draft" and cb.message.chat.id not in drafts:
        await cb.answer("Черновик устарел, сделайте роспись заново", show_alert=True)
        return
    if src != "draft" and not db.load_archive(date.fromisoformat(src)):
        await cb.answer("Утверждённая роспись за этот день не найдена", show_alert=True)
        return
    await cb.answer()
    await state.set_state(Flow.absent)
    await state.update_data(src=src)
    await cb.message.answer("Кто не вышел? Напишите фамилию.")


def _absent_source(chat_id, src):
    if src == "draft":
        draft = drafts.get(chat_id)
        return copy.deepcopy(draft) if draft else None  # черновик не трогаем до «Сохранить»
    saved = service.archived_draft(db, date.fromisoformat(src))
    return saved[0] if saved else None


@router.message(Flow.absent, F.text)
async def on_absent_name(message: Message, state: FSMContext):
    src = (await state.get_data()).get("src")
    draft = _absent_source(message.chat.id, src)
    if not draft:
        await state.clear()
        await message.answer("Роспись не найдена — сделайте её заново.")
        return
    rows = db.find_waiter(message.text.split()[0]) if message.text.split() else []
    if len(rows) != 1:
        await message.answer("Не нашёл такого официанта" if not rows else "Несколько совпадений, уточните фамилию")
        return
    wid, name = rows[0]["id"], rows[0]["name"]
    times = service.slots_with(draft, wid)
    if not times:
        await message.answer(f"{name} не стоит ни в одной росписи на {service.fmt_day(draft.day)}.")
        return
    await state.clear()
    fixes[message.chat.id] = {"draft": draft, "wid": wid, "src": src}
    buttons = []
    for t in times:
        part = next(p for p in draft.parts if t in p.slots)
        buttons.append([InlineKeyboardButton(text=f"с {t}:00 до {part.until(t)}:00", callback_data=f"absT:{t}")])
    if len(times) > 1:
        buttons.append([InlineKeyboardButton(text="🗓 Весь день — все его росписи", callback_data="absT:all")])
    await message.answer(
        f"{name} на {service.fmt_day(draft.day)} стоит в этих росписях. Какую переделать?",
        reply_markup=InlineKeyboardMarkup(inline_keyboard=buttons),
    )


@router.callback_query(F.data.startswith("absT:"))
async def on_absent_slot(cb: CallbackQuery):
    fix = fixes.get(cb.message.chat.id)
    if not fix:
        await cb.answer("Начните заново: «🤒 Кто-то не вышел»", show_alert=True)
        return
    await cb.answer()
    await cb.message.edit_reply_markup(reply_markup=None)
    draft, wid = fix["draft"], fix["wid"]
    arg = cb.data[5:]
    times = service.slots_with(draft, wid) if arg == "all" else [int(arg)]
    fix["times"], fix["all"] = times, arg == "all"
    await cb.message.answer("Переделываю…")
    try:
        report = service.rebuild_without(db, draft, wid, times)
    except (ValueError, solver.NotEnoughPeople) as e:
        fixes.pop(cb.message.chat.id, None)
        await cb.message.answer(f"⚠️ Не получилось: {e}")
        return
    await send_images(cb.message, service.draft_images(db, draft, only=set(times)), "zamena")
    warn = [
        f"  ⚠️ {service._names(db, draft)[w]} — {service.repeat_phrase(l, when, ago)}"
        for part in draft.parts for w, l, when, ago in part.repeat_info
        if part.result.main_time in times
    ]
    text = "\n".join(
        [f"Замена на {service.fmt_day(draft.day)}. Что изменится:", *report]
        + (["", "Повторы в росписи, которая идёт в очередность:", *warn] if warn else [])
        + ["", "Сохранить?"]
    )
    await cb.message.answer(text[:4000], reply_markup=FIX_KB)


@router.callback_query(F.data.startswith("fix:"))
async def on_fix_action(cb: CallbackQuery):
    fix = fixes.pop(cb.message.chat.id, None)
    await cb.answer()
    await cb.message.edit_reply_markup(reply_markup=None)
    if not fix or cb.data == "fix:cancel":
        if fix:
            log(cb.from_user, "absent_cancel", fix["draft"].day)
        await cb.message.answer("Замена отменена, роспись не изменилась.")
        return
    draft = fix["draft"]
    who_absent = db.waiter_names().get(fix["wid"], "?")
    when = "весь день" if fix.get("all") else ", ".join(f"с {t}:00" for t in fix.get("times", []))
    log(cb.from_user, "absent", draft.day, f"не вышел(а) {who_absent} ({when})"
        + ("; в черновике" if fix["src"] == "draft" else "; в утверждённой росписи"))
    if fix["src"] == "draft":
        drafts[cb.message.chat.id] = draft
        await send_draft(cb.message, draft)  # дальше — как обычно: утвердить и т. д.
        return
    service.approve(db, draft, approved_by=cb.from_user.full_name)
    if fix.get("all"):
        db.remove_shift(draft.day, fix["wid"])
    push_later()
    await cb.message.answer(
        f"✅ Замена сохранена: роспись на {service.fmt_day(draft.day)} обновлена в архиве и очередности.",
        reply_markup=remake_kb(draft.day),
    )


# --- статистика --------------------------------------------------------------
@router.message(F.text == BTN_STATS)
async def stats_menu(message: Message, state: FSMContext):
    await state.clear()
    months = stats.months_with_data(db)
    if not months:
        await message.answer("Данных для статистики пока нет.")
        return
    buttons = [[InlineKeyboardButton(text=stats.month_title(y, m), callback_data=f"st:{y}-{m:02d}")] for y, m in months]
    await message.answer("За какой месяц отчёт?", reply_markup=InlineKeyboardMarkup(inline_keyboard=buttons))


@router.callback_query(F.data.startswith("st:"))
async def on_stats(cb: CallbackQuery):
    await cb.answer()
    year, month = map(int, cb.data[3:].split("-"))
    await cb.message.answer("Собираю отчёт…")
    with tempfile.TemporaryDirectory() as tmp:
        path = Path(tmp) / f"Статистика {stats.month_title(year, month)}.xlsx"
        summary = stats.month_report(db, year, month, path)
        if summary is None:
            await cb.message.answer("За этот месяц данных нет.")
            return
        log(cb.from_user, "stats", details=stats.month_title(year, month))
        await cb.message.answer_document(FSInputFile(path), caption=summary[:1000])


@router.message(F.text == BTN_WHO)
async def who(message: Message, state: FSMContext):
    await state.clear()
    if not os.environ.get("GS_MANAGERS"):
        await who_days(message, "w")
        return
    kb = InlineKeyboardMarkup(inline_keyboard=[[
        InlineKeyboardButton(text="🍽 Официанты", callback_data="wk:w"),
        InlineKeyboardButton(text="👔 Менеджеры зала", callback_data="wk:wm"),
    ]])
    await message.answer("Кто работает — кого показать?", reply_markup=kb)


@router.callback_query(F.data.startswith("wk:"))
async def on_who_kind(cb: CallbackQuery):
    await cb.answer()
    await who_days(cb.message, cb.data[3:])


async def who_days(message: Message, prefix):
    if prefix == "wm":
        known = {date.fromisoformat(r[0]) for r in db.con.execute(
            "SELECT DISTINCT day FROM staff_shifts WHERE dept='managers'")}
        kb = days_keyboard("wm", known)
    else:
        kb = days_keyboard("w")
    if not kb:
        await message.answer("На ближайшие дни нет расписания.")
        return
    await message.answer("Какой день?", reply_markup=kb)


@router.callback_query(F.data.startswith("wm:"))
async def on_who_managers(cb: CallbackQuery):
    await cb.answer()
    day = date.fromisoformat(cb.data[3:])
    log(cb.from_user, "who", day, "менеджеры")
    rows = db.staff_on("managers", day)
    lines = [f"{service.fmt_day(day)}, менеджеры зала по расписанию:"]
    lines += [f"  {r['hours']}  {r['name']}" for r in rows] or ["  никого"]
    await cb.message.answer("\n".join(lines))


@router.callback_query(F.data.startswith("w:"))
async def on_who(cb: CallbackQuery):
    await cb.answer()
    day = date.fromisoformat(cb.data[2:])
    log(cb.from_user, "who", day)
    rows = db.shifts_on(day)
    lines = [f"{service.fmt_day(day)}, официанты по расписанию:"]
    for r in sorted(rows, key=lambda r: (r["start"], r["name"])):
        lines.append(f"  {r['start']}–{r['end']}  {r['name']}" + (f"  ({r['note']})" if r["note"] else ""))
    await cb.message.answer("\n".join(lines))


@router.message(F.text == BTN_POSITIONS)
async def positions_menu(message: Message, state: FSMContext):
    await state.clear()
    people = person_report.recent_waiters(db)
    if not people:
        await message.answer("За последний месяц в очередности никого нет.")
        return
    def short(name):
        parts = name.split()
        return parts[0] + (f" {parts[1][0]}." if len(parts) > 1 else "")
    buttons = [InlineKeyboardButton(text=short(r["name"]), callback_data=f"pw:{r['id']}") for r in people]
    rows = [buttons[i:i + 3] for i in range(0, len(buttons), 3)]
    await message.answer("Чьи позиции показать?", reply_markup=InlineKeyboardMarkup(inline_keyboard=rows))


@router.callback_query(F.data.startswith("pw:"))
async def on_positions(cb: CallbackQuery):
    await cb.answer()
    wid = int(cb.data[3:])
    log(cb.from_user, "positions", details=db.waiter_names().get(wid, ""))
    for part in activity.split_message(person_report.report(db, wid)):
        await cb.message.answer(part)


@router.message(Command("нет", "net", "off"))
async def off(message: Message, command: CommandObject):
    args = (command.args or "").split()
    if not args:
        await message.answer("Пример: /нет Иванов 30.09")
        return
    day = parse_day(" ".join(args[1:])) or date.today() + timedelta(days=1)
    rows = db.find_waiter(args[0])
    if len(rows) != 1:
        await message.answer("Не нашёл такого официанта" if not rows else "Несколько совпадений, уточните фамилию")
        return
    db.remove_shift(day, rows[0]["id"])
    log(message.from_user, "off", day, rows[0]["name"])
    await message.answer(f"{rows[0]['name']} убран(а) из смены {service.fmt_day(day)}. Сделайте роспись заново.")


@router.message(F.text == BTN_EXPORT)
async def export(message: Message):
    with tempfile.TemporaryDirectory() as tmp:
        path = Path(tmp) / f"Очередность {date.today():%d.%m.%Y}.xlsx"
        service.export_rotation(db, path)
        log(message.from_user, "export")
        await message.answer_document(FSInputFile(path))


# --- текстовые команды -------------------------------------------------------------
async def handle_command(message: Message):
    """Команда для открытой росписи («поменяй Киселева и Рябинину с 10»). -> True, если это была команда."""
    chat = message.chat.id
    target = open_roster.get(chat)
    draft = None
    if target == "draft" and chat in drafts:
        draft = copy.deepcopy(drafts[chat])  # черновик меняется только после «Применить»
    elif isinstance(target, date):
        saved = service.archived_draft(db, target)
        draft = saved[0] if saved else None
    if draft is None:
        if any(w in message.text.lower() for w in ("помен", "пуст", "передела", "постав", "человек", "добав", "убери", "вместо", "ушел", "ушёл")):
            await message.answer("Сначала откройте роспись (кнопка «🗓 Роспись» или дата сообщением), "
                                 "потом пишите команду.\n\n" + commands.EXAMPLES)
            return True
        return False
    all_names = service._names(db, draft)
    present = {w for part in draft.parts for t in part.slots
               for w in [*part.result.assign[t].values(), *part.result.left_out.get(t, [])]}
    try:
        # несколько команд — каждая с новой строки; выполняются по порядку, подтверждение одно на всё
        steps = [line.strip() for line in re.split(r"[\n;]", message.text) if line.strip()]
        cmds = [commands.parse(line, {w: all_names[w] for w in present}, everyone=all_names) for line in steps]
        if all(c is None for c in cmds):
            return False
        if any(c is None for c in cmds):
            bad = next(line for line, c in zip(steps, cmds) if c is None)
            raise commands.CommandError(f"Не понял строку «{bad}».\n" + commands.EXAMPLES)
        touched, lines = [], []
        for cmd in cmds:
            t, ls = commands.apply(db, draft, cmd)
            touched += [x for x in t if x not in touched]
            lines += ls
    except (ValueError, solver.NotEnoughPeople) as e:
        log(message.from_user, "command_fail", draft.day, f"«{message.text}» → {e}"[:500])  # что не понял — чтобы учить бота
        await message.answer(f"⚠️ {e}" + ("\nНичего не изменено." if len(steps) > 1 else ""))
        return True
    desc = "; ".join(commands.describe(c, all_names) for c in cmds)
    pending_cmd[chat] = {"draft": draft, "src": target, "desc": desc, "text": message.text}
    await send_images(message, service.draft_images(db, draft, only=set(touched)), "komanda")
    # повторы в изменённых главных росписях + любое «утро = вечер» (правка утра задевает вечер)
    warn = [f"  ⚠️ {all_names[w]} — {service.repeat_phrase(l, when, ago)}"
            for part in draft.parts for w, l, when, ago in part.repeat_info
            if part.result.main_time in touched or when is None]
    where = "в черновике" if target == "draft" else "в УТВЕРЖДЁННОЙ росписи — после «Применить» она утвердится заново"
    text = "\n".join([f"Понял: {desc} ({where}).", "", *lines]
                     + (["", "Повторы в росписи, которая идёт в очередность:", *warn] if warn else [])
                     + ["", "Применить?"])
    await message.answer(text[:4000], reply_markup=CMD_KB)
    return True


@router.callback_query(F.data.startswith("cmd:"))
async def on_command_action(cb: CallbackQuery):
    job = pending_cmd.pop(cb.message.chat.id, None)
    await cb.answer()
    await cb.message.edit_reply_markup(reply_markup=None)
    if not job or cb.data == "cmd:no":
        await cb.message.answer("Отменено, роспись не изменилась.")
        return
    draft = job["draft"]
    draft.notes.append(f"✏️ {job['desc']} ({cb.from_user.full_name})")
    log(cb.from_user, "command", draft.day, f"«{job['text']}» → {job['desc']}")
    if job["src"] == "draft":
        drafts[cb.message.chat.id] = draft
        open_roster[cb.message.chat.id] = "draft"
        await send_draft(cb.message, draft, header=f"Роспись на {service.fmt_day(draft.day)} (черновик, с изменениями)")
        return
    service.approve(db, draft, approved_by=cb.from_user.full_name)
    push_later()
    await cb.message.answer(
        f"✅ Сохранено: роспись на {service.fmt_day(draft.day)} изменена и утверждена заново "
        "(архив и очередность обновлены).", reply_markup=remake_kb(draft.day))


@router.message(F.text)
async def fallback(message: Message):
    if await handle_command(message):
        return
    day = parse_day(message.text)  # «роспись на 30.09», «30.09», «завтра», «роспись за 28.09»
    if day:
        await show_day(message, day, user=message.from_user)
        return
    await message.answer(
        "Напишите дату росписи (например 30.09 или «завтра»), выберите действие в меню или пришлите файл xlsx.",
        reply_markup=MENU,
    )


async def main():
    if not TOKEN:
        print("Нет токена бота.")
        print("Откройте файл файле .env, впишите токен после BOT_TOKEN= и сохраните.")
        print("Потом запустите бота ещё раз.")
        return
    logging.basicConfig(level=logging.WARNING)
    proxy = find_proxy()
    global BOT
    bot = BOT = Bot(TOKEN, session=AiohttpSession(proxy=proxy) if proxy else None)
    if WEB_URL and WEB_PORT:
        async def site_send(user_id, images, caption):
            """С сайта: картинки росписи — этому менеджеру в личку."""
            media = [InputMediaPhoto(media=BufferedInputFile(png, f"rospis_{t}.png")) for t, png in images]
            if len(media) == 1:
                await bot.send_photo(user_id, media[0].media, caption=caption, request_timeout=IMAGE_TIMEOUT)
            else:
                media[0].caption = caption
                await bot.send_media_group(user_id, media, request_timeout=IMAGE_TIMEOUT)

        ctx = webapp.Ctx(db=db, allowed=ALLOWED, log=log, on_approved=push_later, secure=WEB_URL.startswith("https"),
                         owner_id=OWNER_ID, allowed_list=ALLOWED_LIST, managers_tg=MANAGERS_TG,
                         make_plan=make_week_plan if gsheets.configured() and os.environ.get("GS_WORK") else None,
                         send_images=site_send, work_link=work_link() if os.environ.get("GS_WORK") else "", base_url=WEB_URL,
                         shared_names=[n.capitalize() for n, uid in MANAGERS_TG.items() if uid != OWNER_ID])
        await webapp.start(ctx, "127.0.0.1", WEB_PORT)
        print(f"Сайт росписи: {WEB_URL} (порт {WEB_PORT})")
    # сайт уже работает; Telegram бывает недоступен: ждём, а не выходим (иначе падал бы и сайт)
    print("Подключаюсь к Telegram" + (f" через прокси {proxy}" if proxy else "") + "…")
    warned = False
    while True:
        try:
            me = await asyncio.wait_for(bot.get_me(), 30)
            break
        except Exception as e:
            if not warned:
                print(f"\nНе удалось подключиться к Telegram ({type(e).__name__}) — пробую снова каждые 30 секунд.")
                print("Проверьте интернет и что VPN включён. Если токен меняли — проверьте его в файле .env.")
                warned = True
            await asyncio.sleep(30)
    print(f"Бот @{me.username} запущен. Пока это окно открыто — бот работает.")
    print("Чтобы остановить бота, закройте окно.")
    if ALLOWED:
        print("Доступ разрешён для ID: " + ", ".join(map(str, sorted(ALLOWED))))
    else:
        print("\nВ файле .env ещё нет ALLOWED_IDS: напишите боту /start,")
        print("он ответит вашим ID — впишите его и перезапустите бота.")
    if gsheets.configured():
        print("Google Таблицы подключены — обновление раз в час.")
        asyncio.create_task(google_loop(bot))
    dp = Dispatcher()
    dp.include_router(router)
    await dp.start_polling(bot)


if __name__ == "__main__":
    asyncio.run(main())
