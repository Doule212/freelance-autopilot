"""Неизменяемый журнал с хеш-цепочкой.

Идея взята из paulopierrondi/autoapply-os (append-only ledger).
Задача: доказать постфактум, что агент не сделал ничего вне журнала.
Каждая запись ссылается на хеш предыдущей; правка любой строки ломает цепочку.
"""
import hashlib
import json
import os
import threading
import time
from pathlib import Path

GENESIS = "0" * 64


class Ledger:
    def __init__(self, path: str | Path):
        self.path = Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.path.touch(exist_ok=True)
        self._lock = threading.Lock()

    def _last_hash(self) -> str:
        last = ""
        with self.path.open("r", encoding="utf-8") as f:
            for line in f:
                line = line.strip()
                if line:
                    last = line
        return json.loads(last)["hash"] if last else GENESIS

    @staticmethod
    def _hash(prev: str, body: dict) -> str:
        canonical = json.dumps(body, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
        return hashlib.sha256((prev + canonical).encode("utf-8")).hexdigest()

    def append(self, actor: str, action: str, subject: str, **payload) -> str:
        with self._lock:
            prev = self._last_hash()
            body = {
                "ts": int(time.time() * 1000),
                "actor": actor,
                "action": action,
                "subject": str(subject),
                "payload": payload,
                "prev": prev,
            }
            body["hash"] = self._hash(prev, body)
            with self.path.open("a", encoding="utf-8") as f:
                f.write(json.dumps(body, ensure_ascii=False) + "\n")
                f.flush()
                os.fsync(f.fileno())
            return body["hash"]

    def verify(self) -> tuple[bool, int]:
        """Проверяет цепочку целиком. Возвращает (цела_ли, число_записей)."""
        prev = GENESIS
        count = 0
        with self.path.open("r", encoding="utf-8") as f:
            for line in f:
                line = line.strip()
                if not line:
                    continue
                rec = json.loads(line)
                claimed = rec.pop("hash")
                if rec.get("prev") != prev:
                    return False, count
                if self._hash(prev, rec) != claimed:
                    return False, count
                prev = claimed
                count += 1
        return True, count

    def tail(self, n: int = 20) -> list[dict]:
        lines = [l for l in self.path.read_text(encoding="utf-8").splitlines() if l.strip()]
        return [json.loads(l) for l in lines[-n:]]
