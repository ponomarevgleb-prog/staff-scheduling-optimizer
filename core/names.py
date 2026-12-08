"""Имена официантов.

В разных файлах одно и то же имя пишут по-разному («Озерцова Оля» /
«Озерцова Ольга», хвостовые пробелы), поэтому людей сопоставляем по фамилии.
"""
import re


def clean(name) -> str:
    return re.sub(r"\s+", " ", str(name)).strip()


def key(name) -> str:
    """Ключ для сопоставления: фамилия в нижнем регистре, ё -> е."""
    return clean(name).lower().replace("ё", "е").split(" ")[0]


def short(name) -> str:
    """«Тихонова Мария» -> «Тихонова М.» — для подписи на схеме."""
    parts = clean(name).split(" ")
    return parts[0] if len(parts) == 1 else f"{parts[0]} {parts[1][0]}."
