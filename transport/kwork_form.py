"""Форма кворка: проверенные приёмы, снятые с чужих проектов.

Источники (не выдумано):
  * dmtrvrnv/kwork-poster — селекторы рубрики, атрибутов, редакторов, объёма,
    цены, срока, обложки, ожидание загрузки, порядок публикации
  * oxgeneral/kwork-mcp — схема входа и вызовов api.kwork.ru
  * kesha1225/kwork (openapi_mixin.py) — имена методов API: deleteKwork,
    pauseKwork, startKwork, userKworks, kworksStatusList, deleteOffer

Модуль не решает, что публиковать. Он умеет только заполнять и снимать форму.
"""
from __future__ import annotations

import time
from pathlib import Path

JS_SET_SELECT = """
(el, value) => {
  el.value = value;
  el.dispatchEvent(new Event('change', {bubbles: true}));
  if (window.jQuery) window.jQuery(el).trigger('change').trigger('chosen:updated');
}
"""

JS_SET_EDITOR_BY_NAME = """
({name, html}) => {
  const ta = document.querySelector('textarea[name="' + name + '"]');
  if (!ta) return 'нет textarea ' + name;
  if (window.jQuery) window.jQuery(ta).trumbowyg('html', html);
  ta.dispatchEvent(new Event('input', {bubbles: true}));
  ta.dispatchEvent(new Event('change', {bubbles: true}));
  return (ta.value || '').length;
}
"""

JS_PRICE = """
(want) => {
  const out = [];
  for (const sel of document.querySelectorAll('select')) {
    const o = [...sel.options].find(x => x.textContent.trim() === want);
    if (!o) continue;
    sel.value = o.value;
    sel.dispatchEvent(new Event('change', {bubbles: true}));
    if (window.jQuery) window.jQuery(sel).trigger('change').trigger('chosen:updated');
    out.push((sel.name || sel.id || '?') + '=' + o.textContent.trim());
  }
  return out;
}
"""


def open_new(page) -> None:
    page.goto("https://kwork.ru/new", wait_until="domcontentloaded", timeout=60_000)
    time.sleep(3.5)


def pick_option(page, selector: str, text: str) -> str | None:
    return page.locator(selector).first.evaluate("""
    (sel, needle) => {
      const o = [...sel.options].find(x => x.text.toLowerCase().includes(needle.toLowerCase()));
      return o ? o.value : null;
    }""", text)


def set_select(page, selector: str, value: str) -> bool:
    loc = page.locator(selector).first
    if loc.count() == 0:
        return False
    loc.evaluate(JS_SET_SELECT, value)
    return True


def set_category(page, parent: str, sub: str) -> tuple[bool, bool]:
    """Рубрика через js-category_parent / js-category_sub (приём kwork-poster)."""
    p = pick_option(page, "select.js-category_parent", parent)
    if not p:
        return False, False
    set_select(page, "select.js-category_parent", p)
    time.sleep(2.0)
    s = pick_option(page, "select.js-category_sub", sub)
    if not s:
        return True, False
    set_select(page, "select.js-category_sub", s)
    return True, True


def wait_draft(page, timeout: int = 20) -> bool:
    """Выбор подрубрики создаёт черновик и перезагружает страницу."""
    end = time.time() + timeout
    while time.time() < end:
        if "draft_id" in page.url:
            return True
        time.sleep(0.5)
    return "draft_id" in page.url


def set_attributes(page, wanted: list[str], rounds: int = 4) -> list[str]:
    """Списки атрибутов появляются по очереди: тип, вид, язык и далее."""
    picked: list[str] = []
    handled = 0
    for _ in range(rounds):
        lists = page.locator(".js-attribute-list")
        total = lists.count()
        if total <= handled:
            break
        for i in range(handled, total):
            labels = lists.nth(i).locator("label")
            idx = 0
            found = None
            for j in range(labels.count()):
                text = labels.nth(j).inner_text().strip()
                if any(w.lower() in text.lower() for w in wanted):
                    idx, found = j, text
                    break
            if labels.count():
                labels.nth(idx).evaluate("e => e.click()")
                picked.append(found or labels.nth(idx).inner_text().strip())
            time.sleep(2.0)
        handled = total
    return picked


