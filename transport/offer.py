"""Форма предложения на проекте.

Разметка подтверждена живым дампом 2026-11-23:
    страница      https://kwork.ru/new_offer?project={id}
    описание      .trumbowyg-editor (contenteditable) + textarea[name=description]
    заголовок     .trumbowyg-editor рядом с textarea[name=name]
    цена          #offer-custom-price, placeholder «500 - 500» (границы проекта)
    срок          vue-select: .vs__dropdown-toggle:has(input[placeholder='Срок выполнения'])
                  варианты: 1-7 дней, 10 дней, 2/3 недели, 1/2 месяца
    отправка      button:has-text('Предложить')

Модуль ничего не решает. Он заполняет и, отдельной функцией, отправляет.
"""
import time

DEADLINE_OPTIONS = ("1 день", "2 дня", "3 дня", "4 дня", "5 дней", "6 дней",
                    "7 дней", "10 дней", "2 недели", "3 недели", "1 месяц", "2 месяца")


def _editor(page, field: str):
    """Редактор trumbowyg, привязанный к textarea с данным name."""
    return page.locator(f".trumbowyg:has(textarea[name={field}]) .trumbowyg-editor").first


def _wait(locator, timeout_ms: int = 15000) -> bool:
    try:
        locator.wait_for(state="visible", timeout=timeout_ms)
        return True
    except Exception:
        return False


def _type_into(page, locator, text: str, delay_ms: int = 22) -> None:
    locator.click()
    time.sleep(0.3)
    page.keyboard.type(text, delay=delay_ms)
    time.sleep(0.4)


def open_form(page, project_id: int | str) -> None:
    page.goto(f"https://kwork.ru/new_offer?project={project_id}",
              wait_until="domcontentloaded", timeout=60_000)
    time.sleep(2.0)


def fill(page, title: str, text: str, price: int, days: int) -> dict:
    """Заполняет форму. Ничего не отправляет. Возвращает прочитанное обратно.

    Поля появляются после гидратации Vue, поэтому каждое ожидается явно.
    Необязательные (заголовок) пропускаются, если их нет.
    """
    desc_editor = _editor(page, "description")
    if not _wait(desc_editor, 20000):
        desc_editor = page.locator(".trumbowyg-editor").first
        if not _wait(desc_editor, 10000):
            raise RuntimeError("редактор описания не появился")

    name_editor = _editor(page, "name")
    if _wait(name_editor, 4000):
        _type_into(page, name_editor, title)

    _type_into(page, desc_editor, text, delay_ms=18)

    price_input = page.locator("#offer-custom-price").first
    if _wait(price_input, 8000):
        price_input.click()
        price_input.fill(str(int(price)))

    toggle = page.locator(
        ".vs__dropdown-toggle:has(input[placeholder='Срок выполнения'])").first
    if toggle.count() and _wait(toggle, 5000):
        toggle.click()
        time.sleep(0.8)
        label = DEADLINE_OPTIONS[min(max(int(days), 1), len(DEADLINE_OPTIONS)) - 1]
        opt = page.locator(".vs__dropdown-option", has_text=label).first
        if opt.count() == 0:
            opt = page.locator(".vs__dropdown-option").first
        if opt.count():
            opt.click()
            time.sleep(0.8)
            page.keyboard.press("Escape")
            time.sleep(0.3)

    return read_back(page)


def read_back(page) -> dict:
    """Что реально лежит в форме после заполнения."""
    desc = page.locator("textarea[name=description]").first
    name = page.locator("textarea[name=name]").first
    price = page.locator("#offer-custom-price").first
    # выбранный срок живёт в отдельном input внутри vs__selected
    chosen = page.locator("input.duration-select__selected-option").first
    return {
        "description_len": len(desc.input_value()) if desc.count() else 0,
        "name_len": len(name.input_value()) if name.count() else 0,
        "price": price.input_value() if price.count() else None,
        "deadline": (chosen.input_value().strip() if chosen.count() else None),
    }


def submit(page) -> bool:
    btn = page.locator("button:has-text('Предложить')").last
    if btn.count() == 0 or btn.is_disabled():
        return False
    btn.click()
    time.sleep(3.0)
    return True


def clear_fields(page) -> dict:
    """Вычищает все редакторы и цену. Черновик остаётся пустым, а не мусорным."""
    wiped = 0
    editors = page.locator(".trumbowyg-editor")
    for i in range(editors.count()):
        el = editors.nth(i)
        if el.is_visible():
            el.click()
            time.sleep(0.15)
            page.keyboard.press("Control+A")
            page.keyboard.press("Delete")
            time.sleep(0.2)
            wiped += 1

    price = page.locator("#offer-custom-price").first
    if price.count() and price.is_visible():
        price.click()
        time.sleep(0.15)
        page.keyboard.press("Control+A")
        page.keyboard.press("Delete")
        wiped += 1

    # сброс выбранного срока, если у селекта есть крестик
    clear_btn = page.locator(".vs__clear").first
    if clear_btn.count() and clear_btn.is_visible():
        clear_btn.click()
        time.sleep(0.5)

    page.keyboard.press("Tab")
    time.sleep(1.5)
    return read_back(page)
