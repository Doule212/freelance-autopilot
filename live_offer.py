"""Боевой шлюз: предложение уходит только после «да» в Telegram.

    python live_offer.py prepare --project 3275036 --price 30000 --days 7
    python live_offer.py send --wait 600

prepare  — отправляет точный текст в Telegram, ждёт решения человека.
send     — проверяет ответ, и только при «да» открывает браузер и отправляет.

Ничего не уходит на площадку без явного «да <token>» в чате.
"""
from __future__ import annotations

import argparse
import json
import sys
import time
from pathlib import Path

import yaml

from core.gates import check_outgoing_text
from core.grants import GrantDenied, GrantStore
from core.humanity import check as check_humanity
from core.ledger import Ledger
from core.limits import Limits
from core.locks import FileLock
from core.notify import ApprovalGate, Telegram
from transport.api import KworkClient, project_row

try:
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
except (AttributeError, ValueError):
    pass

BASE = Path(__file__).parent
CFG = yaml.safe_load((BASE / "config.yaml").read_text(encoding="utf-8"))
STATE = BASE / "live_state.json"
LEDGER = Ledger(BASE / "ledger.jsonl")


def load_state() -> dict:
    """Очередь подготовленных откликов: токен -> запись.

    Раньше здесь лежала одна запись, и второй prepare затирал первый.
    Теперь их может висеть сколько угодно, а send берёт нужный по токену.
    """
    if not STATE.exists():
        return {}
    try:
        data = json.loads(STATE.read_text(encoding="utf-8"))
    except OSError:
        return {}
    except json.JSONDecodeError as e:
        # Битый файл нельзя просто выбросить: следующая запись затрёт байты,
        # по которым видно, что именно подтверждали.
        backup = STATE.with_suffix(f".corrupt-{int(time.time())}.json")
        try:
            backup.write_bytes(STATE.read_bytes())
        except OSError:
            pass
        print(f"очередь повреждена: {e}")
        print(f"исходные байты сохранены: {backup.name}")
        return {}
    if "tokens" in data:
        return data["tokens"]
    if "token" in data:                    # старый формат
        return {data["token"]: data}
    return {}


def save_state(tokens: dict) -> None:
    STATE.write_text(json.dumps({"tokens": tokens}, ensure_ascii=False, indent=2),
                     encoding="utf-8")


def env() -> dict:
    data = {}
    for line in (BASE / ".env").read_text(encoding="utf-8-sig").splitlines():
        line = line.strip().lstrip("\ufeff")
        if not line or line.startswith("#") or "=" not in line:
            continue
        k, v = line.split("=", 1)
        data[k.strip()] = v.strip()
    return data


def gate() -> ApprovalGate:
    e = env()
    return ApprovalGate(
        Telegram(e["TG_BOT_TOKEN"], e["TG_CHAT_ID"],
                 offset_path=BASE / "approvals.offset"),
        path=BASE / "approvals.json")


def project_title(pid: str) -> str:
    c = KworkClient(token_file=BASE / ".kwork_token.json")
    c._load_token()
    try:
        return project_row(c.get_project(int(pid)))["title"]
    finally:
        c.close()


