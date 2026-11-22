"""Отправка через интерфейс с доказательством, а не с верой кнопке.

Правило Сэма 24.11.2026: клик по «Отправить» ничего не доказывает. Площадка
может проглотить нажатие, очистить поле и не отправить ни одного запроса. Здесь
отправка считается состоявшейся только тогда, когда перехвачен реальный POST и
он не вернул ошибку. Иначе функция возвращает `ok: False` с причиной, и вызывающий
код обязан это увидеть.

Разбор своего же провала: три попытки отправки в чат Kwork «прошли» по кнопке,
поле очищалось, а сетевых вызовов не было вообще. Проверка строилась на блоке в
DOM, который к нашим сообщениям не относится.
"""
from dataclasses import dataclass, field

KWORK_HOST = "kwork.ru"


@dataclass
class SendResult:
    ok: bool
    reason: str = ""
    requests: list[dict] = field(default_factory=list)

    def __bool__(self) -> bool:
        return self.ok


def _is_kwork_post(url: str, method: str) -> bool:
    return method.upper() in ("POST", "PUT") and KWORK_HOST in url


def judge(requests: list[dict]) -> SendResult:
    """Решает по перехваченным запросам, была ли отправка.

    `requests` — список {method, url, status, body}. Успех: хотя бы один POST на
    Kwork со статусом 2xx или 3xx. Всё остальное — не отправлено.
    """
    posts = [r for r in requests if _is_kwork_post(r.get("url", ""), r.get("method", ""))]
    if not posts:
        return SendResult(False, "ни одного POST на Kwork: кнопка не отправила",
                          requests)
    for r in posts:
        status = int(r.get("status") or 0)
        if 200 <= status < 400:
            return SendResult(True, f"POST {status}", requests)
    worst = posts[-1]
    return SendResult(False, f"POST {worst.get('status')}: {(worst.get('body') or '')[:160]}",
                      requests)


def send_message(page, text: str, *, field_selector: str = "#message_body",
                 button_selector: str = ".js-box-submit",
                 wait_ms: int = 8000, clear_first: bool = True) -> SendResult:
    """Ввод, клик и проверка по перехваченному запросу.

    Порядок важен: слушатель ставится до клика, иначе запрос проскочит мимо.
    """
    captured: list[dict] = []

    def on_response(response):
        try:
            if _is_kwork_post(response.url, response.request.method):
                body = ""
                try:
                    body = response.text()[:400]
                except Exception:
                    body = ""
                captured.append({"method": response.request.method,
                                 "url": response.url, "status": response.status,
                                 "body": body})
        except Exception:
            pass

    page.on("response", on_response)

    box = page.locator(field_selector).first
    if box.count() == 0:
        return SendResult(False, f"нет поля ввода {field_selector}")

    box.click()
    if clear_first:
        page.keyboard.press("Control+A")
        page.keyboard.press("Delete")
    page.keyboard.insert_text(text)
    page.wait_for_timeout(500)

    typed = box.input_value()
    if len(typed) < len(text) - 20:
        return SendResult(False, f"текст не влез: {len(typed)} из {len(text)}")

    button = page.locator(button_selector).first
    if button.count() == 0:
        page.keyboard.press("Enter")
    else:
        page.mouse.click(*_center(button))

    page.wait_for_timeout(wait_ms)
    result = judge(captured)
    if not result.ok:
        result.reason += f" | остаток в поле: {len(box.input_value())}"
    return result


def _center(locator) -> tuple[float, float]:
    box = locator.bounding_box()
    return box["x"] + box["width"] / 2, box["y"] + box["height"] / 2
