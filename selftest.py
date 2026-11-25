"""Офлайн-прогон ядра. Без сети, без Playwright, без API-ключей.

    python selftest.py

Проверяет ровно те модули, которые обязаны работать детерминированно:
журнал, гранты, скоринг, ворота качества, правила площадки.
"""
from __future__ import annotations

import json
import os
import sys
import tempfile
import time
from pathlib import Path

# Консоль Windows может быть в cp1252 — вывод не должен от этого падать.
try:
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    sys.stderr.reconfigure(encoding="utf-8", errors="replace")
except (AttributeError, ValueError):
    pass

from core.gates import check_delivery, check_outgoing_text
from core.grants import GrantDenied, GrantStore
from core.ledger import Ledger
from core.limits import Limits
from core.humanity import check as check_humanity
from core.locks import FileLock
from core.notify import ApprovalGate, Telegram
from core.platform import (
    PRICE_OPTIONS_SCRIPTS,
    russian_ratio,
    snap_to_options,
    validate_kwork_payload,
)
from core.scoring import evaluate

BASE = Path(__file__).parent
FAILS: list[str] = []


def check(name: str, cond: bool, detail: str = "") -> None:
    print(("  OK   " if cond else "  FAIL ") + name + (f" — {detail}" if detail else ""))
    if not cond:
        FAILS.append(name)


def test_ledger(tmp: Path) -> None:
    print("журнал")
    led = Ledger(tmp / "ledger.jsonl")
    led.append("agent", "scan", "projects", count=12)
    led.append("agent", "score", "3257238", total=92.3)
    led.append("sam", "approve", "offer:3257238", price=15000)
    ok, n = led.verify()
    check("цепочка цела", ok and n == 3, f"записей {n}")

    lines = (tmp / "ledger.jsonl").read_text(encoding="utf-8").splitlines()
    rec = json.loads(lines[1])
    rec["payload"]["total"] = 5.0
    lines[1] = json.dumps(rec, ensure_ascii=False)
    (tmp / "ledger.jsonl").write_text("\n".join(lines) + "\n", encoding="utf-8")

    ok, n = led.verify()
    check("подмена обнаружена", not ok, f"обрыв на записи {n}")


def test_grants(tmp: Path) -> None:
    print("гранты")
    gs = GrantStore(tmp / "grants.json")
    gs.issue("day", actions=["proposal", "message"], budget_rub=1000,
             max_per_day=2, hours=1)

    ok, who = gs.check("proposal", 500)
    check("разрешено в рамках", ok, who)
    gs.consume("proposal", 500)
    gs.consume("proposal", 500)

    ok, why = gs.check("proposal", 0)
    check("дневной лимит держит", not ok, why)

    ok, why = gs.check("deliver", 0)
    check("действие вне гранта запрещено", not ok, why)

    try:
        gs.consume("deliver")
        check("GrantDenied бросается", False)
    except GrantDenied:
        check("GrantDenied бросается", True)


def test_scoring() -> None:
    print("скоринг")
    persona = {"skills": ["python", "бот", "сайт"]}
    policy = {"min_price_rub": 1500, "hourly_rub": 1500}

    good = {
        "id": 1,
        "title": "Нужен telegram бот для магазина",
        "description": (
            "Нужно сделать telegram бот для магазина. Требования: приём заявок, "
            "оплата, админка. Срок 5 дней. Бюджет 15000. Есть ТЗ и пример сайта. "
            "Нужна интеграция с API склада, функции описать в отчёте. "
        ) * 2,
        "price": 15000,
        "offers": 2,
        "user_projects_count": 5,
    }
    bad = {
        "id": 2,
        "title": "Срочно",
        "description": "надо",
        "price": 800,
        "offers": 34,
        "user_projects_count": 0,
    }

    for name, proj, expect in (("годный", good, "apply"), ("мусорный", bad, "skip")):
        r = evaluate(proj, persona, policy)
        check(f"{name}: вердикт {r['verdict']}", r["verdict"] == expect,
              f"балл {r['total']}, оси {r['axes']}")

    r = evaluate(good, persona, policy)
    check("балл в диапазоне 0..100", 0 <= r["total"] <= 100, str(r["total"]))


