"""Клиент закрытого API kwork.ru.

Все константы ниже взяты из исходников oxgeneral/kwork-mcp (проверено 2026-11-23),
не придуманы:

    база         https://api.kwork.ru
    вход         POST /signIn, form: login, password -> {"token", "expired"}
    вызов        POST /{endpoint}?token={token}
                 Basic mobile_api:qFvfRl7w, application/x-www-form-urlencoded
    ответ        {"success": bool, "response": ...} либо голый объект

Чего в API НЕТ: подачи предложения. Она делается браузером (transport/browser.py).

Параметры части эндпоинтов в исходнике не видны — они помечены PAYLOAD_FILL.
Перед использованием в бою каждый такой метод проверяется одним живым вызовом.
"""
import html
import json
import re
import time
from pathlib import Path

import httpx

# TODO: у семи эндпоинтов параметры угаданы, в бою проверен только projects.
# Остальные помечены PAYLOAD_FILL и ждут живого вызова.
API_BASE = "https://api.kwork.ru"
BASIC_AUTH = ("mobile_api", "qFvfRl7w")  # публичные креды мобильного клиента

TOKEN_FILE = Path(".kwork_token.json")

_TAG = re.compile(r"<[^>]+>")
_WS = re.compile(r"[ \t\u00a0]+")
_NL = re.compile(r"\n{3,}")


def clean_text(raw: str) -> str:
    """Описание приходит с HTML: снимаем теги и раскрываем сущности."""
    text = html.unescape(raw or "")
    text = re.sub(r"<\s*br\s*/?>", "\n", text, flags=re.I)
    text = re.sub(r"</\s*p\s*>", "\n\n", text, flags=re.I)
    text = _TAG.sub(" ", text)
    text = _WS.sub(" ", text)
    text = _NL.sub("\n\n", text)
    return text.strip()


def project_row(raw: dict) -> dict:
    """Приводит ответ API к полям, на которых работает оценка.

    Поля подтверждены живым вызовом 2026-11-23: price, possible_price_limit,
    offers, user_projects_count, user_hired_percent, time_left (секунды).
    """
    return {
        "id": str(raw.get("id", "")),
        "title": clean_text(raw.get("title", "")),
        "description": clean_text(raw.get("description", "")),
        "price": raw.get("price"),
        "price_limit": raw.get("possible_price_limit"),
        "offers": raw.get("offers"),
        "buyer": raw.get("username"),
        "buyer_projects": raw.get("user_projects_count"),
        "buyer_hired_pct": raw.get("user_hired_percent"),
        "hours_left": round((raw.get("time_left") or 0) / 3600, 2) or None,
        "category_id": raw.get("category_id"),
        "has_offer": bool(raw.get("has_offer")),
        "raw": raw,
    }


class KworkApiError(RuntimeError):
    pass


class KworkAuthError(KworkApiError):
    pass


