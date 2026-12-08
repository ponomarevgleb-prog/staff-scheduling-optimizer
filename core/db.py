"""SQLite-база: официанты, смены из расписания, очередность позиций."""
import difflib
import json
import sqlite3
from datetime import date, datetime

from . import names

SCHEMA = """
CREATE TABLE IF NOT EXISTS waiters (
    id      INTEGER PRIMARY KEY,
    key     TEXT UNIQUE NOT NULL,
    name    TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS shifts (
    day       TEXT NOT NULL,
    waiter_id INTEGER NOT NULL REFERENCES waiters(id),
    start     INTEGER,
    end       INTEGER,
    note      TEXT NOT NULL DEFAULT '',
    raw       TEXT NOT NULL DEFAULT '',
    PRIMARY KEY (day, waiter_id)
);
-- kind: morning | evening; covers: JSON-список номеров позиций, которые блокируются
CREATE TABLE IF NOT EXISTS assignments (
    day       TEXT NOT NULL,
    waiter_id INTEGER NOT NULL REFERENCES waiters(id),
    kind      TEXT NOT NULL,
    label     TEXT NOT NULL,
    covers    TEXT NOT NULL,
    source    TEXT NOT NULL,
    PRIMARY KEY (day, waiter_id, kind)
);
-- «не выходит» (/нет, «кто-то не вышел» на весь день) — держится и после обновления расписания
CREATE TABLE IF NOT EXISTS absences (
    day       TEXT NOT NULL,
    waiter_id INTEGER NOT NULL REFERENCES waiters(id),
    PRIMARY KEY (day, waiter_id)
);
-- журнал действий менеджеров и бота (для отчёта владельцу)
CREATE TABLE IF NOT EXISTS events (
    id        INTEGER PRIMARY KEY,
    ts        TEXT NOT NULL,
    user_id   INTEGER,
    user_name TEXT NOT NULL DEFAULT '',
    action    TEXT NOT NULL,
    day       TEXT,
    details   TEXT NOT NULL DEFAULT ''
);
CREATE INDEX IF NOT EXISTS events_ts ON events(ts);
-- служебные отметки (например, на какую неделю уже разослан черновик расписания)
CREATE TABLE IF NOT EXISTS meta (
    key   TEXT PRIMARY KEY,
    value TEXT NOT NULL
);
-- смены других подразделений (dept: managers…) — только для просмотра и напоминаний, в роспись не идут;
-- hours: «8-16» / «7-15, 16-19» — только часы, подписи из таблицы отброшены
CREATE TABLE IF NOT EXISTS staff_shifts (
    dept   TEXT NOT NULL,
    day    TEXT NOT NULL,
    name   TEXT NOT NULL,
    start  INTEGER NOT NULL,   -- минуты от начала дня
    end    INTEGER NOT NULL,
    hours  TEXT NOT NULL,
    PRIMARY KEY (dept, day, name)
);
-- другие написания имени того же официанта (опечатки в расписании): ключ -> официант
CREATE TABLE IF NOT EXISTS waiter_aliases (
    key       TEXT PRIMARY KEY,
    waiter_id INTEGER NOT NULL REFERENCES waiters(id)
);
-- снимок блока «ОФИЦИАНТЫ» из листа «Заявки» по неделям: в таблице старые недели затирают,
-- а без заявок черновик расписания потом не пересчитать и не сравнить с ручным
CREATE TABLE IF NOT EXISTS requests (
    monday     TEXT PRIMARY KEY,
    rows       TEXT NOT NULL,
    updated_at TEXT NOT NULL
);
-- входы на сайт росписи: случайный ключ в cookie -> кто (Telegram ID из ALLOWED_IDS)
CREATE TABLE IF NOT EXISTS web_sessions (
    token     TEXT PRIMARY KEY,
    user_id   INTEGER NOT NULL,
    name      TEXT NOT NULL DEFAULT '',
    expires   TEXT NOT NULL
);
-- роли на сайте: owner | manager | viewer (нет записи — manager; владелец — всегда owner)
CREATE TABLE IF NOT EXISTS web_roles (
    user_id INTEGER PRIMARY KEY,
    role    TEXT NOT NULL
);
-- прежние версии утверждённых росписей (перед каждым новым утверждением) — для «Вернуть эту версию»
CREATE TABLE IF NOT EXISTS archive_versions (
    id          INTEGER PRIMARY KEY,
    day         TEXT NOT NULL,
    data        TEXT NOT NULL,
    approved_at TEXT NOT NULL,
    approved_by TEXT NOT NULL DEFAULT '',
    replaced_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS archive_versions_day ON archive_versions(day);
-- опоздания и уходы раньше (с сайта): kind late | early, at — «12:20»
CREATE TABLE IF NOT EXISTS lateness (
    id        INTEGER PRIMARY KEY,
    day       TEXT NOT NULL,
    waiter_id INTEGER NOT NULL REFERENCES waiters(id),
    kind      TEXT NOT NULL,
    at        TEXT NOT NULL,
    note      TEXT NOT NULL DEFAULT '',
    by        TEXT NOT NULL DEFAULT '',
    ts        TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS lateness_day ON lateness(day);
-- заметка менеджера к росписи дня (печатается на листе и уходит в Telegram)
CREATE TABLE IF NOT EXISTS day_notes (
    day        TEXT PRIMARY KEY,
    text       TEXT NOT NULL,
    updated_by TEXT NOT NULL DEFAULT '',
    updated_at TEXT NOT NULL
);
-- личные ссылки на сайт (выдаёт владелец): по ссылке входит только этот человек; новая ссылка отменяет прежнюю
CREATE TABLE IF NOT EXISTS web_invites (
    token   TEXT PRIMARY KEY,
    user_id INTEGER NOT NULL,
    name    TEXT NOT NULL DEFAULT '',
    expires TEXT NOT NULL,
    revoked INTEGER NOT NULL DEFAULT 0
);
-- утверждённые росписи целиком (снимок: схемы, расстановка, пометки) — для архива
CREATE TABLE IF NOT EXISTS archive (
    day         TEXT PRIMARY KEY,
    data        TEXT NOT NULL,
    approved_at TEXT NOT NULL,
    approved_by TEXT NOT NULL DEFAULT ''
);
"""


