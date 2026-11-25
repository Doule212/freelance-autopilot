# -*- coding: utf-8 -*-
"""
kwork-poster — публикация кворков на kwork.ru из JSON-файла.

Форма кворка — это ~50 полей, спрятанных за chosen-селектами, contenteditable
и Vue-виджетами. Руками один кворк собирается минут за сорок. Скрипт делает это
за пару минут и, что важнее, проверяет данные ДО того, как kwork развернёт вас
на очередном молчаливом правиле (их тут хватает — см. validate()).

Использование:
    python publish.py --check                # проверить kworks.json, браузер не трогать
    python publish.py --login                # войти на kwork один раз (профиль сохранится)
    python publish.py --all                  # опубликовать все кворки
    python publish.py 02 05                  # опубликовать выбранные (по "id" из JSON)
    python publish.py 02 --dry-run           # заполнить форму, но не публиковать

Требуется:  pip install playwright && playwright install chromium
"""
import argparse
import json
import os
import re
import sys
import time

from playwright.sync_api import sync_playwright, Error as PWError

HERE = os.path.dirname(os.path.abspath(__file__))
PROFILE_DIR = os.path.abspath(os.path.join(HERE, "..", "chrome-profile"))  # наша сессия
DATA_FILE = os.path.join(HERE, "kworks.json")

# --- Правила kwork, выясненные опытным путём ------------------------------------
KWORK_PRICES = [400 * i for i in range(1, 13)] + [5600, 6400, 7200, 8000, 8800,
                                                  9600, 10400, 11200, 12000]  # сетка с живой формы
OPTION_PRICES = [100, 200, 300, 400] + [500 * i for i in range(1, 41)]
TITLE_MAX = 70
DESC_MIN, DESC_MAX = 100, 1200
BUYER_MIN = 100                 # «от покупателя» — не меньше 100 символов
OPTION_NAME_MAX = 40
FAQ_Q_MAX = 80
FAQ_RU_MIN = 0.70               # в вопросах и ответах — не меньше 70% русского
OPTION_RU_MIN = 0.35
TITLE_BAD_CHARS = set('()[]{}<>#$%^&*_=+|\\@~`"\'')   # скобки kwork не принимает

JS_SET_SELECT = """
(el, value) => {
  el.value = value;
  el.dispatchEvent(new Event('change', {bubbles: true}));
  if (window.jQuery) window.jQuery(el).trigger('change').trigger('chosen:updated');
}
"""

JS_SET_EDITOR = """
({index, html}) => {
  const ta = document.querySelectorAll('.trumbowyg-textarea')[index];
  if (!ta) return false;
  window.jQuery(ta).trumbowyg('html', html);      // Trumbowyg сам синхронит textarea
  ta.dispatchEvent(new Event('input', {bubbles: true}));
  ta.dispatchEvent(new Event('change', {bubbles: true}));
  return ta.value.length > 0;
}
"""


# --- Проверка данных ------------------------------------------------------------

def ru_ratio(text):
    """Доля кириллицы среди букв. kwork считает латиницу «нерусским текстом»."""
    letters = [c for c in text if c.isalpha()]
    if not letters:
        return 1.0
    cyr = [c for c in letters if "а" <= c.lower() <= "я" or c.lower() == "ё"]
    return len(cyr) / len(letters)


def plain(html_or_text):
    return re.sub(r"<[^>]+>", "", html_or_text)


