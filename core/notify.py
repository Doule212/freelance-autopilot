"""Telegram: отправка, приём и ворота одобрения по точному тексту.

Идея ворот — из simonether/kwork-mcp: агент отправляет на площадку только
после «да» на конкретный текст, а не после общего «продолжай».
Решение принимает человек, агент лишь фиксирует.
"""
import json
import secrets
import time
import urllib.parse
import urllib.request
from pathlib import Path


class Telegram:
    def __init__(self, token: str, chat_id: str | int,
                 offset_path: str | Path | None = None):
        self.token = token
        self.chat_id = str(chat_id)
        self.offset_path = Path(offset_path) if offset_path else None
        # Смещение живёт на диске: без него новый процесс снова читает все
        # старые сообщения и старое «да» подтверждает новую заявку.
        self._offset = 0
        if self.offset_path and self.offset_path.exists():
            try:
                self._offset = int(self.offset_path.read_text(encoding="utf-8").strip() or 0)
            except (OSError, ValueError):
                self._offset = 0

    def _save_offset(self) -> None:
        if not self.offset_path:
            return
        try:
            self.offset_path.write_text(str(self._offset), encoding="utf-8")
        except OSError:
            pass

    def _api(self, method: str, **params) -> dict:
        url = f"https://api.telegram.org/bot{self.token}/{method}"
        if params:
            url += "?" + urllib.parse.urlencode(params)
        last: Exception | None = None
        for attempt in range(3):
            try:
                with urllib.request.urlopen(url, timeout=20) as r:
                    return json.loads(r.read().decode())
            except Exception as e:      # сеть рвётся, это норма на длинном опросе
                last = e
                time.sleep(1.5 * (attempt + 1))
        raise ConnectionError(f"telegram {method}: {last}")

    def send(self, text: str) -> int | None:
        try:
            res = self._api("sendMessage", chat_id=self.chat_id,
                            text=text[:4000], disable_web_page_preview="true")
            return res["result"]["message_id"]
        except Exception:
            return None

    def updates(self, timeout: int = 0) -> list[dict]:
        try:
            res = self._api("getUpdates", offset=self._offset, timeout=timeout)
        except Exception:
            return []
        out = res.get("result", [])
        for u in out:
            self._offset = u["update_id"] + 1
        if out:
            self._save_offset()
        return out


class ApprovalGate:
    """Точное подтверждение: человек отвечает «да <token>» или «нет <token>»."""

    def __init__(self, tg: Telegram, path: str | Path = "approvals.json"):
        self.tg = tg
        self.path = Path(path)
        self.pending: dict[str, dict] = {}
        if self.path.exists():
            self.pending = json.loads(self.path.read_text(encoding="utf-8"))

    def _save(self) -> None:
        self.path.write_text(json.dumps(self.pending, ensure_ascii=False, indent=2),
                             encoding="utf-8")

    def request(self, kind: str, subject: str, exact_text: str, **meta) -> str:
        token = secrets.token_hex(3)
        self.pending[token] = {
            "kind": kind, "subject": subject, "text": exact_text,
            "meta": meta, "created": int(time.time()), "decision": None,
            "delivered": False,
        }
        self._save()
        mid = self.tg.send(
            f"[{kind}] {subject}\n\n"
            f"Точный текст:\n{exact_text}\n\n"
            f"Ответь: да {token}  /  нет {token}"
        )
        self.pending[token]["delivered"] = mid is not None
        self._save()
        return token

    def supersede(self, project: str | None = None) -> int:
        """Гасит непринятые заявки, чтобы «да» без токена было однозначным."""
        n = 0
        for rec in self.pending.values():
            if rec.get("decision"):
                continue
            if project and str(rec.get("meta", {}).get("project")) != str(project):
                continue
            rec["decision"] = "superseded"
            n += 1
        if n:
            self._save()
        return n

    def poll(self) -> list[dict]:
        """Читает ответы и закрывает решения. Возвращает закрытые.

        «да» без токена принимается, если активная заявка ровно одна.
        Когда их несколько, нужен токен: иначе непонятно, что подтвердили.
        """
        decided: list[dict] = []
        for u in self.tg.updates():
            msg = u.get("message") or {}
            text = (msg.get("text") or "").strip().lower()

            # Решение принимается только из настроенного чата. Без этой сверки
            # «да» от любого, кто знает токен бота, отправляло бы отклик.
            chat_id = str((msg.get("chat") or {}).get("id", ""))
            if chat_id != str(self.tg.chat_id):
                continue

            parts = text.split()
            if not parts:
                continue

            yes = parts[0] in ("да", "yes")
            no = parts[0] in ("нет", "no")
            if not (yes or no):
                continue

            if len(parts) == 1:
                active = [k for k, v in self.pending.items()
                          if not v.get("decision")]
                if len(active) != 1:
                    # Молчать нельзя: человек решил, что подтвердил, а заявка
                    # осталась висеть. Отвечаем прямо в чат, чего не хватает.
                    if active:
                        hint = ", ".join(f"{k}" for k in active[:5])
                        self.tg.send(
                            f"Ждут решения {len(active)}: {hint}. "
                            f"Ответь с токеном, например: {('да' if yes else 'нет')} {active[0]}")
                    else:
                        self.tg.send("Активных заявок нет: подтверждать нечего.")
                    continue
                token = active[0]
            elif len(parts) == 2:
                token = parts[1]
            else:
                continue

            rec = self.pending.get(token)
            if not rec or rec["decision"]:
                self.tg.send(f"Заявки {token} нет в ожидании.")
                continue
            rec["decision"] = "yes" if yes else "no"
            rec["decided_at"] = int(time.time())
            rec["channel"] = "telegram"
            decided.append({"token": token, **rec})
        if decided:
            self._save()
        return decided

    def take(self, token: str) -> dict | None:
        rec = self.pending.get(token)
        if not rec or not rec.get("decision"):
            return None
        rec["consumed"] = True
        self._save()
        return rec

    def decide(self, token: str, yes: bool) -> bool:
        """Решение без Telegram: подтверждение из терминала."""
        rec = self.pending.get(token)
        if not rec:
            return False
        rec["decision"] = "yes" if yes else "no"
        rec["decided_at"] = int(time.time())
        rec["channel"] = "cli"
        self._save()
        return True