def test_gates(tmp: Path) -> None:
    print("ворота качества")
    good = tmp / "good.md"
    good.write_text(
        "# Отчёт\n\n" + "Сделал интеграцию с API склада, добавил админку и оплату. " * 4,
        encoding="utf-8")

    stub = tmp / "stub.md"
    stub.write_text("# Работа\n\nTODO: дописать остальное, example.com\n", encoding="utf-8")

    r = check_delivery([good], brief="интеграция API склада админка оплата")
    check("чистый комплект проходит", r["ok"], str(r["problems"]))

    r = check_delivery([stub], brief="интеграция API склада")
    check("заглушка отбита", not r["ok"], str(r["problems"][:2]))

    r = check_delivery([], brief="")
    check("пустой комплект отбит", not r["ok"])


def test_platform() -> None:
    print("правила площадки")
    grid = PRICE_OPTIONS_SCRIPTS

    # Сетка цен — опции селекта, а не арифметика. 2400 и 1600 живут на аккаунте.
    check("медиана 2250 → 2400 (ближе)", snap_to_options(2250, grid) == 2400,
          str(snap_to_options(2250, grid)))
    check("медиана 2100 → 2000", snap_to_options(2100, grid) == 2000,
          str(snap_to_options(2100, grid)))
    check("5200 → 4800, а не 5000", snap_to_options(5200, grid) == 4800,
          str(snap_to_options(5200, grid)))
    check("ниже минимума → минимум сетки", snap_to_options(100, grid) == 400,
          str(snap_to_options(100, grid)))
    check("легальная 2400 не сдвигается", snap_to_options(2400, grid) == 2400,
          str(snap_to_options(2400, grid)))
    check("верх сетки держится", snap_to_options(99999, grid) == 6400,
          str(snap_to_options(99999, grid)))

    try:
        snap_to_options(2000, [])
        check("пустая сетка — отказ", False, "вернула цену вместо ошибки")
    except ValueError:
        check("пустая сетка — отказ", True)

    ok = validate_kwork_payload({"title": "бот", "price": 2400}, price_options=grid)
    check("2400 проходит по живой сетке", ok == [], str(ok))

    bad = validate_kwork_payload({"title": "бот", "price": 5200}, price_options=grid)
    check("5200 отбит с подсказкой", len(bad) == 1 and "4800" in bad[0], str(bad))

    blind = validate_kwork_payload({"title": "бот", "price": 5200})
    check("без сетки молчит про цену", blind == [], str(blind))

    ru = russian_ratio("Это полностью русский текст без латиницы")
    check("доля русского 1.0", abs(ru - 1.0) < 1e-6, f"{ru:.2f}")

    mixed = russian_ratio("python javascript и бот")
    check("смешанный текст ниже 70 %", mixed < 0.7, f"{mixed:.2f}")

    problems = validate_kwork_payload({
        "title": "Кворк (тест)",
        "price": 700,
        "faq": [{"question": "python only question"}],
        "options": [{"title": "fast"}],
        "from_buyer": "коротко",
    })
    check("валидатор нашёл нарушения", len(problems) == 4, str(len(problems)))


def test_locks(tmp: Path) -> None:
    print("замок отправки")
    first = FileLock(tmp / "send.lock")
    second = FileLock(tmp / "send.lock")
    check("первый берёт", first.acquire())
    check("второй не берёт", not second.acquire())
    first.release()
    check("после освобождения берёт", second.acquire())
    second.release()

    stale = FileLock(tmp / "old.lock")
    stale.acquire()
    old_time = time.time() - 7200            # замок провисел два часа
    os.utime(stale.path, (old_time, old_time))
    check("протухший замок снимается сам",
          FileLock(tmp / "old.lock", stale_sec=3600).acquire())


