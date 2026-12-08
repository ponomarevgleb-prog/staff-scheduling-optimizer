"""Google Таблицы: чтение расписания и очередности, ведение рабочей таблицы бота.

Доступ — через служебный аккаунт (ключ google-key.json в корне проекта, в репозиторий не входит).
Оригиналы бот только читает; пишет — в свою рабочую таблицу.
Адреса таблиц — в настройках (.env):
    GS_SCHEDULE=<id или ссылка на «Расписание официантов»>
    GS_ROTATION=<id или ссылка на «Очередность росписи позиций»>
    GS_WORK=<id или ссылка на «Роспись-бот»>
"""
import os
import re
from datetime import date, datetime, timedelta
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
KEY = ROOT / "google-key.json"
EPOCH = date(1899, 12, 30)  # нулевой день дат Google/Excel

_client = None


def sheet_id(value):
    """Ссылка или id -> id таблицы."""
    m = re.search(r"/d/([A-Za-z0-9_-]+)", value or "")
    return m.group(1) if m else (value or "").strip()


def configured():
    return KEY.exists() and bool(os.environ.get("GS_SCHEDULE") or os.environ.get("GS_ROTATION"))


def client():
    global _client
    if _client is None:
        import gspread

        _client = gspread.service_account(filename=str(KEY))
    return _client


def serial_to_date(v):
    """46293 -> 2026-09-28 (Google хранит даты числом дней)."""
    if isinstance(v, (int, float)) and 30000 < v < 80000:
        return EPOCH + timedelta(days=int(v))
    return None


def read(sheet, title=None):
    """-> (raw, shown, worksheet): сырые значения (даты — числа) и как они видны в таблице."""
    sh = client().open_by_key(sheet_id(sheet))
    ws = sh.worksheet(title) if title else sh.get_worksheet(0)
    raw = ws.get_all_values(value_render_option="UNFORMATTED_VALUE", date_time_render_option="SERIAL_NUMBER")
    shown = ws.get_all_values(value_render_option="FORMATTED_VALUE")
    return raw, shown, ws


def schedule_rows(sheet, title="Расписание"):
    """Лист как строки для разбора: даты — datetime, остальное — текст как видно в таблице."""
    raw, shown, _ = read(sheet, title)
    rows = []
    for r_raw, r_shown in zip(raw, shown):
        row = []
        for x, y in zip(r_raw, r_shown):
            d = serial_to_date(x) if isinstance(x, (int, float)) else None
            row.append(datetime(d.year, d.month, d.day) if d else (y if y != "" else None))
        rows.append(row)
    return rows


def rotation_rows(sheet):
    """Лист очередности как строки для rotation_import.

    В строке дат берутся сами даты; в ячейках позиций — текст как видно в таблице:
    «11/12» остаётся «11/12», а не превращается в дату.
    """
    raw, shown, _ = read(sheet)
    rows = []
    header_done = False
    for r_raw, r_shown in zip(raw, shown):
        dates = [serial_to_date(x) for x in r_raw[1:]]
        if not header_done and sum(d is not None for d in dates) >= 5:
            header_done = True
            rows.append([r_shown[0] if r_shown else None]
                        + [datetime(d.year, d.month, d.day) if d else None for d in dates])
            continue
        rows.append([y if y != "" else None for y in r_shown])
    return rows


def copy_sheet_values(src, title, work, dst_title):
    """Скопировать лист оригинала (значения как видны) в рабочую таблицу."""
    _, shown, _ = read(src, title)
    ws = ensure_tab(work, dst_title, max(len(shown), 1), max((len(r) for r in shown), default=1))
    ws.clear()
    if shown:
        ws.update(shown, "A1", value_input_option="RAW")


def copy_tab(src, src_title, work, dst_title, index=None):
    """Скопировать лист оригинала в рабочую таблицу ЦЕЛИКОМ — со всем оформлением
    (цвета, шрифты, объединения, ширины, проверки данных). Старая копия заменяется.
    -> новый лист рабочей таблицы."""
    src_sh = client().open_by_key(sheet_id(src))
    src_ws = src_sh.worksheet(src_title) if src_title else src_sh.get_worksheet(0)
    res = src_ws.copy_to(sheet_id(work))
    dst = client().open_by_key(sheet_id(work))
    for w in dst.worksheets():
        if w.title == dst_title and w.id != res["sheetId"]:
            dst.del_worksheet(w)
    new = dst.get_worksheet_by_id(res["sheetId"])
    new.update_title(dst_title)
    if index is not None:
        new.update_index(index)
    return new