def validate(k, root):
    """Возвращает список проблем. Пусто — можно публиковать."""
    p = []
    who = k.get("id", "?")

    title = k.get("title", "")
    if not title:
        p.append(f"{who}: нет названия")
    if len(title) > TITLE_MAX:
        p.append(f"{who}: название длиннее {TITLE_MAX} символов ({len(title)})")
    bad = TITLE_BAD_CHARS & set(title)
    if bad:
        p.append(f"{who}: в названии символы, которые kwork не принимает: {''.join(sorted(bad))}")

    desc = plain(html_block(k.get("desc", ""), k.get("includes"), "Что входит:"))
    if not DESC_MIN <= len(desc) <= DESC_MAX:
        p.append(f"{who}: описание должно быть {DESC_MIN}–{DESC_MAX} символов, сейчас {len(desc)}")

    # считаем ровно то, что уйдёт в поле: заголовок блока + пункты
    buyer = plain(html_block("Что нужно от вас:", k.get("from_buyer", [])))
    if len(buyer) < BUYER_MIN:
        p.append(f"{who}: «от покупателя» короче {BUYER_MIN} символов ({len(buyer)}) — kwork не пропустит")

    if k.get("price") not in KWORK_PRICES:
        p.append(f"{who}: цена {k.get('price')} ₽ недопустима (шаг 500: 500, 1000, 1500…)")

    if not k.get("volume"):
        p.append(f"{who}: не задан объём услуг в 1 кворке")

    for o in k.get("options", []):
        name = o.get("name", "")
        if len(name) > OPTION_NAME_MAX:
            p.append(f"{who}: опция «{name[:20]}…» длиннее {OPTION_NAME_MAX} символов")
        if o.get("price") not in OPTION_PRICES:
            p.append(f"{who}: цена опции «{name}» — {o.get('price')} ₽; можно 100–500 шагом 100, дальше шагом 500")
        if ru_ratio(name) < OPTION_RU_MIN:
            p.append(f"{who}: в опции «{name}» меньше {int(OPTION_RU_MIN * 100)}% русского текста")

    for f in k.get("faq", []):
        q, a = f.get("q", ""), f.get("a", "")
        if len(q) > FAQ_Q_MAX:
            p.append(f"{who}: вопрос «{q[:20]}…» длиннее {FAQ_Q_MAX} символов")
        for label, text in (("вопросе", q), ("ответе", a)):
            if ru_ratio(text) < FAQ_RU_MIN:
                p.append(f"{who}: в {label} «{text[:25]}…» меньше {int(FAQ_RU_MIN * 100)}% русского — "
                         f"kwork молча не даст добавить вопрос")

    img = k.get("images", {})
    folder = os.path.join(root, k.get("folder", "")) if k.get("folder") else root
    for path in [img.get("cover")] + img.get("gallery", []):
        if path and not os.path.exists(os.path.join(folder, path)):
            p.append(f"{who}: нет файла {path}")

    return p


# --- Работа с формой ------------------------------------------------------------

def html_block(intro, bullets, header=None):
    parts = [f"<div>{intro}</div>"] if intro else []
    if bullets:
        if header:
            parts += ["<div><br></div>", f"<div>{header}</div>"]
        parts += [f"<div>• {b}</div>" for b in bullets]
    return "".join(parts)


def set_select(page, selector, value):
    loc = page.locator(selector).first
    if loc.count():
        loc.evaluate(JS_SET_SELECT, value)


def pick_option_value(page, selector, text):
    """Селекты рубрик — обычные <select>, но спрятаны за chosen: ищем option по тексту."""
    return page.locator(selector).evaluate(
        """(sel, needle) => {
             const o = [...sel.options].find(o => o.text.toLowerCase().includes(needle.toLowerCase()));
             return o ? o.value : null;
           }""", text)


def wait_uploaded(page, selector, timeout=60):
    """Ждём, пока картинка реально уедет на сервер: пока в блоке data: — сохранение молча не пройдёт."""
    deadline = time.time() + timeout
    while time.time() < deadline:
        style = page.evaluate(
            """(sel) => {
                 const el = document.querySelector(sel + ' [style*="url("]');
                 return el ? el.getAttribute('style') : '';
               }""", selector)
        if style and "data:image" not in style and "kwork.ru" in style:
            return True
        time.sleep(1)
    return False


def visible_errors(page):
    return page.evaluate(
        """() => [...document.querySelectorAll('.form-item__error, .js-kwork-save-field-error')]
              .filter(e => e.offsetParent !== null && e.innerText.trim())
              .map(e => {
                const b = e.closest('.js-field-block, .kwork-save-step__field');
                return (b ? b.innerText : e.innerText).replace(/\\s+/g, ' ').trim().slice(0, 80);
              })"""
    )


