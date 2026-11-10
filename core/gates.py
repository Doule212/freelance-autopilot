"""Детерминированные ворота качества перед сдачей работы.

Идея из autoapply-os (18 QA-гейтов). Здесь — только те проверки, которые
можно сделать без модели и без сети. Модель не имеет права отменить вердикт.
"""
import re
from pathlib import Path

STUB_PATTERNS = (
    r"\bTODO\b", r"\bFIXME\b", r"\bXXX\b", r"заглушк", r"реализуй\s+здесь",
    r"rest\s+of\s+the\s+code", r"\.\.\.\s*$", r"<ваш\s+код>", r"your\s+code\s+here",
)
PLACEHOLDER_PATTERNS = (
    r"lorem\s+ipsum", r"example\.com", r"\[insert", r"\{\{.*?\}\}", r"<placeholder>",
    r"текст\s+рыба", r"sample\s+text",
)

MIN_BYTES = 120


def _hits(patterns: tuple[str, ...], text: str) -> list[str]:
    found = []
    for p in patterns:
        m = re.search(p, text, re.I | re.M)
        if m:
            found.append(m.group(0)[:60])
    return found


def check_file(path: Path, min_bytes: int = MIN_BYTES) -> list[str]:
    problems: list[str] = []
    if not path.exists():
        return [f"{path.name}: файл отсутствует"]
    raw = path.read_bytes()
    if len(raw) < min_bytes:
        problems.append(f"{path.name}: слишком короткий ({len(raw)} Б)")
    try:
        text = raw.decode("utf-8")
    except UnicodeDecodeError:
        return problems + [f"{path.name}: не UTF-8"]

    stubs = _hits(STUB_PATTERNS, text)
    if stubs:
        problems.append(f"{path.name}: заглушки {stubs}")

    placeholders = _hits(PLACEHOLDER_PATTERNS, text)
    if placeholders:
        problems.append(f"{path.name}: шаблонный мусор {placeholders}")

    return problems


# ── Текст клиенту ──────────────────────────────────────────────────────────

AI_TELLS = ("—", "–")

BANNED_PHRASES = (
    "как языковая модель", "как ии", "искусственный интеллект",
    "надеюсь, это поможет", "дайте знать, если", "в современном мире",
    "важно отметить", "стоит отметить", "в заключение",
    "ради галочки", "не просто", "как правило", "является",
    "осуществля", "данный подход",
)

# «не X, а Y» - самая узнаваемая машинная конструкция. Человек так не строит
# фразу два раза подряд, а модель любит её как каркас.
CONTRAST = re.compile(r"\bне\s+[^.,;:!?]{2,45},\s*а\s+", re.I)


def check_outgoing_text(text: str, min_chars: int = 120) -> dict:
    """Проверка текста перед отправкой заказчику: {ok, problems}.

    Правило про тире взято у Сэма: длинное тире в переписке читается как
    машинный текст, живой человек ставит дефис или перестраивает фразу.
    Конструкция «не X, а Y» ловится отдельно: она выдаёт модель даже когда
    слова живые.

    `min_chars` — нижняя граница объёма. Для отклика это 120 символов, для
    короткой реплики в чате граница своя: живой человек отвечает одной строкой.
    """
    problems: list[str] = []

    for dash in AI_TELLS:
        if dash in text:
            problems.append(f"машинное тире {dash!r}: заменить на дефис")
            break

    low = text.lower()
    for phrase in BANNED_PHRASES:
        if phrase in low:
            problems.append(f"штамп: {phrase!r}")

    for m in CONTRAST.finditer(text):
        problems.append(f"конструкция «не X, а Y»: {m.group(0)[:50]!r}")

    if len(text) > 3500:
        problems.append(f"слишком длинно: {len(text)} символов")
    if len(text) < min_chars:
        problems.append(f"слишком коротко: {len(text)} символов")

    return {"ok": not problems, "problems": problems}


def check_delivery(files: list[str | Path], brief: str = "") -> dict:
    """Проверяет комплект целиком. Возвращает {ok, problems}."""
    paths = [Path(f) for f in files]
    problems: list[str] = []

    if not paths:
        problems.append("комплект пуст")
    if not any(p.suffix in (".md", ".txt", ".py", ".js", ".ts", ".json", ".html")
               for p in paths):
        problems.append("в комплекте нет ни одного содержательного файла")

    for p in paths:
        problems.extend(check_file(p))

    if brief:
        brief_terms = {w.lower() for w in re.findall(r"[\w]{5,}", brief)}
        if brief_terms:
            joined = " ".join(p.read_text(encoding="utf-8", errors="ignore").lower()
                              for p in paths if p.exists())
            covered = sum(1 for t in brief_terms if t in joined)
            if covered / len(brief_terms) < 0.15:
                problems.append(
                    f"работа почти не пересекается с брифом "
                    f"({covered}/{len(brief_terms)} ключевых слов)")

    return {"ok": not problems, "problems": problems}