WEEKDAYS_FULL = ["Понедельник", "Вторник", "Среда", "Четверг", "Пятница", "Суббота", "Воскресенье"]


def write_rotation_like_source(src, work, title, days, people_rows, notes, index=0):
    """Очередность бота в оформлении исходной таблицы очередности.

    Раскладка как в оригинале: строка 1 — дни недели, строка 2 — пусто,
    строка 3 — «Официанты» и даты, дальше — фамилии и позиции.
    people_rows — [[имя, текст за день 1, …]]; notes — {(i человека, j дня) с 0: текст по часам}.
    """
    ws = copy_tab(src, None, work, title, index)
    sh = ws.spreadsheet
    ncols = 1 + len(days)
    nrows = 3 + len(people_rows)
    requests = [
        # убрать значения и примечания оригинала, оформление оставить
        {"updateCells": {"range": {"sheetId": ws.id}, "fields": "userEnteredValue,note"}},
    ]
    if ws.col_count < ncols:  # дней больше, чем столбцов в шаблоне: добавить и оформить как последний
        last = ws.col_count
        requests += [
            {"appendDimension": {"sheetId": ws.id, "dimension": "COLUMNS", "length": ncols - last}},
            {"copyPaste": {
                "source": {"sheetId": ws.id, "startColumnIndex": last - 1, "endColumnIndex": last},
                "destination": {"sheetId": ws.id, "startColumnIndex": last, "endColumnIndex": ncols},
                "pasteType": "PASTE_FORMAT"}},
        ]
    elif ws.col_count > ncols:  # лишние пустые столбцы шаблона убрать
        requests.append({"deleteDimension": {"range": {
            "sheetId": ws.id, "dimension": "COLUMNS", "startIndex": ncols, "endIndex": ws.col_count}}})
    if ws.row_count < nrows + 5:
        last = ws.row_count
        requests += [
            {"appendDimension": {"sheetId": ws.id, "dimension": "ROWS", "length": nrows + 5 - last}},
            {"copyPaste": {
                "source": {"sheetId": ws.id, "startRowIndex": last - 1, "endRowIndex": last},
                "destination": {"sheetId": ws.id, "startRowIndex": last, "endRowIndex": nrows + 5},
                "pasteType": "PASTE_FORMAT"}},
        ]
    sh.batch_update({"requests": requests})

    data = [
        [""] + [WEEKDAYS_FULL[d.weekday()] for d in days],
        [""] * ncols,
        ["Официанты"] + [f"{d:%d.%m}" for d in days],
        *people_rows,
    ]
    ws.update(data, "A1", value_input_option="RAW")  # текст: «3/4» не станет датой

    widths = {}
    for j in range(1, ncols):  # длинный текст при 18 pt — столбец пошире, чтобы читалось
        longest = max((len(r[j]) for r in people_rows if j < len(r)), default=0)
        px = 60 + longest * 12
        if px > 200:  # уже, чем в оригинале, не делаем — только шире, если текст не влезает
            widths[j] = min(460, px)
    requests = []
    for j, px in widths.items():
        requests.append({"updateDimensionProperties": {
            "range": {"sheetId": ws.id, "dimension": "COLUMNS", "startIndex": j, "endIndex": j + 1},
            "properties": {"pixelSize": px}, "fields": "pixelSize"}})
    for (i, j), text in notes.items():
        requests.append({"updateCells": {
            "range": {"sheetId": ws.id, "startRowIndex": 3 + i, "endRowIndex": 4 + i,
                      "startColumnIndex": 1 + j, "endColumnIndex": 2 + j},
            "rows": [{"values": [{"note": text}]}], "fields": "note"}})
    if requests:
        sh.batch_update({"requests": requests})
    return ws


def _rgb(hex_color):
    h = hex_color.lstrip("#")
    return {k: int(h[i:i + 2], 16) / 255 for k, i in (("red", 0), ("green", 2), ("blue", 4))}


# цвета и шрифт листа «Расписание» (сняты с оригинала)
SCHED_FONT = "Times New Roman"
PEACH, GREY, TITLE_ORANGE, LABEL_RED = "#fce5cd", "#cccccc", "#f6b26b", "#ea9999"
MISSED, SHORT = "#f9cb9c", "#f4cccc"