def cmd_prepare(args: argparse.Namespace) -> int:
    text = Path(args.text).read_text(encoding="utf-8").strip()
    title = project_title(args.project)

    lim = Limits(BASE / "limits.json")
    ok, why = lim.can_offer()
    if not ok:
        print("отклик не готовится:", why)
        return 9

    # оценка заказа теми же осями, что и в сканере: без неё отклик не готовится.
    # Считаем по цене, которую я называю, а не по нижней планке заказчика:
    # у заказа бывает вилка 500-1500, и настоящий бюджет это верхняя граница.
    from core.scoring import evaluate
    from transport.api import project_row
    c = KworkClient(token_file=BASE / ".kwork_token.json")
    c._load_token()
    try:
        row = project_row(c.get_project(int(args.project)))
    finally:
        c.close()

    ceiling = row["price_limit"] or row["price"] or 0
    floor = int(CFG["policy"]["min_price_rub"])
    if args.price > ceiling:
        print(f"цена {args.price} выше потолка заказчика {ceiling} - отклик не готовится")
        return 11
    if args.price < floor:
        print(f"цена {args.price} ниже моего пола {floor} - отклик не готовится")
        return 12

    verdict = evaluate({**row, "price": args.price, "est_hours": args.hours},
                       CFG["persona"], CFG["policy"])
    print(f"оценка заказа: {verdict['total']} балл, {verdict['verdict']} ({verdict['reason']})")
    if verdict["verdict"] == "skip":
        if not args.force:
            print("отклик отменён: заказ не проходит по очкам")
            print("обойти можно только решением человека: --force, причина останется в журнале")
            return 10
        print("ПЕРЕОПРЕДЕЛЕНО человеком: заказ не проходит по очкам, отклик всё равно готовится")
        LEDGER.append("sam", "offer.overridden", args.project,
                      score=verdict["total"], reason=verdict["reason"], price=args.price)

    # Маркеры машинного текста: жёсткие блокируют, мягкие складываются в балл.
    from core.style_guard import check as check_ai

    marks = check_ai(text)
    print(f"машинность: {marks['score']}/100, найдено: {marks['found'] or 'ничего'}")
    if not marks["ok"]:
        print("текст содержит признаки генерации, на площадку не пойдёт:")
        for m in marks["found"][:6]:
            print("  -", m)
        return 18

    check = check_outgoing_text(text)
    if not check["ok"]:
        print("текст не прошёл проверку:")
        for p in check["problems"]:
            print("  -", p)
        return 6

    human = check_humanity(text)
    print(f"человечность: {human['score']}/100 ({human['verdict']})")
    if not human["ok"]:
        print("текст выглядит машинным, на площадку не пойдёт:")
        for p in human["issues"]:
            print("  -", p)
        return 7

    # Уникальность: двадцать девять откликов одним текстом — это палево.
    from core.outbox import Outbox as _Outbox
    from core.uniqueness import check as check_unique, load_corpus

    _box = _Outbox(BASE / "outbox.json")
    corpus = load_corpus(BASE / "offers", _box, exclude=Path(args.text))
    uni = check_unique(text, corpus)
    print(f"уникальность: {uni['max_overlap']:.0%} пересечения, порог {uni['threshold']:.0%}")
    if not uni["ok"]:
        print("текст повторяет уже отправленное:")
        for p in uni["problems"]:
            print("  -", p)
        return 17

    tok = gate().request(
        "ПРЕДЛОЖЕНИЕ",
        f"{title} — {args.price} ₽ / {args.days} дн.",
        text,
        project=args.project, price=args.price, days=args.days, title=title,
    )
    tokens = load_state()
    tokens[tok] = {
        "token": tok, "project": args.project, "price": args.price,
        "days": args.days, "hours": args.hours, "title": title, "text": text,
    }
    save_state(tokens)

    LEDGER.append("agent", "offer.prepared", args.project,
                  price=args.price, days=args.days, token=tok)
    delivered = (gate().pending.get(tok) or {}).get("delivered")
    print("token:", tok, "| доставлено в Telegram:", "да" if delivered else "НЕТ")
    if delivered:
        print("ответь в Telegram:  да", tok)
    else:
        print("Telegram недоступен с этой машины.")
        print("подтверди в терминале:  python live_offer.py approve --token", tok, "--yes")
    return 0


def cmd_approve(args: argparse.Namespace) -> int:
    """Подтверждение без Telegram, когда API недоступен."""
    g = gate()
    ok = g.decide(args.token, yes=bool(args.yes))
    if not ok:
        print("нет такого токена:", args.token)
        return 1
    print("решение сохранено:", "да" if args.yes else "нет", "|", args.token)
    LEDGER.append("sam", "offer.approved" if args.yes else "offer.rejected",
                  args.token, channel="cli")
    return 0


def _has_offer(pid: str) -> bool:
    c = KworkClient(token_file=BASE / ".kwork_token.json")
    c._load_token()
    try:
        row = c.get_project(int(pid))
        return bool(row.get("has_offer")) or bool(row.get("already_work"))
    finally:
        c.close()