def test_grant_release(tmp: Path) -> None:
    print("откат гранта")
    gs = GrantStore(tmp / "g.json")
    gs.issue("day", actions=["offer"], budget_rub=5000, max_per_day=3, hours=1)
    gs.consume("offer", 2000)
    g = gs.grants["day"]
    check("списано при отправке", g.spent_rub == 2000 and g.used_today == 1,
          f"{g.spent_rub} ₽, {g.used_today} шт")
    check("откат вернул бюджет", gs.release("offer", 2000) and g.spent_rub == 0,
          f"{g.spent_rub} ₽")
    check("дневной счётчик вернулся", g.used_today == 0, str(g.used_today))
    check("дважды не откатить", not gs.release("offer", 2000))

    # Старый грант с нулевым бюджетом не должен блокировать новый.
    gs.issue("empty", actions=["offer"], budget_rub=0, max_per_day=1, hours=1)
    gs2 = GrantStore(tmp / "g.json")
    gs2.issue("offer-3275093", actions=["offer"], budget_rub=18000, max_per_day=1, hours=72)
    ok, who = gs2.check("offer", 18000)
    check("нулевой грант не блокирует новый", ok and who == "offer-3275093", f"{ok} {who}")


def test_notify_chat(tmp: Path) -> None:
    print("чат одобрения")

    def poll_from(chat_id: int) -> list:
        class TG:
            chat_id = "111"

            def updates(self):
                return [{"message": {"chat": {"id": chat_id}, "text": "да"}}]

        g = ApprovalGate(TG(), path=tmp / f"appr-{chat_id}.json")
        g.pending = {"abc123": {"meta": {}, "decision": None}}
        return g.poll()

    check("«да» из чужого чата не считается", poll_from(999) == [])
    check("«да» из своего чата считается", len(poll_from(111)) == 1)

    # Две активные заявки и «да» без токена: решение не применяется, но человек
    # получает подсказку, а не тишину.
    sent: list[str] = []

    class TG:
        chat_id = "111"

        def send(self, text):
            sent.append(text)
            return 1

        def updates(self):
            return [{"message": {"chat": {"id": 111}, "text": "да"}}]

    g = ApprovalGate(TG(), path=tmp / "appr-two.json")
    g.pending = {"aaa": {"meta": {}, "decision": None},
                 "bbb": {"meta": {}, "decision": None}}
    check("при двух заявках «да» без токена не применяется", g.poll() == [])
    check("и приходит подсказка с токеном", bool(sent) and "aaa" in sent[0], str(sent[:1]))


def test_notify_offset(tmp: Path) -> None:
    print("старое «да» не подтверждает новую заявку")

    class Fake(Telegram):
        def __init__(self, path: Path):
            super().__init__("t", "111", offset_path=path)

        def _api(self, method: str, **params) -> dict:
            if int(params.get("offset", 0)) > 5:
                return {"result": []}
            return {"result": [{"update_id": 5,
                                "message": {"chat": {"id": 111}, "text": "да"}}]}

    offset = tmp / "approvals.offset"
    first_gate = ApprovalGate(Fake(offset), path=tmp / "a1.json")
    first_gate.pending = {"aaa": {"meta": {}, "decision": None}}
    first = first_gate.poll()
    check("первое «да» применено", len(first) == 1 and first[0]["token"] == "aaa")

    second_gate = ApprovalGate(Fake(offset), path=tmp / "a2.json")
    second_gate.pending = {"bbb": {"meta": {}, "decision": None}}
    check("новому процессу старое «да» не достаётся", second_gate.poll() == [])
    check("смещение сохранено на диске",
          offset.read_text(encoding="utf-8").strip() == "6",
          offset.read_text(encoding="utf-8").strip())


def test_limits_gap(tmp: Path) -> None:
    print("пауза на бирже")

    class Fixed:
        def uniform(self, a, b):
            return 90.0

    lim = Limits(tmp / "lim.json")
    lim.mark_action()
    gap = lim.wait_gap({"pacing": {"bid_gap": [90, 90]}}, Fixed())
    check("полный CFG не падает", abs(gap - 90) < 3, f"{gap} с")

    flat = lim.wait_gap({"bid_gap": [90, 90]}, Fixed())
    check("готовый раздел pacing тоже принят", abs(flat - 90) < 3, f"{flat} с")

    lim.data["last_action_ts"] = __import__("time").time() - 30
    left = lim.wait_gap({"pacing": {"bid_gap": [90, 90]}}, Fixed())
    check("остаток 60 при прошедших 30", abs(left - 60) < 3, f"{left} с")


