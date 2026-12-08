"""Картинка росписи: схема зала + подпись «позиция / фамилия» + список внизу."""
import io
from pathlib import Path

from PIL import Image, ImageDraw, ImageFont

from . import names

FONT_CANDIDATES = [
    "C:/Windows/Fonts/arialbd.ttf",
    "/System/Library/Fonts/Supplemental/Arial Bold.ttf",
    "/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf",
    "/usr/share/fonts/dejavu/DejaVuSans-Bold.ttf",
]
FONT_REGULAR = [
    "C:/Windows/Fonts/arial.ttf",
    "/System/Library/Fonts/Supplemental/Arial.ttf",
    "/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf",
    "/usr/share/fonts/dejavu/DejaVuSans.ttf",
]
ACCENT = (192, 0, 0)
WARN = (230, 120, 0)
WARN_FILL = (255, 228, 190)
INK = (20, 20, 20)


def _font(candidates, size):
    for path in candidates:
        if Path(path).exists():
            return ImageFont.truetype(path, size)
    raise RuntimeError("Не найден шрифт с кириллицей (на Linux: apt install fonts-dejavu-core)")


def render(layout, assign, title, waiter_names, warn_wids=(), footer=()):
    """assign: {label: wid} -> PNG (bytes).

    warn_wids — кого подсветить (повтор позиции); footer — строки под списком:
    [(«Без позиции:», «Чернов Максим»), …].
    """
    base = Image.open(layout.image).convert("RGB")
    w, h = base.size
    f_label = _font(FONT_CANDIDATES, 40)
    f_title = _font(FONT_CANDIDATES, 44)
    f_list = _font(FONT_REGULAR, 32)
    f_list_b = _font(FONT_CANDIDATES, 32)

    ordered = sorted(layout.positions, key=lambda p: p.covers)
    cols = 4
    rows = (len(ordered) + cols - 1) // cols
    header_h, row_h = 80, 48
    extra_h = (row_h * len(footer) + 10) if footer else 0
    canvas = Image.new("RGB", (w, header_h + h + 30 + rows * row_h + extra_h + 20), "white")
    canvas.paste(base, (0, header_h))
    d = ImageDraw.Draw(canvas)
    d.text((24, header_h // 2), title, font=f_title, fill=INK, anchor="lm")

    # на схеме — только номер позиции (фамилии наезжали друг на друга и закрывали столы); фамилии — в списке ниже
    for pos in layout.positions:
        wid = assign.get(pos.label)
        color = WARN if wid in warn_wids else ACCENT
        cx, cy = pos.xy[0], pos.xy[1] + header_h
        bw = d.textlength(pos.label, font=f_label) + 24
        cx = min(max(cx, bw / 2 + 6), w - bw / 2 - 6)  # не вылезать за край схемы
        box = (cx - bw / 2, cy - 28, cx + bw / 2, cy + 28)
        fill = WARN_FILL if wid in warn_wids else "white"
        d.rounded_rectangle(box, radius=10, fill=fill, outline=color, width=6 if wid in warn_wids else 4)
        d.text((cx, cy), pos.label, font=f_label, fill=color, anchor="mm")

    col_w = w // cols
    y0 = header_h + h + 30
    name_dx = max(150, max(d.textlength(p.label, font=f_list_b) for p in ordered) + 30)
    for i, pos in enumerate(ordered):
        r, c = i % rows, i // rows
        x, y = 24 + c * col_w, y0 + r * row_h
        wid = assign.get(pos.label)
        d.text((x, y), pos.label, font=f_list_b, fill=WARN if wid in warn_wids else ACCENT)
        d.text((x + name_dx, y), waiter_names[wid] if wid is not None else "—", font=f_list, fill=INK)

    for i, (label, text) in enumerate(footer):
        y = y0 + rows * row_h + 10 + i * row_h
        d.text((24, y), label, font=f_list_b, fill=WARN)
        d.text((24 + d.textlength(label, font=f_list_b) + 16, y), text, font=f_list, fill=INK)

    buf = io.BytesIO()
    canvas.save(buf, "PNG", optimize=True)
    return buf.getvalue()
