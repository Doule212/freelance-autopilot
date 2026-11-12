"""Пятиосевая оценка заказа, 0-100, детерминированная.

Идея из zcrossoverz/upwork-mcp (analyze_job: niche fit, client quality,
budget, competition, clarity), но без LLM в арифметике: LLM только
заполняет нечисловые поля, счёт считается кодом и воспроизводим.

Вход — словарь проекта с api.kwork.ru: id, title, description, price,
offers, user_projects_count, time_left, category_id.
"""
from __future__ import annotations

import re

WEIGHTS = {
    "fit": 0.30,
    "client": 0.20,
    "budget": 0.25,
    "competition": 0.15,
    "clarity": 0.10,
}

CLARITY_MARKERS = (
    "нужно", "требован", "срок", "бюджет", "пример", "тз", "описан",
    "ссылк", "макет", "функци", "интеграц", "API", "сайт", "бот",
)


def _norm(text: str) -> str:
    return (text or "").lower().replace("ё", "е")


def _stem(word: str, size: int = 5) -> str:
    """Грубый русский стем: первые символы слова без окончания.

    Русская морфология иначе режет попадания: «статья» и «статьи» для
    сравнения по подстроке это два разных слова, а «произведение» и
    «произведения» вообще не совпадут с навыком в именительном падеже.
    """
    w = _norm(word).strip()
    return w[:size] if len(w) > size else w



def score_competition(offers: int | None) -> int:
    if offers is None:
        return 50
    if offers <= 0:
        return 100
    if offers <= 3:
        return 82
    if offers <= 10:
        return 58
    if offers <= 20:
        return 34
    return 14


def client_projects(project: dict) -> int | None:
    """Число проектов заказчика в одном месте для всех вызывающих.

    `project_row` отдаёт `buyer_projects`, `evaluate` исторически читал
    `user_projects_count`. Из-за расхождения заказчик с 0 и с 50 проектами
    получал одинаковые 40 баллов. Ноль — известное число, None — нет данных.
    """
    for key in ("user_projects_count", "buyer_projects"):
        if key in project and project[key] is not None:
            return int(project[key])
    return None


def score_client(projects_count: int | None, has_reviews: bool = False) -> int:
    if projects_count is None:
        return 40
    if projects_count == 0:
        return 30
    if projects_count <= 3:
        return 55
    if projects_count <= 10:
        return 75
    return 92 if has_reviews else 85


def score_budget(price_rub: int | None, floor_rub: int, hours: int, hourly_rub: int) -> int:
    if not price_rub or price_rub <= 0:
        return 20
    if price_rub < floor_rub:
        return 5
    fair = max(floor_rub, hours * hourly_rub)
    ratio = price_rub / fair
    if ratio >= 1.6:
        return 100
    if ratio >= 1.15:
        return 88
    if ratio >= 0.95:
        return 70
    if ratio >= 0.75:
        return 45
    return 20


def score_skill_fit(text: str, skills: list[str]) -> int:
    """Насколько заказ похож на мой профиль.

    Считаем по числу совпавших навыков, а не по их доле. Доля наказывала
    за широкий профиль: добавил навык - и все прежние заказы просели.
    Одно попадание уже значит «это моя тема», три - почти наверняка.
    """
    blob = _norm(text)
    if not skills:
        return 0
    hits = sum(1 for s in skills if _stem(s) and _stem(s) in blob)
    if hits == 0:
        return 8
    if hits == 1:
        return 55
    if hits == 2:
        return 75
    if hits <= 4:
        return 90
    return 100


def score_clarity(description: str) -> int:
    text = description or ""
    if len(text) < 80:
        return 20
    base = 40 if len(text) < 400 else 60 if len(text) < 1200 else 70
    hits = sum(1 for m in CLARITY_MARKERS if m.lower() in _norm(text))
    return min(100, base + hits * 6)


def evaluate(project: dict, persona: dict, policy: dict, est_hours: int = 4) -> dict:
    """Возвращает балл, разбивку по осям и вердикт.

    Если навыки в профиле не заполнены, ось fit исключается, а веса
    остальных нормируются заново — иначе пустой профиль обнулял бы всё.

    Пока у аккаунта нет отзывов, планка по часам ниже: первые заказы
    берутся за отзыв, а не за ставку. Порог и понижение лежат в policy,
    чтобы это было решением, а не подгонкой под конкретный заказ.
    """
    title = project.get("title", "")
    desc = project.get("description", "")
    text = f"{title}\n{desc}"

    hourly = int(policy.get("hourly_rub", 1500))
    reviews = int(persona.get("reviews_count", 0) or 0)
    if reviews < int(policy.get("new_account_reviews", 0)):
        hourly = int(policy.get("hourly_rub_new", hourly))

    hours = int(project.get("est_hours") or est_hours)

    axes = {
        "fit": score_skill_fit(text, persona.get("skills", [])),
        "client": score_client(client_projects(project)),
        "budget": score_budget(project.get("price"),
                               int(policy.get("min_price_rub", 0)),
                               hours,
                               hourly),
        "competition": score_competition(project.get("offers")),
        "clarity": score_clarity(desc),
    }

    weights = dict(WEIGHTS)
    if not persona.get("skills"):
        weights.pop("fit")
        norm = sum(weights.values())
        weights = {k: v / norm for k, v in weights.items()}

    total = round(sum(axes[k] * weights[k] for k in weights), 1)

    if axes["budget"] <= 5:
        verdict, reason = "skip", "бюджет ниже пола"
    elif axes["competition"] < 20:
        verdict, reason = "skip", "слишком много откликов"
    elif total >= 60:
        verdict, reason = "apply", "годный заказ"
    elif total >= 45:
        verdict, reason = "caution", "спорный, отклик с оговоркой"
    else:
        verdict, reason = "skip", "низкий балл"

    return {"total": total, "axes": axes, "verdict": verdict, "reason": reason}