def test_scoring_client() -> None:
    print("заказчик в оценке")
    base = {"title": "нужен бот", "description": "нужно бот " * 40,
            "price": 2000, "offers": 3}

    def client(**patch) -> int:
        r = evaluate({**base, **patch}, {"skills": ["бот"]},
                     {"min_price_rub": 1500})
        return r["axes"]["client"]

    check("buyer_projects=0 → 30", client(buyer_projects=0) == 30, str(client(buyer_projects=0)))
    check("buyer_projects=50 → 85", client(buyer_projects=50) == 85, str(client(buyer_projects=50)))
    check("user_projects_count=50 → 85", client(user_projects_count=50) == 85,
          str(client(user_projects_count=50)))
    check("null → 40 (нет данных)", client(buyer_projects=None) == 40,
          str(client(buyer_projects=None)))
    check("поля нет → 40", client() == 40, str(client()))


def test_live_offer_helpers(tmp: Path) -> None:
    print("отклик: разбор и привязка")
    import live_offer as lo

    rec = {"meta": {"project": "111", "price": 2000}}
    check("поля совпали с одобрением", lo.approval_matches(rec, {"project": "111", "price": 2000}))
    check("другая цена требует нового «да»",
          not lo.approval_matches(rec, {"project": "111", "price": 3000}))
    check("другой проект требует нового «да»",
          not lo.approval_matches(rec, {"project": "222", "price": 2000}))
    check("одобрение без снимка пропускается",
          lo.approval_matches({}, {"project": "1", "price": 1}))

    for bad in ("0", "-1"):
        try:
            lo.positive_int(bad)
            check(f"--hours {bad} отбит", False, "принят")
        except Exception:
            check(f"--hours {bad} отбит", True)
    check("--hours 7 принят", lo.positive_int("7") == 7)

    old_state = lo.STATE
    lo.STATE = tmp / "live_state.json"
    try:
        lo.STATE.write_text('{"tokens": {', encoding="utf-8")
        got = lo.load_state()
        backups = list(tmp.glob("live_state.corrupt-*.json"))
        check("битая очередь не отдана", got == {})
        check("исходные байты сохранены",
              len(backups) == 1 and backups[0].read_text(encoding="utf-8") == '{"tokens": {')
    finally:
        lo.STATE = old_state


def test_market() -> None:
    print("цена с рынка")
    from core.market import choose_price, median_price

    grid = PRICE_OPTIONS_SCRIPTS
    check("медиана четырёх цен", median_price([500, 2000, 2000, 5000]) == 2000,
          str(median_price([500, 2000, 2000, 5000])))
    check("две карточки — не замер", median_price([1000, 9000]) is None)
    check("мусор за границами отброшен", median_price([10, 200, 2000, 3000, 999999]) is None)

    now = time.time()
    fresh = {"telegram бот": {"median": 2250, "measured_at": now}}
    check("медиана 2250 → 2400 в сетке", choose_price(fresh, "telegram бот", grid) == 2400,
          str(choose_price(fresh, "telegram бот", grid)))

    try:
        choose_price({}, "нет такого", grid)
        check("без замера — отказ", False, "вернула цену")
    except KeyError:
        check("без замера — отказ", True)

    stale = {"telegram бот": {"median": 2250, "measured_at": now - 30 * 86400}}
    try:
        choose_price(stale, "telegram бот", grid)
        check("старый замер — отказ", False, "вернула цену")
    except ValueError:
        check("старый замер — отказ", True)

    try:
        choose_price(fresh, "telegram бот", [])
        check("пустая сетка — отказ", False, "вернула цену")
    except ValueError:
        check("пустая сетка — отказ", True)