class DB:
    def __init__(self, path):
        self.con = sqlite3.connect(str(path))
        self.con.row_factory = sqlite3.Row
        self.con.executescript(SCHEMA)

    def close(self):
        self.con.close()

    # --- официанты -------------------------------------------------------
    def waiter_id(self, name, prefer_name=False) -> int:
        """Id официанта; создаёт запись при первом упоминании.

        prefer_name=True — обновить отображаемое имя (расписание — главный источник имён).
        """
        k = names.key(name)
        row = self.con.execute("SELECT id FROM waiters WHERE key=?", (k,)).fetchone()
        if not row:
            row = self.con.execute("SELECT waiter_id AS id FROM waiter_aliases WHERE key=?", (k,)).fetchone()
            if row:
                return row["id"]  # известная опечатка — имя из неё не берём
        if not row:
            row = self._similar_waiter(name)
        if row:
            if prefer_name:
                self.con.execute("UPDATE waiters SET name=? WHERE id=?", (names.clean(name), row["id"]))
            return row["id"]
        cur = self.con.execute("INSERT INTO waiters(key, name) VALUES (?, ?)", (k, names.clean(name)))
        return cur.lastrowid

    def _similar_waiter(self, name):
        """Опечатка в фамилии («Дардунов» / «Дарунов»): похожая фамилия + та же первая буква имени."""
        parts = names.clean(name).split(" ")
        initial = parts[1][:1].lower() if len(parts) > 1 else ""
        k = names.key(name)
        for row in self.con.execute("SELECT id, key, name FROM waiters"):
            other = names.clean(row["name"]).split(" ")
            other_initial = other[1][:1].lower() if len(other) > 1 else ""
            if k[-1:] != row["key"][-1:]:  # Иванов / Иванова — разные люди
                continue
            if initial == other_initial and difflib.SequenceMatcher(None, k, row["key"]).ratio() >= 0.85:
                return row
        return None

    def similar_names(self, waiter_id, limit=3):
        """Кто из уже известных официантов похож на этого (вероятная опечатка): [(id, имя)]."""
        me = self.con.execute("SELECT key, name FROM waiters WHERE id=?", (waiter_id,)).fetchone()
        if not me:
            return []
        scored = []
        for row in self.con.execute("SELECT id, key, name FROM waiters WHERE id<>?", (waiter_id,)):
            r = max(difflib.SequenceMatcher(None, me["key"], row["key"]).ratio(),
                    difflib.SequenceMatcher(None, me["name"].lower(), row["name"].lower()).ratio())
            if r >= 0.6:
                scored.append((r, row["id"], row["name"]))
        return [(i, n) for _, i, n in sorted(scored, reverse=True)[:limit]]

    def merge_waiter(self, src, dst):
        """src — то же лицо, что dst (опечатка в имени): всё переносится на dst, написание src
        запоминается, чтобы больше не создавать «нового» официанта. -> сколько записей перенесено."""
        moved = 0
        with self.con:
            for table in ("shifts", "assignments", "absences"):
                moved += self.con.execute(f"UPDATE OR IGNORE {table} SET waiter_id=? WHERE waiter_id=?", (dst, src)).rowcount
                self.con.execute(f"DELETE FROM {table} WHERE waiter_id=?", (src,))
            dst_name = self.con.execute("SELECT name FROM waiters WHERE id=?", (dst,)).fetchone()["name"]
            for row in self.con.execute("SELECT day, data FROM archive").fetchall():
                data = json.loads(row["data"])
                if str(src) not in data.get("names", {}):
                    continue
                swap = lambda w: dst if w == src else w  # noqa: E731
                for part in data["parts"]:
                    part["assign"] = {t: {l: swap(w) for l, w in a.items()} for t, a in part["assign"].items()}
                    part["left_out"] = {t: [swap(w) for w in ws] for t, ws in part["left_out"].items()}
                    part["moves"] = [[swap(m[0]), *m[1:]] for m in part["moves"]]
                    part["repeats"] = [[swap(r[0]), *r[1:]] for r in part["repeats"]]
                if str(src) in data.get("shifts", {}):
                    data["shifts"][str(dst)] = data["shifts"].pop(str(src))
                data["names"].pop(str(src))
                data["names"][str(dst)] = dst_name
                self.con.execute("UPDATE archive SET data=? WHERE day=?", (json.dumps(data, ensure_ascii=False), row["day"]))
            self.con.execute("UPDATE waiter_aliases SET waiter_id=? WHERE waiter_id=?", (dst, src))
            self.con.execute("INSERT OR REPLACE INTO waiter_aliases SELECT key, ? FROM waiters WHERE id=?", (dst, src))
            self.con.execute("DELETE FROM waiters WHERE id=?", (src,))
        return moved

    def find_waiter(self, text):
        """Поиск по фамилии (или её началу). Возвращает список совпадений; точное совпадение важнее начала.

        Сравнивается и ключ, и фамилия, как её видят менеджеры: у опечаток они расходятся
        («Дарунов Антон» с ключом «дардунов»), и запомненные опечатки."""
        k = names.key(text)
        aliases = {r["key"]: r["waiter_id"] for r in self.con.execute("SELECT key, waiter_id FROM waiter_aliases")}
        rows = self.con.execute("SELECT id, key, name FROM waiters ORDER BY key").fetchall()
        spellings = {r["id"]: {r["key"], names.key(r["name"])} | {a for a, w in aliases.items() if w == r["id"]}
                     for r in rows}
        exact = [r for r in rows if k in spellings[r["id"]]]
        return exact or [r for r in rows if any(s.startswith(k) for s in spellings[r["id"]])]

    def waiter_names(self) -> dict:
        return {r["id"]: r["name"] for r in self.con.execute("SELECT id, name FROM waiters")}

    # --- расписание ------------------------------------------------------
    def replace_shifts(self, days, shifts):
        """shifts: [(day, name, start, end, note, raw)]; дни из days полностью перезаписываются."""
        with self.con:
            for d in days:
                self.con.execute("DELETE FROM shifts WHERE day=?", (d.isoformat(),))
            for d, name, start, end, note, raw in shifts:
                wid = self.waiter_id(name, prefer_name=True)
                self.con.execute(
                    "INSERT OR REPLACE INTO shifts VALUES (?, ?, ?, ?, ?, ?)",
                    (d.isoformat(), wid, start, end, note, raw),
                )

    def shifts_on(self, day: date):
        return self.con.execute(
            "SELECT s.*, w.name FROM shifts s JOIN waiters w ON w.id=s.waiter_id "
            "WHERE s.day=? AND NOT EXISTS (SELECT 1 FROM absences a WHERE a.day=s.day AND a.waiter_id=s.waiter_id) "
            "ORDER BY w.key",
            (day.isoformat(),),
        ).fetchall()

    def remove_shift(self, day: date, waiter_id: int):
        """Человек в этот день не выходит. Запоминается отдельно — обновление расписания
        (из Google или Excel) его обратно не вернёт."""
        with self.con:
            self.con.execute("INSERT OR IGNORE INTO absences VALUES (?, ?)", (day.isoformat(), waiter_id))

    def replace_staff(self, dept, shifts):
        """Расписание подразделения целиком: shifts = [(day, name, start, end, hours)]."""
        with self.con:
            self.con.execute("DELETE FROM staff_shifts WHERE dept=?", (dept,))
            self.con.executemany(
                "INSERT OR REPLACE INTO staff_shifts VALUES (?, ?, ?, ?, ?, ?)",
                [(dept, d.isoformat(), name, start, end, hours) for d, name, start, end, hours in shifts],
            )

    def staff_on(self, dept, day: date):
        return self.con.execute(
            "SELECT * FROM staff_shifts WHERE dept=? AND day=? ORDER BY start, name", (dept, day.isoformat())
        ).fetchall()

    def save_requests(self, monday: date, rows):
        """Строки блока заявок (даты — datetime) -> снимок недели."""
        def enc(v):
            return {"date": v.isoformat()} if isinstance(v, (date, datetime)) else v
        data = json.dumps([[enc(v) for v in r] for r in rows], ensure_ascii=False)
        with self.con:
            self.con.execute("INSERT OR REPLACE INTO requests VALUES (?, ?, datetime('now', 'localtime'))",
                             (monday.isoformat(), data))

    def load_requests(self, monday: date):
        """Снимок заявок недели -> строки (как из листа) или None."""
        row = self.con.execute("SELECT rows FROM requests WHERE monday=?", (monday.isoformat(),)).fetchone()
        if not row:
            return None
        def dec(v):
            return datetime.fromisoformat(v["date"]) if isinstance(v, dict) else v
        return [[dec(v) for v in r] for r in json.loads(row["rows"])]

    def schedule_days(self):
        return [date.fromisoformat(r[0]) for r in self.con.execute("SELECT DISTINCT day FROM shifts ORDER BY day")]

    # --- очередность -----------------------------------------------------
    def set_assignment(self, day: date, waiter_id, kind, label, covers, source, overwrite_bot=True):
        if not overwrite_bot:
            row = self.con.execute(
                "SELECT source FROM assignments WHERE day=? AND waiter_id=? AND kind=?",
                (day.isoformat(), waiter_id, kind),
            ).fetchone()
            if row and row["source"] == "bot":
                return
        self.con.execute(
            "INSERT OR REPLACE INTO assignments VALUES (?, ?, ?, ?, ?, ?)",
            (day.isoformat(), waiter_id, kind, label, json.dumps(sorted(set(covers))), source),
        )

    def replace_day_assignments(self, day: date, kind, rows):
        """Записать утверждённую роспись: rows = [(waiter_id, label, covers)]."""
        with self.con:
            self.con.execute("DELETE FROM assignments WHERE day=? AND kind=?", (day.isoformat(), kind))
            for wid, label, covers in rows:
                self.set_assignment(day, wid, kind, label, covers, "bot")

    def history(self, waiter_id, before: date, limit_days=12):
        """Позиции официанта за последние рабочие дни, сначала самый свежий:
        [(day, [set(covers), …])] — у 12-часовой смены в дне две позиции (с 12:00 и с 16:00).

        Утро и вечер — одни и те же зоны, поэтому считаются вместе. Старые вечерние
        записи «в1–в5» из импорта — другая нумерация, они не учитываются.
        """
        rows = self.con.execute(
            "SELECT day, covers FROM assignments WHERE waiter_id=? AND day<? "
            "AND NOT (kind='evening' AND source='import') ORDER BY day DESC",
            (waiter_id, before.isoformat()),
        ).fetchall()
        days = {}
        for r in rows:
            covers = set(json.loads(r["covers"]))
            if covers:
                days.setdefault(r["day"], []).append(covers)
        return [(date.fromisoformat(d), c) for d, c in list(days.items())[:limit_days]]

    # --- журнал действий -------------------------------------------------
    def add_event(self, action, user_id=None, user_name="", day=None, details=""):
        with self.con:
            self.con.execute(
                "INSERT INTO events(ts, user_id, user_name, action, day, details) "
                "VALUES (datetime('now', 'localtime'), ?, ?, ?, ?, ?)",
                (user_id, user_name or "", action, day.isoformat() if day else None, details or ""),
            )

    def events_between(self, since, until):
        """События в [since, until) — datetime."""
        return self.con.execute(
            "SELECT * FROM events WHERE ts >= ? AND ts < ? ORDER BY ts",
            (since.strftime("%Y-%m-%d %H:%M:%S"), until.strftime("%Y-%m-%d %H:%M:%S")),
        ).fetchall()

    def archive_info(self, day: date):
        """-> (approved_at, approved_by) или None."""
        row = self.con.execute("SELECT approved_at, approved_by FROM archive WHERE day=?", (day.isoformat(),)).fetchone()
        return (row["approved_at"], row["approved_by"]) if row else None

    # --- служебные отметки -----------------------------------------------
    def get_meta(self, key, default=None):
        row = self.con.execute("SELECT value FROM meta WHERE key=?", (key,)).fetchone()
        return row["value"] if row else default

    def set_meta(self, key, value):
        with self.con:
            self.con.execute("INSERT OR REPLACE INTO meta VALUES (?, ?)", (key, str(value)))

    # --- архив росписей -------------------------------------------------
    def save_archive(self, day: date, data: dict, approved_by=""):
        with self.con:
            self.con.execute(  # прежнюю версию — в историю (для отката с сайта)
                "INSERT INTO archive_versions(day, data, approved_at, approved_by, replaced_at) "
                "SELECT day, data, approved_at, approved_by, datetime('now', 'localtime') FROM archive WHERE day=?",
                (day.isoformat(),))
            self.con.execute(
                "INSERT OR REPLACE INTO archive VALUES (?, ?, datetime('now', 'localtime'), ?)",
                (day.isoformat(), json.dumps(data, ensure_ascii=False), approved_by),
            )

    def load_archive(self, day: date):
        """-> (data, approved_at, approved_by) или None."""
        row = self.con.execute("SELECT * FROM archive WHERE day=?", (day.isoformat(),)).fetchone()
        if not row:
            return None
        return json.loads(row["data"]), row["approved_at"], row["approved_by"]

    def archive_versions(self, day: date):
        """Прежние версии дня, свежие первыми: [(id, approved_at, approved_by, replaced_at)]."""
        return self.con.execute(
            "SELECT id, approved_at, approved_by, replaced_at FROM archive_versions WHERE day=? ORDER BY id DESC",
            (day.isoformat(),)).fetchall()

    def archive_version(self, version_id):
        row = self.con.execute("SELECT * FROM archive_versions WHERE id=?", (version_id,)).fetchone()
        return (date.fromisoformat(row["day"]), json.loads(row["data"])) if row else None

    def web_role(self, user_id):
        row = self.con.execute("SELECT role FROM web_roles WHERE user_id=?", (user_id,)).fetchone()
        return row["role"] if row else None

    def set_web_role(self, user_id, role):
        with self.con:
            self.con.execute("INSERT OR REPLACE INTO web_roles VALUES (?, ?)", (user_id, role))

    def last_web_names(self):
        """{user_id: имя} — как человек назвался в Telegram при последнем входе на сайт."""
        rows = self.con.execute("SELECT user_id, name FROM web_sessions ORDER BY expires").fetchall()
        return {r["user_id"]: r["name"] for r in rows}

    def events_page(self, limit=100, before_id=None, actions=None):
        q, args = "SELECT * FROM events WHERE 1=1", []
        if before_id:
            q += " AND id < ?"
            args.append(before_id)
        if actions:
            q += f" AND action IN ({','.join('?' * len(actions))})"
            args += list(actions)
        return self.con.execute(q + " ORDER BY id DESC LIMIT ?", (*args, limit)).fetchall()

    # --- опоздания, заметки ------------------------------------------------
    def add_lateness(self, day: date, waiter_id, kind, at, note="", by=""):
        with self.con:
            self.con.execute(
                "INSERT INTO lateness(day, waiter_id, kind, at, note, by, ts) VALUES (?, ?, ?, ?, ?, ?, datetime('now', 'localtime'))",
                (day.isoformat(), waiter_id, kind, at, note, by))

    def lateness_on(self, day: date):
        return self.con.execute("SELECT * FROM lateness WHERE day=? ORDER BY id", (day.isoformat(),)).fetchall()

    def lateness_of(self, waiter_id, first: date, last: date):
        return self.con.execute("SELECT * FROM lateness WHERE waiter_id=? AND day BETWEEN ? AND ? ORDER BY day",
                                (waiter_id, first.isoformat(), last.isoformat())).fetchall()

    def drop_lateness(self, lid):
        with self.con:
            self.con.execute("DELETE FROM lateness WHERE id=?", (lid,))

    def day_note(self, day: date):
        row = self.con.execute("SELECT text FROM day_notes WHERE day=?", (day.isoformat(),)).fetchone()
        return row["text"] if row else ""

    def set_day_note(self, day: date, text, by=""):
        with self.con:
            if text.strip():
                self.con.execute("INSERT OR REPLACE INTO day_notes VALUES (?, ?, ?, datetime('now', 'localtime'))",
                                 (day.isoformat(), text.strip(), by))
            else:
                self.con.execute("DELETE FROM day_notes WHERE day=?", (day.isoformat(),))

    # --- сайт: сессии ------------------------------------------------------
    def web_session_add(self, token, user_id, name, expires):
        with self.con:
            self.con.execute("DELETE FROM web_sessions WHERE expires < datetime('now', 'localtime')")
            self.con.execute("INSERT INTO web_sessions VALUES (?, ?, ?, ?)", (token, user_id, name, expires))

    def web_session(self, token):
        """-> (user_id, name) или None (нет такой или истекла)."""
        row = self.con.execute("SELECT user_id, name FROM web_sessions WHERE token=? AND expires >= datetime('now', 'localtime')",
                               (token,)).fetchone()
        return (row["user_id"], row["name"]) if row else None

    def invite_create(self, token, user_id, name, expires):
        with self.con:
            self.con.execute("UPDATE web_invites SET revoked=1 WHERE user_id=?", (user_id,))
            self.con.execute("INSERT INTO web_invites VALUES (?, ?, ?, ?, 0)", (token, user_id, name, expires))

    def invite(self, token):
        """-> (user_id, имя, постоянная ли) или None (нет, отменена или истекла)."""
        row = self.con.execute("SELECT user_id, name, expires FROM web_invites WHERE token=? AND revoked=0 "
                               "AND expires >= datetime('now', 'localtime')", (token,)).fetchone()
        return (row["user_id"], row["name"], row["expires"].startswith("2099")) if row else None

    def permalinks(self):
        """{user_id: ключ} — действующие постоянные ссылки."""
        rows = self.con.execute("SELECT user_id, token FROM web_invites WHERE revoked=0 AND expires LIKE '2099%'").fetchall()
        return {r["user_id"]: r["token"] for r in rows}

    def invite_info(self):
        """{user_id: до какого числа действует его ссылка}."""
        rows = self.con.execute("SELECT user_id, expires FROM web_invites WHERE revoked=0 "
                                "AND expires >= datetime('now', 'localtime')").fetchall()
        return {r["user_id"]: r["expires"] for r in rows}

    def invite_revoke(self, user_id):
        with self.con:
            self.con.execute("UPDATE web_invites SET revoked=1 WHERE user_id=?", (user_id,))

    def web_session_drop(self, token):
        with self.con:
            self.con.execute("DELETE FROM web_sessions WHERE token=?", (token,))

    def archive_days(self, limit=10):
        rows = self.con.execute("SELECT day FROM archive ORDER BY day DESC LIMIT ?", (limit,)).fetchall()
        return [date.fromisoformat(r["day"]) for r in rows]

    def day_assignments(self, day: date):
        """Очередность за день (в т. ч. до бота): [(name, kind, label)]."""
        return self.con.execute(
            "SELECT w.name, a.kind, a.label FROM assignments a JOIN waiters w ON w.id=a.waiter_id "
            "WHERE a.day=? ORDER BY w.key, a.kind DESC",
            (day.isoformat(),),
        ).fetchall()

    def all_assignments(self):
        return self.con.execute(
            "SELECT a.*, w.name, w.key FROM assignments a JOIN waiters w ON w.id=a.waiter_id "
            "ORDER BY a.day"
        ).fetchall()
