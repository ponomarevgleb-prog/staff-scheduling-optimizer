"""Схемы зала из data/layouts.json (создаётся tools/extract_layouts.py)."""
import json
from dataclasses import dataclass
from pathlib import Path

DATA = Path(__file__).resolve().parent.parent / "data"


@dataclass(frozen=True)
class Position:
    label: str      # «3/4»
    covers: tuple   # (3, 4) — номера позиций схемы на 12
    xy: tuple       # центр подписи на картинке, px


@dataclass(frozen=True)
class Layout:
    kind: str       # morning | evening
    size: int       # на сколько человек
    image: Path
    positions: tuple

    def by_label(self):
        return {p.label: p for p in self.positions}

    def to_dict(self):
        """Снимок схемы для архива (картинка — по имени файла с отпечатком)."""
        return {
            "size": self.size,
            "image": self.image.name,
            "positions": [[p.label, list(p.covers), list(p.xy)] for p in self.positions],
        }

    @classmethod
    def from_dict(cls, d, kind="morning"):
        image = DATA / "layouts" / d["image"]
        if not image.exists():  # картинку удалили — берём текущую схему того же размера
            current = load(kind).get(d["size"])
            image = current.image if current else image
        positions = tuple(Position(l, tuple(c), tuple(xy)) for l, c, xy in d["positions"])
        return cls(kind, d["size"], image, positions)


HISTORY_MAX = 13  # в истории мог встречаться номер 13 (прежняя схема) — он остаётся законным


def max_position(kind="morning", default=12):
    """Самый большой номер позиции: по нынешним схемам, но не меньше того, что бывал в истории."""
    try:
        return max(HISTORY_MAX, *(n for lay in load(kind).values() for p in lay.positions for n in p.covers))
    except (OSError, ValueError):
        return max(default, HISTORY_MAX)


CUSTOM = "layouts_custom.json"  # правки схем с сайта: только на сервере, поверх layouts.json из Excel


def load(kind="morning"):
    """-> {размер: Layout}. Схемы из Excel (layouts.json) + правки с сайта (layouts_custom.json) поверх."""
    raw = json.loads((DATA / "layouts.json").read_text("utf-8")).get(kind, {})
    custom = DATA / CUSTOM
    if custom.exists():
        raw = {**raw, **json.loads(custom.read_text("utf-8")).get(kind, {})}
    result = {}
    for size, item in raw.items():
        positions = tuple(
            Position(label, tuple(p["covers"]), tuple(p["xy"])) for label, p in item["positions"].items()
        )
        result[int(size)] = Layout(kind, int(size), DATA / "layouts" / item["image"], positions)
    return result
