"""Имитация темпа живого человека.

Модуль отвечает только на два вопроса:
    когда отвечать  (schedule)
    как отправлять  (split_messages, typing delay)

Он не решает, что писать. Решение принимается выше, отправка идёт через outbox.

Факты из брифа Сэма (SKILL.md, разделы 5.1-5.4):
    лёгкий вопрос      — не более 60 секунд
    сложный вопрос     — от 4 до 7 минут
    приветствие        — в начале диалога, повторно только после 5 часов тишины
    дробление          — примерно в 35 процентах случаев
    опечатки           — редко
    тишина между клиентами — 3-15 минут
    первый ответ за день дольше (утренняя разминка)
"""
import random
import time
from datetime import datetime, timedelta

HOUR = 3600.0

# Вопросы, после которых ответ считается сложным: цена, срок, объём, правки.
COMPLEX_MARKERS = (
    "цена", "стоимость", "бюджет", "сколько", "скидк", "дешевл",
    "срок", "дедлайн", "когда", "успее", "объём", "объем",
    "правк", "доработ", "тз", "техзадан", "созвон", "обсудить",
)


def classify(text: str, simple_max_chars: int = 200) -> str:
    """simple или complex. Правило: коротко и без вопросов о деньгах и сроках."""
    body = (text or "").strip().lower()
    if any(m in body for m in COMPLEX_MARKERS):
        return "complex"
    return "simple" if len(body) <= simple_max_chars else "complex"


def reply_delay(cfg: dict, text: str, rng: random.Random | None = None) -> float:
    """Задержка ответа в секундах. Два режима вместо одного шума."""
    r = rng or random
    kind = classify(text)
    lo, hi = cfg["human"]["simple_latency_sec"] if kind == "simple" \
        else cfg["human"]["complex_latency_sec"]
    base = r.uniform(float(lo), float(hi))
    # разброс внутри границ, за пределы не выходим: бриф задаёт жёсткие рамки
    return round(min(float(hi), max(float(lo), base * r.uniform(0.96, 1.04))), 1)


def needs_greeting(last_message_ts: float | None, cfg: dict,
                   now: float | None = None) -> bool:
    """Приветствие в начале диалога и после паузы больше пяти часов."""
    now = now if now is not None else time.time()
    if not last_message_ts:
        return True
    return (now - last_message_ts) > float(cfg["human"]["greeting_reset_hours"]) * HOUR


def split_messages(text: str, cfg: dict, rng: random.Random | None = None) -> list[str]:
    """Дробление на 2-3 сообщения с заданной вероятностью."""
    r = rng or random
    body = (text or "").strip()
    if not body:
        return []
    if r.random() > float(cfg["human"]["chunk_probability"]):
        return [body]

    paragraphs = [p.strip() for p in body.split("\n") if p.strip()]
    if len(paragraphs) >= 2:
        return paragraphs[:3]

    sentences = [s.strip() for s in body.replace("!", ".").replace("?", ".").split(".")
                 if s.strip()]
    if len(sentences) >= 4:
        cut = r.randint(1, len(sentences) - 1)
        return [".".join(sentences[:cut]) + ".", ".".join(sentences[cut:]) + "."]
    return [body]


def global_gap(cfg: dict, rng: random.Random | None = None) -> float:
    """Пауза между разными клиентами."""
    r = rng or random
    lo, hi = cfg["human"]["global_gap"]
    return round(r.uniform(float(lo), float(hi)), 1)


def morning_warmup(cfg: dict, rng: random.Random | None = None) -> float:
    """Первый ответ за день дольше."""
    r = rng or random
    lo, hi = cfg["human"]["morning_warmup"]
    return round(r.uniform(float(lo), float(hi)), 1)


def in_hours(cfg: dict, ts: float | None = None) -> bool:
    lo, hi = cfg["pacing"]["active_hours"]
    hour = datetime.fromtimestamp(ts or time.time()).hour
    return lo <= hour < hi


def next_active(cfg: dict, ts: float | None = None,
                rng: random.Random | None = None) -> float:
    """Ближайший рабочий момент, если сейчас ночь или выходной."""
    r = rng or random
    now_dt = datetime.fromtimestamp(ts or time.time())
    lo, hi = cfg["pacing"]["active_hours"]
    days = set(cfg["pacing"].get("active_days", [1, 2, 3, 4, 5]))

    if now_dt.isoweekday() in days and lo <= now_dt.hour < hi:
        return now_dt.timestamp()

    target = now_dt
    for _ in range(8):
        if target.isoweekday() not in days:
            target = (target + timedelta(days=1)).replace(hour=lo, minute=0, second=0)
            continue
        target = target.replace(hour=lo, minute=r.randint(2, 55), second=r.randint(0, 59))
        if target > now_dt:
            return target.timestamp()
        target = (target + timedelta(days=1)).replace(hour=lo, minute=0, second=0)
    return target.timestamp()


def schedule(cfg: dict, text: str, last_message_ts: float | None = None,
             now: float | None = None, warmup: bool = False,
             rng: random.Random | None = None) -> dict:
    """Полный расчёт: когда отправить и на сколько частей разбить."""
    r = rng or random
    now = now if now is not None else time.time()
    delay = reply_delay(cfg, text, r)
    if warmup:
        delay += morning_warmup(cfg, r)

    due = now + delay
    if not in_hours(cfg, due):
        due = next_active(cfg, due, r) + r.uniform(20 * 60, 40 * 60)

    return {
        "kind": classify(text),
        "due_at": round(due, 1),
        "delay_sec": round(due - now, 1),
        "chunks": split_messages(text, cfg, r),
        "greeting": needs_greeting(last_message_ts, cfg, now),
    }