def write_schedule_draft(work, title, t, index=0):
    """Черновик расписания в оформлении недельного блока «Расписания»:
    плашка «ОФИЦИАНТЫ» (оранжевая), метка блока слева (как «В РАБОТЕ»),
    дни/даты/фамилии — светло-оранжевые жирные, смены по центру, выходные — серые,
    Times New Roman 12, сплошные границы. Плюс столбец «Комментарии» и «людей в зале» внизу.
    t — результат planner.plan_table."""
    import gspread

    sh = client().open_by_key(sheet_id(work))
    try:
        sh.del_worksheet(sh.worksheet(title))
    except gspread.exceptions.WorksheetNotFound:
        pass
    n = len(t["people"])
    first = 4                      # первая строка с людьми (0-based)
    cov0 = first + n + 1           # шапка блока «людей в зале»
    legend_row = cov0 + 1 + len(t["coverage"]) + 1
    nrows, ncols = legend_row + 2, 9
    ws = sh.add_worksheet(title, rows=nrows, cols=ncols)
    ws.update_index(index)

    grid = [[""] * ncols for _ in range(nrows)]
    grid[0][1] = t["title"]
    grid[0][8] = t["made"]
    grid[2][0] = "ЧЕРНОВИК"
    grid[2][1:8] = ["ПН", "ВТ", "СР", "ЧТ", "ПТ", "СБ", "ВС"]
    grid[2][8] = "Комментарии"
    grid[3][1:8] = t["dates"]
    for i, (name, cells, comment, _) in enumerate(t["people"]):
        grid[first + i][0] = name
        grid[first + i][1:8] = cells
        grid[first + i][8] = comment
    grid[cov0][0] = "Людей в зале"
    grid[cov0][1:8] = ["ПН", "ВТ", "СР", "ЧТ", "ПТ", "СБ", "ВС"]
    grid[cov0][8] = "факт / обычно (как в прошлые недели)"
    for i, (label, cells, _) in enumerate(t["coverage"]):
        grid[cov0 + 1 + i][0] = label
        grid[cov0 + 1 + i][1:8] = cells
    grid[legend_row][0] = t["legend"]
    ws.update(grid, "A1", value_input_option="RAW")

    def rng(r0, r1, c0, c1):
        return {"sheetId": ws.id, "startRowIndex": r0, "endRowIndex": r1, "startColumnIndex": c0, "endColumnIndex": c1}

    def fmt(r0, r1, c0, c1, bg=None, bold=False, size=12, color=None, align="CENTER", wrap=False):
        f = {"horizontalAlignment": align, "verticalAlignment": "MIDDLE",
             "textFormat": {"fontFamily": SCHED_FONT, "fontSize": size, "bold": bold}}
        if bg:
            f["backgroundColor"] = _rgb(bg)
        if color:
            f["textFormat"]["foregroundColor"] = _rgb(color)
        if wrap:
            f["wrapStrategy"] = "WRAP"
        return {"repeatCell": {"range": rng(r0, r1, c0, c1), "cell": {"userEnteredFormat": f},
                               "fields": "userEnteredFormat(horizontalAlignment,verticalAlignment,textFormat,"
                                         "backgroundColor,wrapStrategy)"}}

    solid = {"style": "SOLID", "color": _rgb("#000000")}

    def borders(r0, r1, c0, c1):
        return {"updateBorders": {"range": rng(r0, r1, c0, c1), "top": solid, "bottom": solid, "left": solid,
                                  "right": solid, "innerHorizontal": solid, "innerVertical": solid}}

    def merge(r0, r1, c0, c1):
        return {"mergeCells": {"range": rng(r0, r1, c0, c1), "mergeType": "MERGE_ALL"}}

    req = [
        fmt(0, nrows, 0, ncols, size=10, align="LEFT"),
        # плашка «ОФИЦИАНТЫ»
        merge(0, 2, 1, 8), fmt(0, 2, 1, 8, bg=TITLE_ORANGE, bold=True, size=13),
        fmt(0, 2, 8, 9, size=10, align="LEFT", color="#666666"),
        # метка блока и шапка
        merge(2, 4, 0, 1), fmt(2, 4, 0, 1, bg=LABEL_RED, bold=True, size=10, color="#ffffff"),
        fmt(2, 4, 1, 8, bg=PEACH, bold=True), merge(2, 4, 8, 9), fmt(2, 4, 8, 9, bg=PEACH, bold=True),
        # люди
        fmt(first, first + n, 0, 1, bg=PEACH, bold=True),
        fmt(first, first + n, 1, 8, bg="#ffffff"),
        fmt(first, first + n, 8, 9, bg="#ffffff", size=10, align="LEFT", wrap=True),
        borders(2, first + n, 0, ncols),
        # людей в зале
        fmt(cov0, cov0 + 1, 0, ncols, bg=PEACH, bold=True),
        fmt(cov0 + 1, cov0 + 1 + len(t["coverage"]), 0, 1, bg=PEACH, bold=True),
        fmt(cov0 + 1, cov0 + 1 + len(t["coverage"]), 1, 8, bg="#ffffff"),
        borders(cov0, cov0 + 1 + len(t["coverage"]), 0, 8),
        # пояснение — без объединения (иначе нельзя закрепить 1-й столбец), текст растекается вправо
        fmt(legend_row, legend_row + 1, 0, ncols, size=10, align="LEFT"),
        {"updateSheetProperties": {"properties": {"sheetId": ws.id, "gridProperties": {"frozenColumnCount": 1}},
                                   "fields": "gridProperties.frozenColumnCount"}},
    ]
    for i, (_, _, _, marks) in enumerate(t["people"]):
        for d, kind in marks.items():
            color = MISSED if kind == "missed" else GREY
            req.append(fmt(first + i, first + i + 1, 1 + d, 2 + d, bg=color))
    for i, (_, _, marks) in enumerate(t["coverage"]):
        for d in marks:
            req.append(fmt(cov0 + 1 + i, cov0 + 2 + i, 1 + d, 2 + d, bg=SHORT))
    widths = {0: 213, **{c: 130 for c in range(1, 8)}, 8: 560}
    for c, px in widths.items():
        req.append({"updateDimensionProperties": {
            "range": {"sheetId": ws.id, "dimension": "COLUMNS", "startIndex": c, "endIndex": c + 1},
            "properties": {"pixelSize": px}, "fields": "pixelSize"}})
    sh.batch_update({"requests": req})
    return ws


