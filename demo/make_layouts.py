"""Вымышленный зал: рисует схемы на 3–12 официантов (data/layouts/*.png) и описание зон (data/layouts.json).

Зал — сетка 4×3 из двенадцати базовых зон. Когда людей меньше, соседние зоны склеиваются: «5/6», «11/12»…
Номера склейки важны для ротации: кто стоял на «5/6», тот был и на 5, и на 6.
"""
import json
from pathlib import Path

from PIL import Image, ImageDraw, ImageFont

ROOT = Path(__file__).resolve().parent.parent
DATA = ROOT / "data"
GRID = [[1, 2, 3, 4], [6, 5, 12, 7], [8, 9, 11, 10]]     # где какая базовая зона
CELL_W, CELL_H, PAD, TOP = 460, 270, 40, 70
CELLS = {n: (c, r) for r, row in enumerate(GRID) for c, n in enumerate(row)}

# пример конфигурации зала: какие зоны склеены, когда на смене N человек
SCHEMES = {
    12: ["1", "2", "3", "4", "5", "6", "7", "8", "9", "10", "11", "12"],
    11: ["1", "2", "3", "4", "5", "6", "7", "8", "9", "10", "11/12"],
    10: ["1", "2", "3", "4", "5/6", "7", "8", "9", "10", "11/12"],
    9: ["1", "2", "3/4", "5/6", "7", "8", "9", "10", "11/12"],
    8: ["1", "2", "3/4", "5/6", "7/12", "8", "9", "10/11"],
    7: ["1", "2", "3/4", "5/6", "7/12", "8/9", "10/11"],
    6: ["1/2", "3/4", "5/6", "7/12", "8/9", "10/11"],
    5: ["1/2", "3/4", "5/6", "8/9", "7/10/11/12"],
    4: ["1/2/5/6", "3/4/7/12", "8/9", "10/11"],
    3: ["1/2/5/6", "3/4/7/12", "8/9/10/11"],
}


def font(size):
    for path in ("C:/Windows/Fonts/arialbd.ttf", "/System/Library/Fonts/Supplemental/Arial Bold.ttf",
                 "/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf"):
        if Path(path).exists():
            return ImageFont.truetype(path, size)
    return ImageFont.load_default(size)


def origin(n):
    c, r = CELLS[n]
    return PAD + c * CELL_W, TOP + r * CELL_H


def draw(labels):
    w, h = 2 * PAD + 4 * CELL_W, TOP + PAD + 3 * CELL_H
    im = Image.new("RGB", (w, h), "#FFFFFF")
    d = ImageDraw.Draw(im)
    d.text((w // 2, TOP // 2), f"Демо-зал · {len(labels)} зон", font=font(34), fill="#44546A", anchor="mm")
    zone_of = {int(n): label for label in labels for n in label.split("/")}
    table = 0
    for n in sorted(CELLS):                                # столы: по пять в базовой зоне, нумерация сквозная
        x, y = origin(n)
        for i, (dx, dy) in enumerate([(70, 195), (175, 195), (285, 195), (390, 195), (390, 75)]):
            table += 1
            box = (x + dx - 38, y + dy - 34, x + dx + 38, y + dy + 34)
            d.ellipse(box, fill="#DCE9F5") if i % 3 == 2 else d.rounded_rectangle(box, 10, fill="#DCE9F5")
            d.text((x + dx, y + dy), str(table), font=font(24), fill="#1F2937", anchor="mm")
    for n, (c, r) in CELLS.items():                        # границы — только между разными зонами
        x, y = origin(n)
        right = GRID[r][c + 1] if c < 3 else None
        below = GRID[r + 1][c] if r < 2 else None
        if right is None or zone_of[right] != zone_of[n]:
            d.line((x + CELL_W, y, x + CELL_W, y + CELL_H), fill="#1F2937", width=5)
        if below is None or zone_of[below] != zone_of[n]:
            d.line((x, y + CELL_H, x + CELL_W, y + CELL_H), fill="#1F2937", width=5)
    d.line((PAD, TOP, PAD, TOP + 3 * CELL_H), fill="#1F2937", width=5)
    d.line((PAD, TOP, PAD + 4 * CELL_W, TOP), fill="#1F2937", width=5)
    positions = {}
    for label in labels:                                   # подпись — в левом верхнем углу первой зоны склейки
        nums = [int(n) for n in label.split("/")]
        x, y = origin(min(nums, key=lambda n: (CELLS[n][1], CELLS[n][0])))
        positions[label] = {"covers": nums, "xy": [x + 175, y + 75]}
    return im, positions


def main():
    (DATA / "layouts").mkdir(parents=True, exist_ok=True)
    out = {}
    for size, labels in sorted(SCHEMES.items()):
        im, positions = draw(labels)
        name = f"demo_{size}.png"
        im.save(DATA / "layouts" / name, optimize=True)
        out[str(size)] = {"image": name, "positions": positions}
    (DATA / "layouts.json").write_text(json.dumps({"morning": out}, ensure_ascii=False, indent=1), "utf-8")
    print(f"Схемы вымышленного зала: {min(SCHEMES)}–{max(SCHEMES)} человек -> data/layouts")


if __name__ == "__main__":
    main()
