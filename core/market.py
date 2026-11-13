"""Цена берётся с рынка, а не из головы.

Правило Сэма (скилл, §12): медиана цен по такому же запросу на самом Kwork,
округлённая до значения, которое форма реально предлагает.

Модуль не знает ни одной цены наизусть. Все числа приходят из
`market_prices.json`, который пишет `search_prices.py` живым прогоном.
Нет замера — нет цены: `choose_price` падает, а не подставляет «примерно».
"""
import json
import statistics
import time
from pathlib import Path

# Границы разумного: ниже 400 на Kwork нет ставки, выше 200000 это уже не
# карточка услуги, а мусор в разметке страницы.
FLOOR_RUB = 400
CEIL_RUB = 200_000
MIN_SAMPLES = 3            # две карточки это не медиана, а совпадение
MAX_AGE_DAYS = 14          # замер старше двух недель перестаёт быть рынком


def median_price(prices) -> int | None:
    """Медиана живых цен. Меньше трёх карточек — замера нет."""
    vals = []
    for p in prices or []:
        try:
            v = int(p)
        except (TypeError, ValueError):
            continue
        if FLOOR_RUB <= v <= CEIL_RUB:
            vals.append(v)
    if len(vals) < MIN_SAMPLES:
        return None
    return int(statistics.median(sorted(vals)))


def measurement(prices) -> dict | None:
    """Запись для market_prices.json: ряд, медиана, время замера."""
    med = median_price(prices)
    if med is None:
        return None
    return {"median": med, "samples": len(prices or []),
            "measured_at": int(time.time())}


def load_measurements(path: str | Path) -> dict:
    p = Path(path)
    if not p.exists():
        return {}
    try:
        return json.loads(p.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return {}


def save_measurements(path: str | Path, data: dict) -> None:
    Path(path).write_text(json.dumps(data, ensure_ascii=False, indent=2, sort_keys=True),
                          encoding="utf-8")


def choose_price(measurements: dict, query: str, options,
                 max_age_days: int = MAX_AGE_DAYS, now: float | None = None) -> int:
    """Медиана рынка → ближайшая цена из селекта формы.

    Падает, если замера нет, он старый или форма не отдала ни одной цены:
    подставить число «по памяти» здесь значит соврать заказчику.
    """
    from core.platform import snap_to_options

    rec = (measurements or {}).get(query)
    if not rec or not rec.get("median"):
        raise KeyError(f"нет замера рынка по запросу {query!r}: сначала search_prices.py")

    age_days = ((now or time.time()) - float(rec.get("measured_at", 0))) / 86400
    if age_days > max_age_days:
        raise ValueError(
            f"замер по {query!r} старше {max_age_days} дн ({age_days:.1f}): нужен новый")

    return snap_to_options(int(rec["median"]), options)
