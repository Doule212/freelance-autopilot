"""Взаимное исключение для боевых команд.

Два процесса `send` не должны отправить одну заявку или списать одно и то же
разрешение дважды. Замок — файл, созданный атомарно (`O_EXCL`), поэтому гонки
между процессами решает файловая система, а не порядок проверок в коде.

Замок снимается вручную и снимается сам, если провисел дольше `stale_sec`:
процесс мог умереть, и вечный замок заблокировал бы работу навсегда.
"""
import os
import time
from pathlib import Path


class FileLock:
    def __init__(self, path: str | Path, stale_sec: float = 3600.0):
        self.path = Path(path)
        self.stale_sec = stale_sec
        self._held = False

    def _age(self) -> float:
        try:
            return time.time() - self.path.stat().st_mtime
        except OSError:
            return 0.0

    def acquire(self) -> bool:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        if self.path.exists() and self._age() > self.stale_sec:
            try:
                self.path.unlink()
            except OSError:
                pass
        try:
            fd = os.open(self.path, os.O_CREAT | os.O_EXCL | os.O_WRONLY)
        except FileExistsError:
            return False
        try:
            os.write(fd, f"{os.getpid()} {int(time.time())}\n".encode())
        finally:
            os.close(fd)
        self._held = True
        return True

    def release(self) -> None:
        if not self._held:
            return
        try:
            self.path.unlink()
        except OSError:
            pass
        self._held = False

    def __enter__(self) -> "FileLock":
        if not self.acquire():
            raise TimeoutError(f"замок занят: {self.path}")
        return self

    def __exit__(self, *exc) -> None:
        self.release()
