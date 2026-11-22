"""Заполнение формы по смыслу, а не по жёстким селекторам.

Приём взят из atharvakarval-dev/Form-Flow-AI: сначала прочитать подписи полей,
понять, что это за поле, и только потом писать в него.

Модуль не знает про Kwork. Он умеет:
    collect_fields  — собрать поля с подписями и типом
    resolve         — найти поле по набору ключевых слов в подписи
    fill            — записать значение в поле любого типа
    read            — прочитать текущее значение

Подпись ищется в таком порядке: aria-label, placeholder, label[for], ближайший
родитель с текстом, предыдущий элемент с текстом.
"""
from __future__ import annotations

import time

COLLECT_JS = """
() => {
  const norm = s => (s || '').replace(/\\s+/g, ' ').trim();
  const labelOf = el => {
    const aria = el.getAttribute('aria-label');
    if (aria) return norm(aria);
    const ph = el.getAttribute('placeholder');
    if (ph) return norm(ph);
    const id = el.id;
    if (id) {
      const l = document.querySelector(`label[for="${id}"]`);
      if (l) return norm(l.innerText);
    }
    let p = el.parentElement;
    for (let i = 0; i < 3 && p; i++) {
      const t = norm(p.innerText);
      if (t && t.length < 120) return t;
      p = p.parentElement;
    }
    return '';
  };
  const kindOf = el => {
    if (el.tagName === 'SELECT') return 'select';
    if (el.isContentEditable) return 'editable';
    return el.tagName === 'TEXTAREA' ? 'textarea' : 'input';
  };
  const out = [];
  const seen = new Set();
  for (const el of document.querySelectorAll(
      'input:not([type=hidden]):not([type=checkbox]):not([type=radio]), textarea, select, [contenteditable=true]')) {
    const r = el.getBoundingClientRect();
    const key = (el.id || '') + '|' + (el.getAttribute('name') || '') + '|' + labelOf(el);
    if (seen.has(key)) continue;
    seen.add(key);
    out.push({
      label: labelOf(el), kind: kindOf(el),
      id: el.id || null, name: el.getAttribute('name'),
      value: (el.value || el.innerText || '').slice(0, 60),
      visible: r.width > 0 && r.height > 0
    });
  }
  return out;
}
"""

RESOLVE_JS = """
(patterns) => {
  const norm = s => (s || '').replace(/[\\s\\u00a0]+/g, ' ').trim().toLowerCase();
  const labelOf = el => {
    const aria = el.getAttribute('aria-label');
    if (aria) return norm(aria);
    const ph = el.getAttribute('placeholder');
    if (ph) return norm(ph);
    const id = el.id;
    if (id) {
      const l = document.querySelector(`label[for="${id}"]`);
      if (l) return norm(l.innerText);
    }
    let p = el.parentElement;
    for (let i = 0; i < 3 && p; i++) {
      const t = norm(p.innerText);
      if (t && t.length < 120) return t;
      p = p.parentElement;
    }
    return '';
  };
  const els = [...document.querySelectorAll(
    'input:not([type=hidden]):not([type=checkbox]):not([type=radio]), textarea, select, [contenteditable=true]')];
  for (const pat of patterns) {
    for (const el of els) {
      if (labelOf(el).includes(norm(pat))) {
        el.setAttribute('data-semantic-hit', '1');
        return {found: true, pattern: pat, label: labelOf(el),
                kind: el.tagName === 'SELECT' ? 'select'
                      : (el.isContentEditable ? 'editable'
                      : (el.tagName === 'TEXTAREA' ? 'textarea' : 'input'))};
      }
    }
  }
  return {found: false};
}
"""


def collect_fields(page) -> list[dict]:
    return page.evaluate(COLLECT_JS)


def resolve(page, patterns: list[str]) -> dict:
    page.evaluate("() => document.querySelectorAll('[data-semantic-hit]')"
                  ".forEach(e => e.removeAttribute('data-semantic-hit'))")
    return page.evaluate(RESOLVE_JS, list(patterns))


def fill(page, patterns: list[str], value: str, timeout: int = 15) -> dict:
    """Находит поле по смыслу и пишет в него. Возвращает отчёт."""
    hit = resolve(page, patterns)
    if not hit.get("found"):
        return {"ok": False, "reason": "не найдено поле по словам " + ", ".join(patterns)}

    el = page.locator("[data-semantic-hit='1']").first
    end = time.time() + timeout
    while time.time() < end and el.count() == 0:
        time.sleep(0.3)

    try:
        if hit["kind"] == "select":
            res = page.evaluate("""
            (v) => {
              const norm = s => (s || '').replace(/[\\s\\u00a0]+/g, ' ').trim();
              const el = document.querySelector("[data-semantic-hit='1']");
              const want = norm(v).toLowerCase();
              const opts = [...el.options];
              const o = opts.find(x => norm(x.textContent).toLowerCase() === want)
                     || opts.find(x => norm(x.textContent).toLowerCase().includes(want))
                     || opts.find(x => norm(x.textContent).replace(/\\D/g, '') === want.replace(/\\D/g, ''));
              if (!o) return 'нет варианта ' + v + ' | есть: ' +
                opts.slice(0, 8).map(x => norm(x.textContent)).join(', ');
              el.value = o.value;
              el.dispatchEvent(new Event('change', {bubbles: true}));
              if (window.jQuery) window.jQuery(el).trigger('change').trigger('chosen:updated');
              return 'ok:' + norm(o.textContent);
            }""", value)
            return {"ok": res.startswith("ok:"), "kind": hit["kind"],
                    "label": hit["label"], "detail": res}

        if hit["kind"] == "editable":
            res = page.evaluate("""
            (v) => {
              const el = document.querySelector("[data-semantic-hit='1']");
              el.focus();
              el.innerText = v;
              el.dispatchEvent(new Event('input', {bubbles: true}));
              el.dispatchEvent(new Event('change', {bubbles: true}));
              el.blur();
              return (el.innerText || '').trim().slice(0, 60);
            }""", value)
            return {"ok": bool(res), "kind": hit["kind"], "label": hit["label"], "detail": res}

        el.fill(value, timeout=8000)
        el.evaluate("e => e.blur()")
        return {"ok": True, "kind": hit["kind"], "label": hit["label"], "detail": value}
    except Exception as e:
        return {"ok": False, "reason": f"{type(e).__name__}: {e}"[:120]}


def read(page) -> list[dict]:
    return collect_fields(page)
