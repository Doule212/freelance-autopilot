"""Браузерный транспорт: настоящий Chrome по CDP.

Идея из vanooo/upwork-mcp: не поднимать поддельный браузер, а подключиться
к живому Chrome с настоящим профилем. Cloudflare и подобные видят человека,
потому что там действительно человек заходил руками.

Нужен ровно для двух вещей, которых нет в API:
  1) подача предложения на проект;
  2) загрузка файлов при сдаче заказа.
"""
import shutil
import subprocess
import sys
import time
from pathlib import Path

from playwright.sync_api import Browser, Page, sync_playwright

CDP_PORT = 9222


def find_chrome() -> str:
    candidates = [
        r"C:\Program Files\Google\Chrome\Application\chrome.exe",
        r"C:\Program Files (x86)\Google\Chrome\Application\chrome.exe",
        str(Path.home() / r"AppData\Local\Google\Chrome\Application\chrome.exe"),
    ]
    for c in candidates:
        if Path(c).exists():
            return c
    found = shutil.which("chrome") or shutil.which("chrome.exe")
    if found:
        return found
    raise FileNotFoundError("Chrome не найден")


def launch_chrome(profile_dir: str | Path, port: int = CDP_PORT) -> subprocess.Popen:
    """Запускает Chrome с открытым портом отладки и отдельным профилем."""
    profile = Path(profile_dir).resolve()
    profile.mkdir(parents=True, exist_ok=True)
    cmd = [
        find_chrome(),
        f"--remote-debugging-port={port}",
        f"--user-data-dir={profile}",
        "--disable-blink-features=AutomationControlled",
        "--no-first-run",
        "--no-default-browser-check",
    ]
    proc = subprocess.Popen(cmd, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                            creationflags=getattr(subprocess, "DETACHED_PROCESS", 0)
                            | getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0))
    for _ in range(40):
        try:
            import urllib.request
            with urllib.request.urlopen(f"http://127.0.0.1:{port}/json/version", timeout=1):
                return proc
        except Exception:
            time.sleep(0.25)
    raise RuntimeError("Chrome поднялся, но порт отладки не отвечает")


class BrowserTransport:
    def __init__(self, port: int = CDP_PORT):
        self.port = port
        self._pw = None
        self.browser: Browser | None = None
        self.page: Page | None = None

    def __enter__(self) -> "BrowserTransport":
        self._pw = sync_playwright().start()
        try:
            self.browser = self._pw.chromium.connect_over_cdp(f"http://127.0.0.1:{self.port}")
        except Exception:
            # браузер не поднят: запускаем и пробуем снова
            launch_chrome(Path(__file__).parent.parent / "chrome-profile", self.port)
            self.browser = self._pw.chromium.connect_over_cdp(f"http://127.0.0.1:{self.port}")
        ctx = self.browser.contexts[0] if self.browser.contexts else self.browser.new_context()
        self.page = ctx.pages[0] if ctx.pages else ctx.new_page()
        return self

    def __exit__(self, *exc) -> None:
        # браузер не закрываем: он живёт между прогонами, закрываем только клиент
        try:
            if self._pw:
                self._pw.stop()
        finally:
            self.browser = None
            self.page = None

    def check_login(self) -> bool:
        self.page.goto("https://kwork.ru/", wait_until="domcontentloaded", timeout=60_000)
        time.sleep(1.5)
        return "войти" not in self.page.content().lower()[:4000]

    def submit_proposal(self, cfg: dict, project_id: int, text: str,
                        price: int, days: int) -> bool:
        """Подача предложения. Селекторы — из config.yaml, не из головы.

        Никаких JS-вызовов: площадка слушает только настоящие клики мышью
        (факт из kwork-poster).
        """
        sel = cfg["selectors"]
        p = self.page
        p.goto(f"https://kwork.ru/projects/{project_id}",
               wait_until="domcontentloaded", timeout=60_000)
        time.sleep(2.0)

        btn = p.locator(sel["offer_button"]).first
        if btn.count() == 0:
            return False
        btn.click()          # настоящий клик, не evaluate
        time.sleep(1.5)

        box = p.locator(sel["offer_text_input"]).first
        box.click()
        p.keyboard.type(text, delay=35)

        p.locator(sel["offer_price_input"]).first.fill(str(price))
        p.locator(sel["offer_days_input"]).first.fill(str(days))

        p.locator(sel["offer_submit"]).last.click()
        time.sleep(2.5)
        return True


if __name__ == "__main__":
    if sys.argv[1:] and sys.argv[1] == "launch":
        proc = launch_chrome(Path(__file__).parent.parent / "chrome-profile")
        print("Chrome PID", proc.pid, "порт", CDP_PORT)
