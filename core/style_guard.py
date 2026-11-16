"""Маркеры машинного текста: то, что выдаёт генерацию даже при живой мысли.

Проверка идёт до отправки клиенту и до сдачи работы. Жёсткие маркеры блокируют
текст сразу: длинное тире, конструкция «не X, а Y», канцелярские зачины и список
запрещённых фраз Сэма. Мягкие складываются в штраф, вместе со структурными
признаками: гигантские абзацы, ровный ритм, одинаковые зачины, переспам слова.

Список собран по своим же провалам: каждая строка ниже хоть раз попадала в
черновик и была убрана руками.
"""
import re
from collections import Counter

# ── жёсткие: одно попадание = блок ───────────────────────────────────────
HARD: tuple[tuple[str, str], ...] = (
    (r"[—–]", "длинное тире"),
    (r"\bне\s+[^.,;:!?]{2,45},\s*а\s+", "конструкция «не X, а Y»"),
    (r"^\s*в\s+заключени", "зачин «в заключение»"),
    (r"таким\s+образом", "«таким образом»"),
    (r"важно\s+отметить", "штамп «важно отметить»"),
    (r"стоит\s+отметить", "штамп «стоит отметить»"),
    (r"следует\s+отметить", "штамп «следует отметить»"),
    (r"следует\s+учитывать", "штамп «следует учитывать»"),
    (r"важно\s+понимать", "штамп «важно понимать»"),
    (r"не\s+секрет,?\s+что", "штамп «не секрет, что»"),
    (r"\bдавайте\b", "обращение «давайте»"),
    (r"в\s+современном\s+мире", "штамп «в современном мире»"),
    (r"на\s+сегодняшний\s+день", "штамп «на сегодняшний день»"),
    (r"с\s+каждым\s+дн[её]м", "штамп «с каждым днём»"),
    (r"\bпогрузимся\b|\bпогружаемся\b", "«погрузимся»"),
    (r"революционн\w*\s+технолог", "«революционная технология»"),
    (r"открыва(ет|ют)\s+новые\s+возможност", "«открывает новые возможности»"),
    (r"данн(ый|ая|ое|ые)\s+сервис", "«данный сервис»"),
    (r"\bв\s+рамках\s+данного\b", "канцелярит «в рамках данного»"),
    (r"\bосуществля(ть|ет|ем|ются)\b", "канцелярит «осуществлять»"),
    (r"\bданный\b|\bданная\b|\bданное\b|\bданные\s+меры\b", "канцелярит «данный»"),
    (r"я\s+надеюсь", "зачин «я надеюсь»"),
    (r"как\s+искусственный\s+интеллект|как\s+ИИ\b|языковая\s+модель", "самораскрытие модели"),
    (r"[\U0001F300-\U0001FAFF\u2600-\u27BF]", "эмодзи"),
    (r"^\s*(как\s+правило|в\s+целом|в\s+связи\s+с\s+этим)\b", "вводный штамп в начале"),
)

# ── мягкие: складываются в балл ──────────────────────────────────────────
SOFT: tuple[tuple[str, str, int], ...] = (
    (r"\bявляет(ся|ются)\b", "«является»", 6),
    (r"\bпозволяет\b|\bпозволяют\b", "«позволяет»", 4),
    (r"\bобеспечива(ет|ют|я)\b", "«обеспечивает»", 4),
    (r"\bэффективн", "«эффективный»", 5),
    (r"\bкомплексн", "«комплексный»", 5),
    (r"\bинновационн", "«инновационный»", 7),
    (r"не\s+только\s+[^.,]{2,40},\s*но\s+и", "«не только …, но и»", 7),
    (r"\bключев(ой|ая|ые|ых)\b", "«ключевой»", 4),
    (r"\bоптимизац", "«оптимизация»", 3),
    (r"\bв\s+области\b|\bв\s+сфере\b", "«в области/сфере»", 3),
    (r"\bпредставля(ет|ют)\s+собой\b", "«представляет собой»", 6),
    (r"\bнеобходимо\s+отметить\b", "«необходимо отметить»", 6),
)

HARD_SCORE = 100
SOFT_LIMIT = 18          # сумма штрафов, после которой текст переписывается
GIANT_PARAGRAPH = 1000   # символов без пустой строки
SAME_START_LIMIT = 3     # три предложения подряд с одного слова
KEYWORD_CAP = 3          # повторов одного слова на 1000 символов


def _paragraphs(text: str) -> list[str]:
    return [p.strip() for p in re.split(r"\n\s*\n", text) if p.strip()]


def _sentences(text: str) -> list[str]:
    return [s.strip() for s in re.split(r"(?<=[.!?])\s+", text) if s.strip()]


def _first_word(sentence: str) -> str:
    m = re.match(r"[А-Яа-яЁёA-Za-z]+", sentence)
    return m.group(0).lower() if m else ""


def structure(text: str) -> tuple[list[str], int]:
    """Структурные признаки машинного текста: что видно без чтения смысла."""
    found: list[str] = []
    penalty = 0

    paras = _paragraphs(text)
    for i, p in enumerate(paras):
        if len(p) > GIANT_PARAGRAPH:
            found.append(f"абзац {i + 1} длиной {len(p)} символов")
            penalty += 10
            break

    if len(paras) >= 4:
        lens = [len(p) for p in paras]
        avg = sum(lens) / len(lens)
        spread = (max(lens) - min(lens)) / avg if avg else 0
        if spread < 0.25:
            found.append("абзацы почти одинаковой длины")
            penalty += 8

    sentences = _sentences(text)
    streak, prev = 1, ""
    for s in sentences:
        word = _first_word(s)
        if word and word == prev:
            streak += 1
            if streak == SAME_START_LIMIT:
                found.append(f"{SAME_START_LIMIT} предложения подряд с «{word}»")
                penalty += 8
        else:
            streak, prev = 1, word

    words = re.findall(r"[а-яёa-z]{5,}", text.lower())
    if words:
        top, count = Counter(words).most_common(1)[0]
        per_1000 = count / max(1, len(text)) * 1000
        if per_1000 > KEYWORD_CAP * 2:
            found.append(f"переспам «{top}»: {count} раз")
            penalty += 10

    bullets = len(re.findall(r"^\s*[-*•]\s+", text, re.M))
    if bullets > 8:
        found.append(f"список из {bullets} пунктов")
        penalty += 6

    return found, penalty


def check(text: str) -> dict:
    """Возвращает {ok, found, score}. Пустой текст считается непригодным."""
    src = (text or "").strip()
    if not src:
        return {"ok": False, "found": ["пустой текст"], "score": 0, "penalty": 0}

    low = src.lower()
    found: list[str] = []
    penalty = 0
    hard_hit = False

    for pattern, name in HARD:
        if re.search(pattern, low, re.M):
            found.append(name)
            hard_hit = True

    for pattern, name, weight in SOFT:
        if re.search(pattern, low, re.M):
            found.append(name)
            penalty += weight

    struct_found, struct_penalty = structure(src)
    found.extend(struct_found)
    penalty += struct_penalty

    ok = not hard_hit and penalty < SOFT_LIMIT
    score = max(0, 100 - penalty - (HARD_SCORE if hard_hit else 0))
    return {"ok": ok, "found": found, "score": score, "penalty": penalty}