def fill_kwork(page, k, root, log):
    cat = k["category"]
    log(f'[{k["id"]}] рубрика: {cat["parent"]} → {cat["sub"]}')

    page.goto("https://kwork.ru/new")
    page.wait_for_timeout(3000)

    parent = pick_option_value(page, "select.js-category_parent", cat["parent"])
    if not parent:
        raise RuntimeError(f'не нашёл рубрику «{cat["parent"]}»')
    set_select(page, "select.js-category_parent", parent)
    page.wait_for_timeout(2000)

    sub = pick_option_value(page, "select.js-category_sub", cat["sub"])
    if not sub:
        raise RuntimeError(f'не нашёл подрубрику «{cat["sub"]}»')
    set_select(page, "select.js-category_sub", sub)
    page.wait_for_timeout(5000)          # выбор подрубрики создаёт черновик

    # Тип / Программы — списки, которые появляются по очереди
    handled = 0
    for _ in range(3):
        lists = page.locator(".js-attribute-list")
        total = lists.count()
        if total <= handled:
            break
        for i in range(handled, total):
            labels = lists.nth(i).locator("label")
            picked = 0
            for j in range(labels.count()):
                text = labels.nth(j).inner_text().strip().lower()
                if any(a.lower() in text for a in cat.get("attrs", [])):
                    picked = j
                    break
            if labels.count():
                labels.nth(picked).evaluate("e => e.click()")
                log(f'[{k["id"]}] атрибут: {labels.nth(picked).inner_text().strip()}')
            page.wait_for_timeout(2200)
        handled = total

    page.locator("#editor-title").fill(k["title"])
    page.locator("#editor-title").evaluate("e => { e.dispatchEvent(new Event('input', {bubbles: true})); e.blur(); }")

    page.evaluate(JS_SET_EDITOR, {"index": 0, "html": html_block(k["desc"], k.get("includes"), "Что входит:")})
    page.evaluate(JS_SET_EDITOR, {"index": 1, "html": html_block("Что нужно от вас:", k.get("from_buyer"))})

    # объём: где-то текстовое поле, где-то число (например, знаки в текстовых рубриках)
    size = page.locator("#editor-service_size")
    if size.count() and size.is_visible():
        size.fill(str(k["volume"]))
    volume_num = page.locator("#step2-volume")
    if volume_num.count() and volume_num.is_visible():
        volume_num.fill(str(k.get("volume_number", 1)))
        volume_num.evaluate("e => { e.dispatchEvent(new Event('change', {bubbles: true})); e.blur(); }")

    for sel in ['select[name^="typicalPriceSelect"]', "#min_volume_price"]:
        set_select(page, sel, str(k["price"]))
    set_select(page, "#step2-work-time", str(k["days"]))

    options = k.get("options", [])
    rows_sel = ".js-my-extras-container .js-add-extra-row"
    while page.locator(rows_sel).count() < len(options):
        page.locator(".js-extra-add-btn").first.evaluate("e => e.click()")   # кнопка перекрыта шапкой — только JS-клик
        page.wait_for_timeout(300)
    for i, o in enumerate(options):
        row = page.locator(rows_sel).nth(i)
        row.locator(".add-extra__item-name-input").fill(o["name"])
        row.locator("select.js-extra-price").evaluate(JS_SET_SELECT, str(o["price"]))
        row.locator("select.js-extra-duration").evaluate(JS_SET_SELECT, "0")
    # kwork подчёркивает незнакомые слова прямо в скрытом поле — убираем разметку
    page.evaluate("""() => document.querySelectorAll('input[name="my_extras_name[]"]').forEach(i => {
        if (i.value.includes('<')) {
            i.value = i.value.replace(/<[^>]+>/g, '');
            i.dispatchEvent(new Event('change', {bubbles: true}));
        }
    })""")
    log(f'[{k["id"]}] опций: {len(options)}')

    folder = os.path.join(root, k.get("folder", "")) if k.get("folder") else root
    images = k.get("images", {})
    if images.get("cover"):
        page.locator("input.js-kwork-photo-input-first").last.set_input_files(
            os.path.join(folder, images["cover"]))
        if not wait_uploaded(page, ".js-photo__block"):
            raise RuntimeError("обложка не догрузилась — сохранение молча не пройдёт")
        log(f'[{k["id"]}] обложка загружена')
    if images.get("gallery"):
        page.locator('.js-step-description input[type="file"][multiple]').first.set_input_files(
            [os.path.join(folder, g) for g in images["gallery"]])
        page.wait_for_timeout(12000)
        log(f'[{k["id"]}] картинок в галерею: {len(images["gallery"])}')

    for f in k.get("faq", []):
        page.locator(".faq-list-editable__add").first.evaluate("e => e.click()")
        page.wait_for_timeout(700)
        form = page.locator(".faq-list-editable__add-form").last
        for sel, text in ((".faq-list-editable__question", f["q"]), (".faq-list-editable__answer", f["a"])):
            ed = form.locator(sel + " .trumbowyg-editor")
            ed.fill(text)
            # blur — это и есть «сохранить вопрос»: он схлопывается в карточку
            ed.evaluate("""e => {
                e.dispatchEvent(new Event('input', {bubbles: true}));
                e.dispatchEvent(new Event('change', {bubbles: true}));
                e.blur();
            }""")
            page.wait_for_timeout(400)
    log(f'[{k["id"]}] вопросов: {len(k.get("faq", []))}')