def test_market_covers_kworks() -> None:
    print("у каждого кворка есть цена")
    from core.market import choose_price, load_measurements

    data = json.loads((BASE / "kworks.json").read_text(encoding="utf-8-sig"))
    market = load_measurements(BASE / "market_prices.json")
    for kw in data["kworks"]:
        query = kw.get("query")
        if not query:
            check(f"{kw['id']}: есть query", False, "поля нет")
            continue
        try:
            price = choose_price(market, query, PRICE_OPTIONS_SCRIPTS)
        except (KeyError, ValueError) as e:
            check(f"{kw['id']}: цена выбрана", False, str(e))
            continue
        check(f"{kw['id']}: {price} ₽ из сетки", price in PRICE_OPTIONS_SCRIPTS, str(price))


def test_package(tmp: Path) -> None:
    print("архив без секретов")
    import package

    check(".env запрещён", package.is_forbidden(Path(".env")))
    check("профиль браузера запрещён",
          package.is_forbidden(Path("chrome-profile/Default/Cookies")))
    check("очередь и журнал запрещены",
          package.is_forbidden(Path("live_state.json"))
          and package.is_forbidden(Path("ledger.jsonl")))
    check("код разрешён", not package.is_forbidden(Path("core/platform.py")))

    leak = tmp / "leak.py"
    # Собираем строку по кускам: литерал с токеном в этом файле сам был бы
    # секретом для package.py, и он справедливо отбил бы сборку.
    leak.write_text(
        "TG_BOT_" + "TOKEN = " + '"' + "123456789" + ":" + "A" * 35 + '"',
        encoding="utf-8")
    check("секрет в тексте файла ловится", bool(package.secrets_in(leak)))
    clean = tmp / "clean.py"
    clean.write_text("VALUE = 1\n", encoding="utf-8")
    check("чистый файл проходит", package.secrets_in(clean) == [])


def test_outbox(tmp: Path) -> None:
    print("очередь отправки")
    from core.outbox import Outbox

    ob = Outbox(tmp / "outbox.json")
    now = time.time()
    first = ob.add("chat", "111", "текст", due_at=now - 1)
    twin = ob.add("chat", "111", "текст", due_at=now - 1)
    check("дубль не создаёт вторую запись", first["id"] == twin["id"])

    later = ob.add("chat", "222", "позже", due_at=now + 3600)
    due_ids = [r["id"] for r in ob.due(now)]
    check("созревшее отдаётся", due_ids == [first["id"]], str(due_ids))
    check("незрелое не отдаётся", later["id"] not in due_ids)

    sent = ob.flush(lambda target, text: True, now=now)
    check("отправлено ровно одно", len(sent) == 1 and sent[0]["status"] == "sent")
    check("повторно не отдаётся", ob.flush(lambda t, x: True, now=now) == [])

    broken = ob.add("chat", "333", "сломается", due_at=now - 1)

    def boom(target, text):
        raise RuntimeError("нет сети")

    ob.flush(boom, now=now)
    check("сбой помечен failed", ob.items[broken["id"]]["status"] == "failed")
    check("запись не потеряна", broken["id"] in ob.items)
    check("пустой текст не ставится", _raises(lambda: ob.add("chat", "1", "  ", due_at=now)))


def _raises(fn) -> bool:
    try:
        fn()
        return False
    except Exception:
        return True


def test_playbook() -> None:
    print("плейбук переписки")
    from agents import playbook

    check("скидка — эскалация", playbook.classify("сделайте скидку")[0] == "escalate")
    check("«дорого» — эскалация", playbook.classify("это дорого")[0] == "escalate")
    check("грубость — эскалация", playbook.classify("ты тупо сделал")[0] == "escalate")
    check("оплата в обход — эскалация",
          playbook.classify("переведу на карту напрямую")[0] == "escalate")
    check("срок — ответ", playbook.classify("какие сроки?")[0] == "deadline")
    check("цена — ответ", playbook.classify("сколько стоит")[0] == "price")
    check("приветствие распознано", playbook.classify("Здравствуйте")[0] == "greeting")
    check("неизвестное — общий ответ", playbook.classify("абракадабра")[0] == "unknown")

    for name, _, _ in playbook.INTENTS:
        text = playbook.template(name, {"price": 2000, "days": 3})
        gate = check_outgoing_text(text, min_chars=20)
        human = check_humanity(text)
        check(f"шаблон {name} проходит фильтры", gate["ok"] and human["ok"],
              str(gate["problems"] or human["issues"]))


