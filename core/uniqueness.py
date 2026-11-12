"""Проверка уникальности своих же текстов.

Два одинаковых отклика на разные заказы — самый дешёвый способ спалиться и
самый частый: модель помнит удачную формулировку и повторяет её. Здесь текст
сравнивается с уже отправленным по пересечению пятисловных шинглов.

Интернет-антиплагиат этим не заменяется: там нужен платный сервис и ключ.
Локальная проверка ловит то, что зависит только от нас, — повторы между
собственными откликами и сообщениями.
"""
import re
from pathlib import Path

SHINGLE = 5                 # пять слов подряд: короче — совпадения случайны
DUPLICATE_AT = 0.35         # доля общих шинглов: выше — текст считается повтором

_WORD = re.compile(r"[а-яёa-z0-9]+", re.I)


def shingles(text: str, size: int = SHINGLE) -> set[str]:
    words = _WORD.findall((text or "").lower().replace("ё", "е"))
    if len(words) < size:
        return {" ".join(words)} if words else set()
    return {" ".join(words[i:i + size]) for i in range(len(words) - size + 1)}


def overlap(left: str, right: str, size: int = SHINGLE) -> float:
    """Доля общих шинглов от меньшего набора."""
    a, b = shingles(left, size), shingles(right, size)
    if not a or not b:
        return 0.0
    common = len(a & b)
    return common / min(len(a), len(b))


def check(text: str, corpus: list[str], threshold: float = DUPLICATE_AT,
          size: int = SHINGLE) -> dict:
    """Есть ли у текста близнец среди отправленного.

    Возвращает худшее совпадение и его причину. Пустой корпус — не ошибка:
    первый текст уникален по определению.
    """
    worst, worst_text = 0.0, ""
    for old in corpus or []:
        score = overlap(text, old, size)
        if score > worst:
            worst, worst_text = score, old

    ok = worst < threshold
    return {
        "ok": ok,
        "max_overlap": round(worst, 3),
        "threshold": threshold,
        "matched": worst_text[:120] if not ok else "",
        "problems": [] if ok else [
            f"похоже на уже отправленное на {worst:.0%}: «{worst_text[:60]}…»"
        ],
    }


def load_corpus(offers_dir: str | Path, outbox, exclude=None) -> list[str]:
    """Всё, что уже уходило клиентам: тексты откликов и отправленные сообщения.

    `exclude` — файл, который сейчас готовится. Без него отклик сравнивается
    сам с собой и получает 100 % пересечения.
    """
    texts: list[str] = []
    skip = Path(exclude).resolve() if exclude else None
    folder = Path(offers_dir)
    if folder.is_dir():
        for p in sorted(folder.glob("*.txt")):
            if skip is not None and p.resolve() == skip:
                continue
            try:
                texts.append(p.read_text(encoding="utf-8"))
            except OSError:
                continue
    for rec in getattr(outbox, "items", {}).values():
        if rec.get("status") == "sent":
            texts.append(rec.get("text", ""))
    return [t for t in texts if t.strip()]
