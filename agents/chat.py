"""Переписка: прочитать, решить, поставить в очередь.

Порядок жёсткий и один: намерение → эскалация или ответ → фильтры текста →
расписание `humanize` → очередь. Отправки здесь нет вообще: очередь отдаёт
сообщения транспорту отдельным вызовом `flush`, поэтому решение и отправка
разведены во времени так же, как у живого человека.
"""
from __future__ import annotations

from core.style_guard import check as check_ai
from core.gates import check_outgoing_text
from core.humanity import check as check_humanity
from core.humanize import schedule
from core.uniqueness import check as check_unique
from agents import playbook

SAFE_FALLBACK = "Понял вас. Уточню детали и вернусь с ответом."


class ChatAgent:
    def __init__(self, cfg: dict, outbox, ledger=None, escalate_target: str = "sam",
                 corpus=None, gate=None):
        self.cfg = cfg
        self.outbox = outbox
        self.ledger = ledger
        self.escalate_target = escalate_target
        # `corpus` — список уже отправленного. Функция или список: при вызове
        # берётся свежий срез, чтобы только что отправленное тоже учитывалось.
        self.corpus = corpus
        # `gate` — ApprovalGate. Если он есть, ни один текст не уходит клиенту
        # без решения человека: очередь держит запись в статусе held.
        self.gate = gate

    # ── входящее сообщение ────────────────────────────────────────────────
    def on_incoming(self, project: str, text: str, meta: dict | None = None,
                    last_message_ts: float | None = None,
                    is_new_dialog: bool = False, now: float | None = None,
                    rng=None) -> dict:
        intent, why = playbook.classify(text)

        if intent == "escalate":
            moment = now if now is not None else __import__("time").time()
            rec = self.outbox.add(
                "escalation", self.escalate_target,
                f"Заказ {project}: {why}\n\n{text.strip()[:600]}",
                due_at=moment,
                meta={"project": project, "reason": why, "client_text": text[:600]},
            )
            self._log("chat.escalated", project, reason=why, outbox=rec["id"])
            return {"action": "escalate", "reason": why, "id": rec["id"],
                    "intent": intent}

        reply = playbook.template(intent, meta)
        if playbook.greeting_needed(is_new_dialog, self._hours_since(last_message_ts, now)):
            reply = self._with_greeting(reply)

        problems = self._text_problems(reply)
        if problems:
            reply = SAFE_FALLBACK
            problems = self._text_problems(reply)
            if problems:
                self._log("chat.blocked", project, reason="; ".join(problems))
                return {"action": "blocked", "reason": "; ".join(problems),
                        "intent": intent}

        plan = schedule(self.cfg, reply, last_message_ts, now=now, rng=rng)
        chunks = plan["chunks"] or [reply]

        # Правило Сэма 24.11: текст уходит в Telegram на рассмотрение, и только
        # после «да» попадает в очередь. Без подтверждения он лежит в held.
        approval_token = None
        if self.gate is not None:
            approval_token = self.gate.request(
                "СООБЩЕНИЕ КЛИЕНТУ",
                f"заказ {project} · {intent}",
                "\n\n".join(chunks),
                project=str(project), intent=intent, chunks=len(chunks),
            )

        ids = []
        for i, chunk in enumerate(chunks):
            rec = self.outbox.add(
                "chat", project, chunk,
                due_at=plan["due_at"] + i * 7.0,      # второе сообщение через пару секунд
                meta={"intent": intent, "index": i, "count": len(chunks),
                      "approval": approval_token},
            )
            if approval_token:
                self.outbox.mark(rec["id"], "held")
            ids.append(rec["id"])

        self._log("chat.queued", project, intent=intent, due_at=plan["due_at"],
                  chunks=len(chunks), approval=approval_token)
        return {"action": "approval" if approval_token else "queue",
                "intent": intent, "ids": ids, "approval": approval_token,
                "due_at": plan["due_at"], "delay_sec": plan["delay_sec"],
                "kind": plan["kind"], "chunks": chunks}

    # ── подтверждение человеком ───────────────────────────────────────────
    def pull_approvals(self) -> dict:
        """Читает решения человека и отпускает подтверждённые сообщения.

        Ничего не отправляет: только переводит held → pending либо в отмену.
        """
        if self.gate is None:
            return {"approved": 0, "rejected": 0}
        approved = rejected = 0
        try:
            decisions = self.gate.poll()
        except Exception as e:
            self._log("chat.approval_offline", "-", error=str(e)[:120])
            decisions = []

        # poll читает Telegram. Решение могло прийти и через CLI (`approve`),
        # поэтому смотрим ещё и в pending самого шлюза.
        known = {d["token"] for d in decisions}
        for token, rec in list(self.gate.pending.items()):
            if token in known:
                continue
            if rec.get("decision") in ("yes", "no"):
                decisions.append({"token": token, **rec})

        for decision in decisions:
            token = decision["token"]
            for rec in self.outbox.items.values():
                if rec.get("meta", {}).get("approval") != token:
                    continue
                if decision["decision"] == "yes":
                    rec["status"] = "pending"
                    approved += 1
                else:
                    rec["status"] = "failed"
                    rec["note"] = f"отклонено человеком: {decision['decision']}"
                    rejected += 1
        if approved or rejected:
            self.outbox._save()
            self._log("chat.approvals_applied", "-", approved=approved, rejected=rejected)
        return {"approved": approved, "rejected": rejected}

    # ── отправка созревшего ───────────────────────────────────────────────
    def flush(self, sender, now: float | None = None, limit: int = 10) -> list[dict]:
        """Отдать транспорту то, что уже созрело. `sender(target, text) -> bool`."""
        sent = self.outbox.flush(sender, now=now, limit=limit)
        for rec in sent:
            self._log("chat.sent", rec["target"], outbox=rec["id"], kind=rec["kind"])
        return sent

    # ── служебное ─────────────────────────────────────────────────────────
    def _text_problems(self, text: str) -> list[str]:
        # Для реплики в чате граница объёма своя: 120 символов это отклик,
        # а не ответ на «сколько стоит».
        problems = list(check_outgoing_text(text, min_chars=20)["problems"])

        marks = check_ai(text)
        if not marks["ok"]:
            problems.append("признаки машинного текста: " + ", ".join(marks["found"][:4]))

        human = check_humanity(text)
        if not human["ok"]:
            problems.append(f"человечность {human['score']}/100: " + "; ".join(human["issues"][:2]))

        corpus = self._corpus()
        if corpus:
            uni = check_unique(text, corpus)
            if not uni["ok"]:
                problems.extend(uni["problems"])
        return problems

    def _corpus(self) -> list[str]:
        if self.corpus is None:
            return []
        if callable(self.corpus):
            try:
                return list(self.corpus() or [])
            except Exception:
                return []
        return list(self.corpus)

    @staticmethod
    def _hours_since(last_message_ts: float | None, now: float | None) -> float | None:
        if last_message_ts is None:
            return None
        moment = now if now is not None else __import__("time").time()
        return (moment - last_message_ts) / 3600

    @staticmethod
    def _with_greeting(reply: str) -> str:
        if reply.lower().startswith(("здравствуй", "привет", "добрый", "доброе")):
            return reply
        return "Здравствуйте! " + reply

    def _log(self, event: str, target: str, **payload) -> None:
        if self.ledger is not None:
            self.ledger.append("agent", event, str(target), **payload)