def test_chat(tmp: Path) -> None:
    print("переписка")
    from core.outbox import Outbox
    from core.notify import ApprovalGate
    from agents.chat import ChatAgent

    cfg = _cfg()
    noon = _wednesday_noon()

    class FakeTG:
        chat_id = "111"

        def __init__(self):
            self.sent = []

        def send(self, text):
            self.sent.append(text)
            return 1

        def updates(self):
            return []

    tg = FakeTG()
    gate = ApprovalGate(tg, path=tmp / "appr_chat.json")
    ob = Outbox(tmp / "chat.json")
    ledger = Ledger(tmp / "ledger.jsonl")
    agent = ChatAgent(cfg, ob, ledger, gate=gate)

    res = agent.on_incoming("555", "сколько стоит?", meta={"price": 2000, "days": 2},
                            is_new_dialog=True, now=noon)
    check("текст ушёл на рассмотрение", res["action"] == "approval", str(res.get("reason")))
    check("в Telegram доставлено", len(tg.sent) == 1)
    check("в очереди он held", ob.items[res["ids"][0]]["status"] == "held")
    check("без «да» не отправляется", agent.flush(lambda t, x: True, now=noon + 10 ** 6) == [])

    # Человек подтвердил — сообщение освобождается.
    gate.decide(res["approval"], yes=True)
    moved = agent.pull_approvals()
    check("подтверждение применено", moved["approved"] == 1, str(moved))
    check("статус стал pending", ob.items[res["ids"][0]]["status"] == "pending")

    sent = agent.flush(lambda target, text: True, now=noon + 10 ** 6)
    check("после «да» отправлено", len(sent) >= 1, str(len(sent)))
    check("в журнале есть отправка",
          any(json.loads(l)["action"] == "chat.sent"
              for l in (tmp / "ledger.jsonl").read_text(encoding="utf-8").splitlines()))

    # Отказ: текст не уходит вообще.
    res2 = agent.on_incoming("777", "какие сроки?", meta={"price": 2000, "days": 3},
                             is_new_dialog=False, now=noon)
    gate.decide(res2["approval"], yes=False)
    agent.pull_approvals()
    check("отказ не отправляет", ob.items[res2["ids"][0]]["status"] == "failed")

    # Эскалация идёт мимо очереди и мимо подтверждения.
    esc = agent.on_incoming("555", "ну сделайте дешевле", now=noon)
    check("скидка клиенту не отвечается", esc["action"] == "escalate")
    check("эскалация адресована Сэму", ob.items[esc["id"]]["target"] == "sam")


