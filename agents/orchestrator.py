"""Цикл: скан → отбор → подготовка → очередь.

Оркестратор не знает, откуда берутся заказы и как уходит отклик: ему передают
две функции. Всё, что он делает сам, — это чистые решения: кого брать, за
сколько и с каким сроком. Поэтому цикл проверяется без сети и без браузера.
"""
import math

from core.scoring import evaluate


def rank(projects: list[dict], cfg: dict, limit: int | None = None) -> list[dict]:
    """Оценка и порядок: только работа файлами и только вердикт `apply`."""
    from core.capability import classify

    persona = cfg.get("persona", {})
    policy = cfg.get("policy", {})
    scored = []
    for p in projects:
        cap = classify(p)
        if cap["kind"] != "ai_full":
            continue                       # звонки, монтаж, дизайн — не наше
        res = evaluate(p, persona, policy)
        if res["verdict"] != "apply":
            continue
        scored.append({**p, "score": res["total"], "axes": res["axes"],
                       "reason": res["reason"], "cap": cap})
    scored.sort(key=lambda r: (-r["score"], r.get("offers") or 0))
    return scored[:limit] if limit else scored


def plan_offer(project: dict, cfg: dict) -> dict:
    """Цена, срок и часы для отклика.

    Потолок — верхняя граница заказчика, пол — `policy.min_price_rub`.
    Часы берутся из объёма текста задачи: это оценка трудозатрат, а не гадание
    о бюджете. Срок считается по 6 рабочих часов в день, минимум один день.
    """
    policy = cfg.get("policy", {})
    floor = int(policy.get("min_price_rub", 1500))
    ceiling = int(project.get("price_limit") or project.get("price") or 0)
    hard_max = int(policy.get("max_price_rub", 30000))

    if ceiling <= 0:
        raise ValueError("у заказа нет цены: планировать нечего")

    limit = min(ceiling, hard_max)
    if limit < floor:
        raise ValueError(f"потолок {limit} ₽ ниже пола {floor} ₽")

    desc = (project.get("description") or "")
    size = len(desc)
    hours = 2 if size < 400 else 4 if size < 1200 else 8 if size < 3000 else 16
    days = max(1, math.ceil(hours / 6))

    # Цена: если заказчик даёт вилку, берём верх вилки, но не выше потолка.
    price = min(max(floor, int(project.get("price") or floor)), limit)

    return {"price": price, "days": days, "hours": hours,
            "floor": floor, "ceiling": limit}


def run_once(cfg: dict, scan, prepare, limit: int = 5) -> dict:
    """Один проход цикла.

    `scan()` возвращает список заказов, `prepare(project, plan)` готовит отклик
    и возвращает токен заявки либо None. Оба вызова — внешние границы, поэтому
    в тестах подменяются без сети.
    """
    projects = scan() or []
    chosen = rank(projects, cfg, limit=limit)

    prepared, skipped = [], []
    for project in chosen:
        try:
            plan = plan_offer(project, cfg)
        except ValueError as e:
            skipped.append({"id": project.get("id"), "why": str(e)})
            continue
        try:
            token = prepare(project, plan)
        except Exception as e:                     # внешняя граница, не падаем
            skipped.append({"id": project.get("id"), "why": f"подготовка: {e}"})
            continue
        if token:
            prepared.append({"id": project.get("id"), "token": token, **plan})
        else:
            skipped.append({"id": project.get("id"), "why": "подготовка вернула пусто"})

    return {"scanned": len(projects), "chosen": len(chosen),
            "prepared": prepared, "skipped": skipped}