def ensure_tab(work, title, rows=100, cols=26):
    """Лист рабочей таблицы (создаётся при первом обращении, при нехватке места — расширяется)."""
    import gspread

    sh = client().open_by_key(sheet_id(work))
    try:
        ws = sh.worksheet(title)
    except gspread.exceptions.WorksheetNotFound:
        ws = sh.add_worksheet(title, rows=max(rows, 10), cols=max(cols, 5))
        return ws
    if ws.row_count < rows or ws.col_count < cols:
        ws.resize(rows=max(ws.row_count, rows), cols=max(ws.col_count, cols))
    return ws


def write_table(work, title, header, rows, notes=None, widths=None):
    """Записать таблицу целиком (текстом — чтобы «3/4» не стало датой) + примечания к ячейкам.

    notes — {(строка, столбец) с 0: текст}; widths — {столбец: px}.
    """
    from gspread.utils import rowcol_to_a1

    data = [header] + rows
    ws = ensure_tab(work, title, len(data) + 5, max(len(header), 2))
    ws.clear()
    ws.update(data, "A1", value_input_option="RAW")
    sh = ws.spreadsheet
    requests = [
        {"updateSheetProperties": {
            "properties": {"sheetId": ws.id, "gridProperties": {"frozenRowCount": 1, "frozenColumnCount": 1}},
            "fields": "gridProperties.frozenRowCount,gridProperties.frozenColumnCount",
        }},
        {"repeatCell": {
            "range": {"sheetId": ws.id, "startRowIndex": 0, "endRowIndex": 1},
            "cell": {"userEnteredFormat": {"textFormat": {"bold": True}, "horizontalAlignment": "CENTER"}},
            "fields": "userEnteredFormat(textFormat,horizontalAlignment)",
        }},
        # старые примечания стираем, новые ставим ниже
        {"updateCells": {"range": {"sheetId": ws.id}, "fields": "note"}},
    ]
    for col, px in (widths or {}).items():
        requests.append({"updateDimensionProperties": {
            "range": {"sheetId": ws.id, "dimension": "COLUMNS", "startIndex": col, "endIndex": col + 1},
            "properties": {"pixelSize": px}, "fields": "pixelSize",
        }})
    for (r, c), text in (notes or {}).items():
        requests.append({"updateCells": {
            "range": {"sheetId": ws.id, "startRowIndex": r, "endRowIndex": r + 1,
                      "startColumnIndex": c, "endColumnIndex": c + 1},
            "rows": [{"values": [{"note": text}]}], "fields": "note",
        }})
    sh.batch_update({"requests": requests})
    return rowcol_to_a1(len(data), len(header))