def test_orchestrator(tmp: Path) -> None:
    print("оркестратор")
    from agents.orchestrator import plan_offer, rank, run_once

    cfg = _cfg()
    good = {"id": "1", "title": "Нужен телеграм бот для магазина",
            "description": "Нужно сделать бот. Требования: приём заявок, админка. "
                           "Срок 5 дней. Бюджет 15000. Есть ТЗ. " * 3,
            "price": 5000, "price_limit": 15000, "offers": 2,
            "user_projects_count": 6}
    rich = {"id": "2", "title": "Напишу парсер", "description": "парсер сайта " * 40,
            "price": 20000, "price_limit": 60000, "offers": 1,
            "user_projects_count": 30}
    junk = {"id": "3", "title": "Срочно", "description": "надо",
            "price": 500, "price_limit": 500, "offers": 40,
            "user_projects_count": 0}
    calls = {"id": "4", "title": "Поиск клиентов на разработку сайтов",
             "description": "Нужны холодные звонки и обзвон базы. Оплата за лид. " * 3,
             "price": 20000, "price_limit": 60000, "offers": 1,
             "user_projects_count": 50}
    stream = {"id": "5", "title": "Запуск прямой трансляции на YouTube",
              "description": "Нужно настроить OBS и запустить трансляцию, " * 3,
              "price": 2000, "price_limit": 6000, "offers": 0,
              "user_projects_count": 9}

    ranked = rank([good, rich, junk, calls, stream], cfg)
    ids = [p["id"] for p in ranked]
    check("мусор не попал в отбор", "3" not in ids, str(ids))
    check("звонки не попали в отбор", "4" not in ids, str(ids))
    check("трансляция не попала в отбор", "5" not in ids, str(ids))
    check("порядок по баллу", ranked[0]["score"] >= ranked[-1]["score"])

    plan = plan_offer(good, cfg)
    check("цена не выше потолка", plan["price"] <= 15000, str(plan["price"]))
    check("цена не ниже пола", plan["price"] >= cfg["policy"]["min_price_rub"], str(plan["price"]))
    check("срок минимум день", plan["days"] >= 1, str(plan["days"]))
    check("часы в разумных границах", 1 <= plan["hours"] <= 40, str(plan["hours"]))

    check("нет цены — отказ", _raises(lambda: plan_offer({"id": "4", "price": 0}, cfg)))

    from core.capability import classify
    seo = classify({"title": "Нужен ТОП-3 в яндексе",
                    "description": "Вывести сайт в топ по поисковым запросам, нужна оптимизация"})
    check("SEO не считается работой файлами", seo["kind"] == "human", seo["why"])

    # Правило Сэма: доступ клиент выдаёт сам после одобрения отклика.
    # Значит доступ не повод отсеивать заказ, а повод пометить его.
    access = classify({"title": "Аудит кабинета маркетплейса",
                       "description": "Нужен разбор кабинета, доступ к аккаунту выдам после старта"})
    check("доступ не делает заказ человеческим", access["kind"] == "ai_full", access["why"])
    check("доступ помечается отдельно", access.get("needs_access") is True)

    res = run_once(cfg, scan=lambda: [good, rich, junk],
                   prepare=lambda project, plan: f"tok-{project['id']}")
    check("готово не меньше одного", len(res["prepared"]) >= 1, str(res["prepared"]))
    check("отсканировано всё", res["scanned"] == 3)

    empty = run_once(cfg, scan=lambda: [good], prepare=lambda p, plan: None)
    check("пустая подготовка не ломает цикл", empty["prepared"] == [] and empty["skipped"])


def _cfg() -> dict:
    import yaml
    return yaml.safe_load((BASE / "config.yaml").read_text(encoding="utf-8"))


def _wednesday_noon() -> float:
    from datetime import datetime
    return datetime(2026, 11, 25, 12, 0).timestamp()      # среда, рабочее окно


def test_uniqueness() -> None:
    print("уникальность текста")
    from core.uniqueness import check as uni_check, load_corpus, overlap

    offer_a = ("Соберу парсер под ваш сайт и отдам рабочий скрипт. Внутри настройки, "
               "запуск одной командой, выгрузка в таблицу и короткая инструкция. "
               "Каталог с фильтрами беру за два-три дня. Пришлите ссылку и список полей.")
    offer_b = ("Сделаю таблицу, которая считает сама. Сводные, формулы, фильтры, "
               "поиск и подстановка данных. Пример: свод отчётов из нескольких файлов. "
               "От вас нужны файлы с данными и описание, что должно получиться.")

    same = uni_check(offer_a, [offer_a])
    check("точный повтор отбит", not same["ok"], f"{same['max_overlap']}")
    near = uni_check(offer_a, [offer_a.replace("Соберу", "Сделаю")])
    check("почти повтор тоже отбит", not near["ok"], f"{near['max_overlap']}")
    other = uni_check(offer_b, [offer_a])
    check("другой текст проходит", other["ok"], f"{other['max_overlap']}")
    empty = uni_check(offer_b, [])
    check("пустой корпус не мешает", empty["ok"])

    check("пересечение считается", overlap(offer_a, offer_a) == 1.0)
    check("у короткой фразы нет ложных совпадений",
          overlap("Да, сделаю", offer_a) < 0.35)

    tmp_offers = tmp_path = Path(tempfile.mkdtemp())
    (tmp_offers / "1.txt").write_text(offer_a, encoding="utf-8")
    (tmp_offers / "2.txt").write_text(offer_b, encoding="utf-8")
    class Box:
        items = {"x": {"status": "sent", "text": "готово, файл приложил"}}
    corpus = load_corpus(tmp_offers, Box())
    check("корпус собрал отклики и отправленное", len(corpus) == 3, str(len(corpus)))
    without_self = load_corpus(tmp_offers, Box(), exclude=tmp_offers / "1.txt")
    check("свой файл из корпуса исключён", len(without_self) == 2, str(len(without_self)))