def approval_matches(rec: dict, st: dict) -> bool:
    """«Да» относится к тем полям, что стоят в очереди.

    Одобрение хранит снимок проекта и цены. Если очередь поменяли после
    подтверждения, это уже другая сделка и нужно новое «да».
    """
    meta = (rec or {}).get("meta") or {}
    if not meta:
        return True
    if str(meta.get("project", "")) != str(st.get("project", "")):
        return False
    try:
        return int(meta.get("price", -1)) == int(st.get("price", -2))
    except (TypeError, ValueError):
        return False


def cmd_send(args: argparse.Namespace) -> int:
    tokens = load_state()
    if not tokens:
        print("нет подготовленных откликов — сначала prepare")
        return 1

    if args.token:
        if args.token not in tokens:
            print("нет такого токена в очереди:", args.token)
            print("в очереди:", ", ".join(tokens))
            return 1
        queue = {args.token: tokens[args.token]}
    elif len(tokens) == 1 or args.all:
        queue = tokens
    else:
        # Молча отправить всё — это несколько денежных действий подряд.
        print("в очереди несколько заявок, укажи токен (--token) или --all:")
        for k, v in tokens.items():
            print(f"  {k}  заказ {v['project']}  {v['price']} ₽  {v.get('title', '')[:50]}")
        return 1

    lock = FileLock(BASE / "send.lock")
    if not lock.acquire():
        print("замок отправки занят: другой процесс уже работает с откликами")
        return 13

    print("в очереди:", ", ".join(f"{k} (заказ {v['project']})" for k, v in queue.items()))
    rc = 0
    try:
        for tok, st in queue.items():
            code = _send_one(st, args.wait)
            if code in (0, 3):          # отправлено либо человек отказал
                tokens.pop(tok, None)
                save_state(tokens)
            rc = code if code != 0 else rc
    finally:
        lock.release()
    return rc


