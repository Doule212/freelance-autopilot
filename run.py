#!/usr/bin/env python3
"""CLI проекта kwork_agent.

    python run.py launch      — поднять Chrome с портом отладки и нашим профилем
    python run.py check       — подключиться по CDP и проверить, что вход живой
    python run.py projects    — прочитать биржу через браузер, показать карточки
    python run.py capture     — поймать chat_id Telegram-бота
    python run.py selftest    — офлайн-прогон ядра
"""
import json
import subprocess
import sys
import time
from pathlib import Path

import yaml

BASE = Path(__file__).parent
CFG = yaml.safe_load((BASE / "config.yaml").read_text(encoding="utf-8"))


def cmd_launch() -> int:
    from transport.browser import launch_chrome

    proc = launch_chrome(CFG["profile"]["user_data_dir"], CFG["profile"]["port"])
    print("Chrome запущен, PID", proc.pid, "| порт", CFG["profile"]["port"])
    print("Профиль:", (BASE / CFG["profile"]["user_data_dir"]).resolve())
    return 0


def cmd_check() -> int:
    from transport.browser import BrowserTransport

    with BrowserTransport(CFG["profile"]["port"]) as br:
        page = br.page
        page.goto("https://kwork.ru/", wait_until="domcontentloaded", timeout=60_000)
        page.wait_for_timeout(2500)
        text = page.locator("body").inner_text()
        markers = ("Мои кворки", "Мои заказы", "Выйти", "Мой профиль")
        logged = any(m in text for m in markers)
        print("URL:", page.url)
        print("Заголовок:", page.title())
        print("Вход:", "ДА" if logged else "НЕТ")
        if not logged:
            print("→ войди в этом окне вручную и запусти check снова")
        return 0 if logged else 2


def cmd_projects() -> int:
    from transport.browser import BrowserTransport
    from transport.parse import cards

    sel = CFG["selectors"]
    with BrowserTransport(CFG["profile"]["port"]) as br:
        page = br.page
        page.goto(sel["orders_url"], wait_until="domcontentloaded", timeout=60_000)
        page.wait_for_timeout(3000)
        for _ in range(2):
            page.mouse.wheel(0, 1400)
            page.wait_for_timeout(900)

        rows = cards(page)
        print(f"карточек: {len(rows)}\n")
        print(f"{'id':>9}  {'₽ желан':>8} {'₽ доп':>7} {'откл':>4} "
              f"{'ч':>5} {'проектов':>8}  заголовок")
        for r in rows:
            print(f"{r['id']:>9}  {str(r['budget_wanted'] or '-'):>8} "
                  f"{str(r['budget_allowed'] or '-'):>7} "
                  f"{str(r['offers'] if r['offers'] is not None else '-'):>4} "
                  f"{str(r['hours_left'] if r['hours_left'] is not None else '-'):>5} "
                  f"{str(r['buyer_projects'] if r['buyer_projects'] is not None else '-'):>8}  "
                  f"{r['title'][:60]}")

        (BASE / "projects_dump.json").write_text(
            json.dumps(rows, ensure_ascii=False, indent=2), encoding="utf-8")
        print("\nдамп: projects_dump.json")
        return 0


def cmd_capture() -> int:
    return subprocess.call([sys.executable, str(BASE / "tg.py"), "capture", "90"])


def cmd_chat() -> int:
    """Поставить ответ клиенту в очередь и показать, когда он уйдёт."""
    if len(sys.argv) < 4:
        print('форма: python run.py chat <проект> "<текст клиента>"')
        return 1
    from agents.chat import ChatAgent
    from core.ledger import Ledger
    from core.outbox import Outbox

    project, text = sys.argv[2], sys.argv[3]
    from core.outbox import Outbox as _Outbox
    from core.uniqueness import load_corpus

    box = _Outbox(BASE / "outbox.json")
    agent = ChatAgent(CFG, box, Ledger(BASE / "ledger.jsonl"),
                      corpus=lambda: load_corpus(BASE / "offers", box))
    res = agent.on_incoming(project, text, is_new_dialog=True)
    print("решение:", res["action"], "|", res.get("intent") or res.get("reason"))
    if res["action"] == "queue":
        due = time.strftime("%d.%m %H:%M", time.localtime(res["due_at"]))
        print(f"уйдёт: {due} (через {res['delay_sec'] / 60:.0f} мин), частей {len(res['ids'])}")
        for i in res["ids"]:
            print("  -", agent.outbox.items[i]["text"][:90])
    elif res["action"] == "escalate":
        print("вопрос ушёл Сэму, клиенту ответа нет")
    return 0


def cmd_outbox() -> int:
    from core.outbox import Outbox

    ob = Outbox(BASE / "outbox.json")
    stats = ob.stats()
    print("очередь:", ", ".join(f"{k}={v}" for k, v in stats.items() if v))
    for rec in ob.due():
        print(f"  {rec['id']} | {rec['kind']} | {rec['target']} | {rec['text'][:70]}")
    if "--flush" in sys.argv:
        sent = ob.flush(lambda target, text: False)   # сухой прогон: транспорт отключён
        print("созревших:", len(sent), "| отправка не выполнялась")
    return 0


def cmd_cycle() -> int:
    """Один проход оркестратора без сети: показать, кого бы взял."""
    from agents.orchestrator import rank, plan_offer

    rows = json.loads((BASE / "scored.json").read_text(encoding="utf-8"))
    chosen = rank(rows, CFG, limit=5)
    print("кандидатов:", len(chosen))
    for r in chosen:
        try:
            plan = plan_offer(r, CFG)
        except ValueError as e:
            print(f"  {r['id']} — {e}")
            continue
        print(f"  {r['id']} | балл {r['score']:.1f} | {plan['price']} ₽ | "
              f"{plan['days']} дн. | {plan['hours']} ч | {r['title'][:50]}")
    return 0


def cmd_selftest() -> int:
    return subprocess.call([sys.executable, str(BASE / "selftest.py")])


COMMANDS = {
    "launch": cmd_launch,
    "check": cmd_check,
    "projects": cmd_projects,
    "capture": cmd_capture,
    "selftest": cmd_selftest,
    "chat": cmd_chat,
    "outbox": cmd_outbox,
    "cycle": cmd_cycle,
}


def main() -> int:
    cmd = sys.argv[1] if len(sys.argv) > 1 else "check"
    fn = COMMANDS.get(cmd)
    if not fn:
        print("команды:", ", ".join(COMMANDS))
        return 1
    return fn()


if __name__ == "__main__":
    sys.exit(main())