def test_ai_marks() -> None:
    print("признаки машинного текста")
    from core.style_guard import check as ai

    clean = ("Соберу парсер под ваш сайт. Скину скрипт с настройками и инструкцией, "
             "запуск одной командой. Каталог с фильтрами беру за два дня. "
             "Пришлите ссылку и список полей, скажу точнее.")
    r = ai(clean)
    check("живой текст проходит", r["ok"], f"{r['score']} {r['found']}")

    for bad, why in (
        ("Сделаю быстро — и качественно.", "длинное тире"),
        ("Это не просто сайт, а целая система.", "«не X, а Y»"),
        ("Важно отметить, что сроки сжатые.", "«важно отметить»"),
        ("Таким образом, задача решается.", "«таким образом»"),
        ("Данный подход является эффективным.", "канцелярит"),
        ("Давайте обсудим детали.", "«давайте»"),
    ):
        r = ai(bad)
        check(f"ловит: {why}", not r["ok"], str(r["found"]))

    r = ai("")
    check("пустой текст не проходит", not r["ok"])

    # Мягкие маркеры по одному допустимы, пачкой — нет.
    one = ai("Этот вариант позволяет сэкономить время.")
    check("один мягкий маркер не блокирует", one["ok"], str(one["found"]))
    many = ai("Данный вариант является эффективным и позволяет обеспечить комплексный "
              "подход, а также представляет собой инновационное решение в области "
              "оптимизации процессов.")
    check("пачка мягких блокирует", not many["ok"], f"{many['score']} {many['found']}")


def test_send_ui() -> None:
    print("отправка доказана запросом")
    from transport.send_ui import judge

    ok = judge([{"method": "POST", "url": "https://kwork.ru/api/inboxCreate",
                 "status": 200, "body": '{"success":true}'}])
    check("POST 200 считается отправкой", ok.ok, ok.reason)

    nothing = judge([])
    check("тишина в сети — не отправка", not nothing.ok, nothing.reason)

    failed = judge([{"method": "POST", "url": "https://kwork.ru/api/x",
                     "status": 403, "body": "limit"}])
    check("POST 403 — отказ", not failed.ok and "403" in failed.reason, failed.reason)

    foreign = judge([{"method": "POST", "url": "https://mc.yandex.com/watch",
                      "status": 200, "body": ""}])
    check("метрика не считается отправкой", not foreign.ok, foreign.reason)

    get_only = judge([{"method": "GET", "url": "https://kwork.ru/api/inbox",
                       "status": 200, "body": ""}])
    check("GET не считается отправкой", not get_only.ok, get_only.reason)


def main() -> int:
    with tempfile.TemporaryDirectory() as d:
        tmp = Path(d)
        test_ledger(tmp)
        test_grants(tmp)
        test_scoring()
        test_gates(tmp)
        test_platform()
        test_locks(tmp)
        test_grant_release(tmp)
        test_notify_chat(tmp)
        test_notify_offset(tmp)
        test_limits_gap(tmp)
        test_scoring_client()
        test_live_offer_helpers(tmp)
        test_market()
        if (BASE / "kworks.json").exists():
            test_market_covers_kworks()
        else:
            print("кворки: kworks.json нет, тест пропущен")
        test_package(tmp)
        test_outbox(tmp)
        test_playbook()
        test_chat(tmp)
        test_orchestrator(tmp)
        test_uniqueness()
        test_ai_marks()
        test_send_ui()

    print()
    if FAILS:
        print("ПРОВАЛ:", ", ".join(FAILS))
        return 1
    print("ВСЁ ПРОШЛО")
    return 0


if __name__ == "__main__":
    sys.exit(main())