def _send_one(st: dict, wait: int) -> int:
    g = gate()
    tok = st["token"]

    print(f"[{tok}] заказ {st['project']}, {st['price']} ₽ — жду решение…")
    deadline = time.time() + wait
    decision = None
    while time.time() < deadline:
        try:
            found = g.poll()
        except Exception as e:          # сеть — не повод падать
            print("сеть:", e)
            found = []
        for d in found:
            if d["token"] == tok:
                decision = d["decision"]
                break
        if decision:
            break
        rec = g.pending.get(tok) or {}
        if rec.get("decision"):
            decision = rec["decision"]
            break
        time.sleep(4)

    if not decision:
        print("  решение не пришло за", wait, "сек — ничего не отправлено")
        return 2
    if decision != "yes":
        print("  отказ получен — ничего не отправлено")
        LEDGER.append("sam", "offer.rejected", st["project"], token=tok)
        return 3

    if not approval_matches(g.pending.get(tok) or {}, st):
        print("  согласовано другое: проект или цена изменились после «да»")
        print("  нужно новое подтверждение теми же полями")
        LEDGER.append("agent", "offer.blocked", st["project"], reason="approval_mismatch")
        return 9

    LEDGER.append("sam", "offer.approved", st["project"],
                  token=tok, price=st["price"])

    grants = GrantStore(BASE / "grants.json")
    ok, why = grants.check("offer", int(st["price"]))
    if not ok:
        print("нет разрешения на отклик:", why)
        LEDGER.append("agent", "offer.blocked", st["project"], reason=why)
        return 6

    # Существующий отклик — не подтверждение новой операции, а запрет на неё.
    try:
        if _has_offer(st["project"]):
            print("  по проекту уже есть отклик — повторная отправка запрещена")
            LEDGER.append("agent", "offer.blocked", st["project"], reason="already_offer")
            return 8
    except Exception as e:
        print("  не смог проверить отклик через API:", e)
        LEDGER.append("agent", "offer.blocked", st["project"], reason="api_unreachable")
        return 12

    from transport import offer as offer_mod
    from transport.browser import BrowserTransport

    lim = Limits(BASE / "limits.json")
    gap = lim.wait_gap(CFG)
    if gap > 0:
        print(f"пауза перед действием: {gap} с")
        time.sleep(min(gap, 150))

    try:
        with BrowserTransport(CFG["profile"]["port"]) as br:
            page = br.page
            offer_mod.open_form(page, st["project"])
            filled = offer_mod.fill(page, st["title"], st["text"], st["price"], st["days"])
            print("форма заполнена:", json.dumps(filled, ensure_ascii=False))

            if filled["description_len"] < 80 or str(filled["price"]) != str(st["price"]):
                print("заполнение не сошлось — отправку отменяю")
                LEDGER.append("agent", "offer.aborted", st["project"],
                              reason="fill_mismatch", filled=filled)
                return 4

            # Грант списывается ровно перед кликом: любой отказ до этой строки
            # не стоит ни рубля и ни одной попытки.
            grants.consume("offer", int(st["price"]), note=f"offer {st['project']}")
            sent = offer_mod.submit(page)

            if not sent:
                grants.release("offer", int(st["price"]))
                print("кнопка не нажалась — отправки не было, грант возвращён")
                LEDGER.append("agent", "offer.aborted", st["project"],
                              reason="submit_not_clicked")
                return 4

            print("кнопка отправки нажата:", sent)
            time.sleep(3)
    except Exception as e:
        # Если сбой случился после клика, исход неизвестен — грант не трогаем.
        print("  сбой на форме:", e)
        LEDGER.append("agent", "offer.failed", st["project"], reason=str(e)[:120])
        return 14

    # Ответ API приходит с задержкой: у 3275093 has_offer стал True только
    # через пару минут после клика. Ждём до минуты, прежде чем объявить неизвестность.
    ok, check_err = False, ""
    for attempt in range(6):
        try:
            ok, check_err = _has_offer(st["project"]), ""
        except Exception as e:
            ok, check_err = False, str(e)[:120]
        if ok:
            break
        time.sleep(10)
    print("проверка через API, has_offer:", ok, check_err)

    if ok:
        lim.register_offer()
        LEDGER.append("agent", "offer.submitted", st["project"],
                      price=st["price"], days=st["days"], verified=True)
        return 0

    LEDGER.append("agent", "offer.unverified", st["project"],
                  price=st["price"], days=st["days"], verified=False,
                  reason=check_err or "ответ API без отклика")
    print("  исход неизвестен: запрос мог уйти. статус «требует сверки»,")
    print("  грант не возвращён. сверь проект в кабинете перед повтором.")
    return 5


def positive_int(raw: str) -> int:
    """Часы: только положительное целое. 0 и -1 ломали оценку бюджета."""
    try:
        value = int(raw)
    except ValueError:
        raise argparse.ArgumentTypeError(f"не целое число: {raw!r}")
    if value <= 0:
        raise argparse.ArgumentTypeError("часы должны быть больше нуля")
    return value


def main() -> int:
    ap = argparse.ArgumentParser()
    sub = ap.add_subparsers(dest="cmd", required=True)

    p = sub.add_parser("prepare")
    p.add_argument("--project", required=True)
    p.add_argument("--price", type=int, required=True)
    p.add_argument("--days", type=int, required=True)
    p.add_argument("--hours", type=positive_int, default=4,
                   help="сколько часов моей работы реально уйдёт на заказ")
    p.add_argument("--text", default="offer_text.txt")
    p.add_argument("--force", action="store_true",
                   help="готовить отклик даже при вердикте skip; причина пишется в журнал")
    p.set_defaults(fn=cmd_prepare)

    a = sub.add_parser("approve")
    a.add_argument("--token", required=True)
    grp = a.add_mutually_exclusive_group(required=True)
    grp.add_argument("--yes", action="store_true")
    grp.add_argument("--no", action="store_true")
    a.set_defaults(fn=cmd_approve)

    s = sub.add_parser("send")
    s.add_argument("--wait", type=int, default=600)
    s.add_argument("--token", default=None,
                   help="какой отклик отправлять; без него — единственный в очереди")
    s.add_argument("--all", action="store_true",
                   help="отправить все заявки очереди подряд")
    s.set_defaults(fn=cmd_send)

    args = ap.parse_args()
    return args.fn(args)


if __name__ == "__main__":
    sys.exit(main())
