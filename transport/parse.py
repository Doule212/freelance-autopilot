"""Разбор карточек биржи Kwork.

Селекторы и формат текста подтверждены живым дампом 2026-11-23:
    контейнер      div.want-card (модификатор --list)
    заголовок      h1.wants-card__header-title > a
    желаемый бюджет .wants-card__price
    допустимый      .wants-card__description-higher-price
    остальное       текстом: «Покупатель: X», «Размещено проектов на бирже: N»,
                    «Нанято: N%», «Осталось: 1 д. 22 ч.», «Предложений: N»
"""
import re

CARD = "div.want-card"

WANTED = re.compile(r"Желаемый бюджет:\s*до\s*(\d[\d\s\u00a0]*)\s*₽", re.I)
ALLOWED = re.compile(r"Допустимый:\s*до\s*(\d[\d\s\u00a0]*)\s*₽", re.I)
BUYER = re.compile(r"Покупатель:\s*([^\s·]+)")
BUYER_PROJECTS = re.compile(r"Размещено проектов на бирже:\s*(\d+)")
HIRED = re.compile(r"Нанято:\s*(\d+)\s*%")
OFFERS = re.compile(r"Предложений:\s*(\d+)")
TIME_LEFT = re.compile(r"Осталось:\s*([0-9]+\s*д\.?)?\s*([0-9]+\s*ч\.?)?\s*([0-9]+\s*мин\.?)?", re.I)
PROJECT_ID = re.compile(r"/projects?/(\d{3,})")


def _num(raw: str | None) -> int | None:
    if not raw:
        return None
    digits = re.sub(r"\D", "", raw)
    return int(digits) if digits else None


def hours_left(text: str) -> float | None:
    m = TIME_LEFT.search(text)
    if not m:
        return None
    days = _num(m.group(1)) or 0
    hours = _num(m.group(2)) or 0
    mins = _num(m.group(3)) or 0
    total = days * 24 + hours + mins / 60
    return round(total, 2) if total else None


def parse_card(text: str) -> dict:
    """Превращает текст карточки в поля. Отсутствующее — None, не ноль."""
    clean = re.sub(r"\s+", " ", text or "")
    wanted = WANTED.search(clean)
    allowed = ALLOWED.search(clean)
    buyer = BUYER.search(clean)
    bp = BUYER_PROJECTS.search(clean)
    hired = HIRED.search(clean)
    offers = OFFERS.search(clean)

    return {
        "budget_wanted": _num(wanted.group(1)) if wanted else None,
        "budget_allowed": _num(allowed.group(1)) if allowed else None,
        "buyer": buyer.group(1) if buyer else None,
        "buyer_projects": int(bp.group(1)) if bp else None,
        "hired_pct": int(hired.group(1)) if hired else None,
        "offers": int(offers.group(1)) if offers else None,
        "hours_left": hours_left(clean),
    }


def cards(page, limit: int = 60) -> list[dict]:
    """Читает карточки со страницы биржи. Возвращает только то, что есть в DOM."""
    loc = page.locator(CARD)
    total = loc.count()
    out: list[dict] = []
    seen: set[str] = set()

    for i in range(min(total, limit)):
        el = loc.nth(i)
        try:
            text = el.inner_text()
            anchor = el.locator("a[href*='/projects/']").first
            href = ""
            if anchor.count():
                href = anchor.get_attribute("href") or ""
            m = PROJECT_ID.search(href)
            pid = m.group(1) if m else None
            if not pid or pid in seen:
                continue
            seen.add(pid)
            row = {
                "id": pid,
                "title": (anchor.inner_text() or "").strip()[:300],
                "url": href if href.startswith("http") else f"https://kwork.ru{href}",
            }
            row.update(parse_card(text))
            out.append(row)
        except Exception:
            continue
    return out