class KworkClient:
    def __init__(self, login: str = "", password: str = "",
                 token_file: str | Path = TOKEN_FILE, timeout: float = 30.0):
        self.login = login
        self.password = password
        self.token_file = Path(token_file)
        self._token = ""
        self._expires = 0.0
        self._http = httpx.Client(timeout=timeout, auth=BASIC_AUTH)
        self._load_token()

    # ── авторизация ──────────────────────────────────────────────────────
    def _load_token(self) -> None:
        if not self.token_file.exists():
            return
        try:
            data = json.loads(self.token_file.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            return
        if float(data.get("expires", 0)) > time.time() + 60:
            self._token = data.get("token", "")
            self._expires = float(data.get("expires", 0))

    def _save_token(self) -> None:
        self.token_file.write_text(
            json.dumps({"token": self._token, "expires": self._expires}),
            encoding="utf-8")

    def sign_in(self) -> str:
        if not self.login or not self.password:
            raise KworkAuthError("нужны login и password")
        r = self._http.post(
            f"{API_BASE}/signIn",
            data={"login": self.login, "password": self.password},
            headers={"Content-Type": "application/x-www-form-urlencoded"},
        )
        body = r.json()
        if not body.get("success"):
            raise KworkAuthError(f"вход отклонён: {body.get('error', body)}")
        data = body["response"]
        self._token = data["token"]
        self._expires = time.time() + float(data.get("expired", 2592000))
        self._save_token()
        return self._token

    def _ensure_token(self) -> str:
        if not self._token or self._expires < time.time() + 60:
            self.sign_in()
        return self._token

    # ── транспорт ────────────────────────────────────────────────────────
    def call(self, endpoint: str, data: dict | None = None, retry: bool = True) -> dict:
        token = self._ensure_token()
        r = self._http.post(
            f"{API_BASE}/{endpoint}?token={token}",
            data=data or {},
            headers={"Content-Type": "application/x-www-form-urlencoded"},
        )
        body = r.json()
        if not body.get("success") and retry:
            err = str(body.get("error", "")).lower()
            code = int(body.get("error_code", 0) or 0)
            if code in (401, 403) or "авторизац" in err or "token" in err:
                self._token = ""
                return self.call(endpoint, data, retry=False)
        if not body.get("success") and "error" in body:
            raise KworkApiError(f"/{endpoint}: {body.get('error')}")
        return body.get("response", body)

    # ── биржа ────────────────────────────────────────────────────────────
    def get_projects(self, category: str = "", page: int = 1, query: str = "") -> list[dict]:
        """Параметры проверены по исходнику: c, page, query."""
        data: dict[str, str] = {}
        if category:
            data["c"] = category
        if page > 1:
            data["page"] = str(page)
        if query:
            data["query"] = query
        return self.call("projects", data)

    def get_project(self, project_id: int) -> dict:
        """PAYLOAD_FILL: имя поля не подтверждено — сверить живым вызовом."""
        return self.call("project", {"id": str(project_id)})

    def get_my_proposals(self) -> list[dict]:
        return self.call("offers")

    # ── диалоги ──────────────────────────────────────────────────────────
    def get_dialogs(self) -> list[dict]:
        return self.call("dialogs")

    def get_dialog(self, user_id: int) -> dict:
        """PAYLOAD_FILL: сверить имя поля."""
        return self.call("getDialog", {"user_id": str(user_id)})

    def send_message(self, user_id: int, text: str) -> dict:
        """PAYLOAD_FILL: сверить ключи тела (user_id/text)."""
        return self.call("inboxCreate", {"user_id": str(user_id), "text": text})

    def mark_read(self, user_id: int) -> dict:
        """PAYLOAD_FILL."""
        return self.call("inboxRead", {"user_id": str(user_id)})

    # ── заказы ───────────────────────────────────────────────────────────
    def get_orders(self, status: str = "active") -> list[dict]:
        return self.call("workerOrders", {"status": status})

    def get_order(self, order_id: int) -> dict:
        return self.call("order", {"id": str(order_id)})

    def get_order_details(self, order_id: int) -> dict:
        return self.call("getOrderDetails", {"id": str(order_id)})

    def send_order_message(self, order_id: int, user_id: int, text: str) -> dict:
        """PAYLOAD_FILL."""
        return self.call("inboxCreate", {"order_id": str(order_id),
                                         "user_id": str(user_id), "text": text})

    def deliver_order(self, order_id: int) -> dict:
        """Сдача работы на проверку. PAYLOAD_FILL."""
        return self.call("sendOrderForApproval", {"id": str(order_id)})

    # ── служебное ────────────────────────────────────────────────────────
    def get_actor(self) -> dict:
        return self.call("actor")

    def exchange_info(self) -> dict:
        return self.call("exchangeInfo")

    # ── кворки: методы из kesha1225/kwork (openapi_mixin.py) ─────────────
    def user_kworks(self, user_id: int) -> list[dict]:
        """POST /userKworks — список кворков пользователя."""
        r = self.call("userKworks", {"user_id": str(user_id)})
        return r if isinstance(r, list) else []

    def kworks_status_list(self, user_id: int) -> list[dict]:
        """POST /kworksStatusList — вкладки: активные, модерация, черновики."""
        r = self.call("kworksStatusList", {"user_id": str(user_id)})
        return r if isinstance(r, list) else []

    def delete_kwork(self, kwork_id: int) -> dict:
        """POST /deleteKwork — удаление своего кворка. Параметр именно kwork_id."""
        return self.call("deleteKwork", {"kwork_id": str(kwork_id)})

    def pause_kwork(self, kwork_id: int) -> dict:
        """POST /pauseKwork — остановить кворк."""
        return self.call("pauseKwork", {"id": str(kwork_id)})

    def start_kwork(self, kwork_id: int) -> dict:
        """POST /startKwork — запустить кворк."""
        return self.call("startKwork", {"id": str(kwork_id)})

    def delete_offer(self, offer_id: int) -> dict:
        """POST /deleteOffer — отозвать отклик на бирже."""
        return self.call("deleteOffer", {"id": str(offer_id)})

    def close(self) -> None:
        self._http.close()