def set_title(page, title: str) -> None:
    page.locator("#editor-title").fill(title)
    page.locator("#editor-title").evaluate(
        "e => { e.dispatchEvent(new Event('input', {bubbles:true})); e.blur(); }")


def set_editor(page, name: str, text: str) -> int:
    return page.evaluate(JS_SET_EDITOR_BY_NAME, {"name": name, "html": f"<div>{text}</div>"})


def set_volume(page, text: str) -> bool:
    """Объём. Сначала обычным вводом, если поле видно; иначе через JS."""
    size = page.locator("#editor-service_size")
    if size.count() and size.is_visible():
        size.fill(text)
        size.evaluate("e => { e.dispatchEvent(new Event('input', {bubbles:true})); "
                      "e.dispatchEvent(new Event('change', {bubbles:true})); e.blur(); }")
        return True
    return bool(page.evaluate("""
    (t) => {
      const el = document.querySelector('#editor-service_size');
      if (!el) return false;
      el.focus();
      el.innerText = t;
      el.dispatchEvent(new Event('input', {bubbles: true}));
      el.dispatchEvent(new Event('change', {bubbles: true}));
      el.blur();
      return (el.innerText || '').trim().length > 0;
    }""", text))


def set_price(page, text: str) -> list[str]:
    return page.evaluate(JS_PRICE, text)


def set_work_time(page, days: str) -> bool:
    return set_select(page, "#step2-work-time", days)


def upload_cover(page, path: Path, timeout: int = 60) -> bool:
    """Обложка. Рабочий способ: клик по контейнеру внутри expect_file_chooser.

    Клик вне перехвата открывает системный диалог и блокирует страницу,
    поэтому второй попытки клика нет: если перехват не удался, выходим.
    """
    box = page.locator(".kwork-save-cover__container:visible").first
    if box.count() == 0:
        return False
    try:
        box.scroll_into_view_if_needed()
        time.sleep(0.8)
        bb = box.bounding_box()
        if not bb:
            return False
        with page.expect_file_chooser(timeout=9000) as fc:
            page.mouse.click(bb["x"] + bb["width"] / 2, bb["y"] + bb["height"] / 2)
        fc.value.set_files(str(path))
    except Exception:
        return False

    end = time.time() + timeout
    while time.time() < end:
        if page.locator("text=Изменить обложку").count():
            return True
        time.sleep(1)
    return False


def errors(page) -> list[str]:
    return page.evaluate("""
    () => [...document.querySelectorAll('.form-item__error, .js-kwork-save-field-error')]
          .filter(e => e.offsetParent !== null && e.innerText.trim())
          .map(e => e.innerText.replace(/\\s+/g, ' ').trim().slice(0, 80))
    """)


def advance_and_publish(page, wait: int = 12) -> bool:
    """Шаги «Продолжить», затем «Готово» либо «Сохранить» (приём kwork-poster)."""
    for _ in range(5):
        nxt = page.locator(".js-next-step-btn:visible").first
        if not nxt.count():
            break
        nxt.evaluate("e => e.click()")
        time.sleep(2.8)
        if errors(page):
            return False

    done = page.locator('.kw-button:has-text("Готово"):visible').first
    if done.count():
        done.click()
        time.sleep(wait)
        return True

    for _ in range(2):
        save = page.locator('div.kw-button:has-text("Сохранить"), '
                            'button:has-text("Сохранить")').last
        if not save.count():
            return False
        save.scroll_into_view_if_needed()
        save.click()
        time.sleep(wait)
        if "draft_id" not in page.url:
            return True
    return False
