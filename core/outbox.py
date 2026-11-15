"""Очередь исходящих: решение принимается сразу, отправка идёт по расписанию.

Инвариант проекта: ни одного сообщения клиенту в обход очереди. Поэтому все
сообщения сначала ложатся сюда с моментом `due_at`, и только `flush` отдаёт их
транспорту. Запись атомарная: файл пишется во временный и подменяется целиком,
чтобы обрыв не оставил половину JSON.
"""
import json
import os
import secrets
import time
from pathlib import Path

KINDS = ("chat", "offer", "escalation")
STATUSES = ("pending", "sent", "failed", "held")


class Outbox:
    def __init__(self, path: str | Path = "outbox.json"):
        self.path = Path(path)
        self.items: dict[str, dict] = {}
        self._load()

    # ── хранение ──────────────────────────────────────────────────────────
    def _load(self) -> None:
        if not self.path.exists():
            return
        try:
            self.items = json.loads(self.path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            # Битый файл не выбрасываем: без него непонятно, что уже обещали.
            backup = self.path.with_suffix(f".corrupt-{int(time.time())}.json")
            try:
                backup.write_bytes(self.path.read_bytes())
            except OSError:
                pass
            self.items = {}

    def _save(self) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        tmp = self.path.with_suffix(".tmp")
        tmp.write_text(json.dumps(self.items, ensure_ascii=False, indent=2),
                       encoding="utf-8")
        os.replace(tmp, self.path)

    # ── очередь ───────────────────────────────────────────────────────────
    def add(self, kind: str, target: str, text: str, due_at: float,
            meta: dict | None = None) -> dict:
        if kind not in KINDS:
            raise ValueError(f"неизвестный тип сообщения: {kind}")
        if not text.strip():
            raise ValueError("пустой текст в очередь не ставится")

        # Дубль того же текста тому же адресату не создаёт вторую отправку.
        for rec in self.items.values():
            if (rec["status"] == "pending" and rec["kind"] == kind
                    and rec["target"] == target and rec["text"] == text):
                return rec

        rec = {
            "id": secrets.token_hex(4),
            "kind": kind, "target": str(target), "text": text,
            "due_at": float(due_at), "created": time.time(),
            "status": "pending", "attempts": 0, "note": "",
            "meta": meta or {},
        }
        self.items[rec["id"]] = rec
        self._save()
        return rec

    def due(self, now: float | None = None) -> list[dict]:
        now = time.time() if now is None else now
        ready = [r for r in self.items.values()
                 if r["status"] == "pending" and r["due_at"] <= now]
        return sorted(ready, key=lambda r: r["due_at"])

    def pending_for(self, target: str) -> list[dict]:
        return [r for r in self.items.values()
                if r["status"] == "pending" and r["target"] == str(target)]

    def mark(self, rec_id: str, status: str, note: str = "") -> dict:
        if status not in STATUSES:
            raise ValueError(f"неизвестный статус: {status}")
        rec = self.items.get(rec_id)
        if not rec:
            raise KeyError(f"нет записи {rec_id}")
        rec["status"] = status
        rec["note"] = note
        rec["updated"] = time.time()
        if status == "sent":
            rec["sent_at"] = time.time()
            rec["attempts"] = int(rec.get("attempts", 0)) + 1
        elif status == "failed":
            rec["attempts"] = int(rec.get("attempts", 0)) + 1
        self._save()
        return rec

    def flush(self, sender, now: float | None = None, limit: int = 10) -> list[dict]:
        """Отдать созревшее транспорту. `sender(target, text) -> bool`.

        Транспорт решает, как отправлять; очередь решает, что и когда.
        Ошибка отправки переводит запись в `failed`, а не теряет её.
        """
        sent: list[dict] = []
        for rec in self.due(now)[:limit]:
            try:
                ok = bool(sender(rec["target"], rec["text"]))
            except Exception as e:                 # транспорт не должен ронять цикл
                self.mark(rec["id"], "failed", f"{type(e).__name__}: {e}")
                continue
            if ok:
                self.mark(rec["id"], "sent")
                sent.append(self.items[rec["id"]])
            else:
                self.mark(rec["id"], "failed", "транспорт вернул отказ")
        return sent

    def stats(self) -> dict:
        out = {s: 0 for s in STATUSES}
        for rec in self.items.values():
            out[rec["status"]] = out.get(rec["status"], 0) + 1
        return out