def publish(page, log):
    """Новый кворк — шаги «Продолжить» → «Готово». Черновик/живой — кнопка «Сохранить»."""
    save = page.locator('div.kw-button.kw-button--size-48:has-text("Сохранить")').first
    if save.count():
        save.scroll_into_view_if_needed()
        save.click()          # только настоящий клик мышью: JS-click по этой кнопке не работает
        page.wait_for_timeout(12000)
        return

    for _ in range(5):
        nxt = page.locator(".js-next-step-btn:visible").first
        if not nxt.count():
            break
        nxt.evaluate("e => e.click()")
        page.wait_for_timeout(2800)
        errs = visible_errors(page)
        if errs:
            raise RuntimeError("kwork не принял форму: " + "; ".join(errs))

    done = page.locator('.kw-button:has-text("Готово"):visible').first
    if done.count():
        done.click()
        page.wait_for_timeout(12000)


# --- Точка входа ----------------------------------------------------------------

def load(path):
    with open(path, encoding="utf-8") as f:
        return json.load(f)["kworks"]


def browser(pw, headless=False):
    return pw.chromium.launch_persistent_context(
        PROFILE_DIR, headless=headless, viewport={"width": 1440, "height": 900},
        channel="chrome",
        args=["--disable-blink-features=AutomationControlled"])


def logged_in(page):
    page.goto("https://kwork.ru/manage_kworks")
    page.wait_for_timeout(3000)
    return "manage_kworks" in page.url


def main():
    ap = argparse.ArgumentParser(description="Публикация кворков на kwork.ru из JSON")
    ap.add_argument("ids", nargs="*", help='какие кворки публиковать (поле "id" из JSON)')
    ap.add_argument("--all", action="store_true", help="все кворки из файла")
    ap.add_argument("--check", action="store_true", help="только проверить данные, без браузера")
    ap.add_argument("--login", action="store_true", help="открыть браузер и войти на kwork вручную")
    ap.add_argument("--dry-run", action="store_true", help="заполнить форму, но не публиковать")
    ap.add_argument("--data", default=DATA_FILE, help="путь к kworks.json")
    args = ap.parse_args()

    root = os.path.dirname(os.path.abspath(args.data))

    if args.login:
        with sync_playwright() as pw:
            ctx = browser(pw)
            page = ctx.pages[0] if ctx.pages else ctx.new_page()
            page.goto("https://kwork.ru/login")
            input("Войдите в аккаунт в открывшемся браузере и нажмите Enter здесь…")
            ctx.close()
        print("Сессия сохранена в .profile — дальше скрипт заходит сам.")
        return 0

    kworks = load(args.data)
    if args.all:
        targets = kworks
    elif args.ids:
        targets = [k for k in kworks if k["id"] in args.ids]
        missing = set(args.ids) - {k["id"] for k in targets}
        if missing:
            print("Нет таких кворков в JSON:", ", ".join(sorted(missing)))
            return 1
    else:
        targets = kworks

    problems = [p for k in targets for p in validate(k, root)]
    if problems:
        print("Данные не пройдут правила kwork:\n")
        for p in problems:
            print("  •", p)
        return 1
    print(f"Проверка пройдена: {len(targets)} кворк(ов), правила kwork соблюдены.")
    if args.check:
        return 0

    ok, failed = [], []
    with sync_playwright() as pw:
        ctx = browser(pw)
        page = ctx.pages[0] if ctx.pages else ctx.new_page()
        if not logged_in(page):
            print("Не вижу сессию kwork. Запустите:  python publish.py --login")
            ctx.close()
            return 1

        for k in targets:
            try:
                fill_kwork(page, k, root, log=print)
                if args.dry_run:
                    print(f'[{k["id"]}] заполнено, не публикую (--dry-run): {page.url}')
                    ok.append(k["id"])
                    continue
                publish(page, log=print)
                if re.search(r"/new|/edit", page.url):
                    errs = visible_errors(page)
                    raise RuntimeError("не опубликовался: " + ("; ".join(errs) if errs else "форма не ушла"))
                print(f'[{k["id"]}] опубликован: {page.url}')
                ok.append(k["id"])
            except (PWError, RuntimeError) as e:
                print(f'[{k["id"]}] ОШИБКА: {e}')
                failed.append(k["id"])
        ctx.close()

    print(f"\nГотово. Опубликовано: {', '.join(ok) if ok else '—'}"
          + (f" · с ошибкой: {', '.join(failed)}" if failed else ""))
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
