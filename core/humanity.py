"""Проверка текста на машинность.

Не антиплагиат: интернет-уникальность требует платного API. Здесь другое -
набор признаков, по которым живой текст отличается от сгенерированного:
ритм, длина фраз, повторы зачинов, шаблонные обороты, количество конкретики.

Возвращает балл 0-100 и список конкретных замечаний.
Порог по умолчанию: 70. Ниже - текст не уходит заказчику.
"""
import re

PASS_SCORE = 70

# Обороты, которые выдают модель даже при живых словах вокруг.
CLICHES = (
    "ради галочки", "не просто", "как правило", "в современном мире",
    "важно отметить", "стоит отметить", "в заключение", "надеюсь, это поможет",
    "дайте знать", "является", "осуществля", "данный", "в рамках",
    "ключевым аспектом", "играет важную роль", "широкий спектр",
    "индивидуальный подход", "комплексное решение", "гибкая система",
    "качественный результат", "в кратчайшие сроки",
)

CONTRAST = re.compile(r"\bне\s+[^.,;:!?]{2,45},\s*а\s+", re.I)
SENT_SPLIT = re.compile(r"(?<=[.!?])\s+")
WORD = re.compile(r"[А-Яа-яЁёA-Za-z\-]+")


def _sentences(text: str) -> list[str]:
    return [s.strip() for s in SENT_SPLIT.split(text) if s.strip()]


def _metrics(text: str) -> dict:
    sents = _sentences(text)
    lengths = [len(WORD.findall(s)) for s in sents] or [0]
    mean = sum(lengths) / len(lengths)
    var = sum((x - mean) ** 2 for x in lengths) / len(lengths)
    stdev = var ** 0.5
    cv = (stdev / mean) if mean else 0.0

    openers = [WORD.findall(s)[0].lower() for s in sents if WORD.findall(s)]
    repeated = max((openers.count(w) for w in set(openers)), default=0) if openers else 0

    digits = len(re.findall(r"\d", text))
    proper = len(re.findall(r"\b[А-ЯЁ][а-яё]{2,}\b", text))
    questions = text.count("?")
    bullets = len(re.findall(r"^\s*[-•*]\s", text, re.M))
    semicolons = text.count(";")

    return {
        "sentences": len(sents),
        "mean_len": round(mean, 1),
        "stdev": round(stdev, 1),
        "burstiness": round(cv, 2),
        "repeated_openers": repeated,
        "digits": digits,
        "proper_nouns": proper,
        "questions": questions,
        "bullets": bullets,
        "semicolons": semicolons,
        "chars": len(text),
    }


def analyze(text: str) -> dict:
    """Полный разбор: метрики, замечания, балл, вердикт."""
    m = _metrics(text)
    issues: list[tuple[str, int]] = []

    if "—" in text or "–" in text:
        issues.append(("длинное тире", 25))

    for mt in CONTRAST.finditer(text):
        issues.append((f"конструкция «не X, а Y»: {mt.group(0)[:40]!r}", 15))

    low = text.lower()
    for c in CLICHES:
        if c in low:
            issues.append((f"шаблон: {c!r}", 10))

    if m["burstiness"] < 0.30:
        issues.append((f"слишком ровный ритм (burstiness {m['burstiness']})", 20))
    elif m["burstiness"] < 0.42:
        issues.append((f"ровноватый ритм (burstiness {m['burstiness']})", 10))

    if m["mean_len"] > 22:
        issues.append((f"длинные фразы в среднем ({m['mean_len']} слов)", 12))
    elif m["mean_len"] < 6:
        issues.append((f"рубленые фразы в среднем ({m['mean_len']} слов)", 6))

    if m["repeated_openers"] >= 3:
        issues.append((f"один и тот же зачин {m['repeated_openers']} раза", 12))

    if m["digits"] == 0 and m["proper_nouns"] < 3:
        issues.append(("нет конкретики: ни чисел, ни имён", 12))

    if m["questions"] == 0 and m["chars"] > 300:
        issues.append(("ни одного вопроса к заказчику", 6))

    if m["bullets"] >= 4:
        issues.append((f"список из {m['bullets']} пунктов в переписке", 6))

    if m["semicolons"] >= 2:
        issues.append((f"точек с запятой: {m['semicolons']}", 4))

    score = 100 - sum(p for _, p in issues)
    score = max(0, min(100, score))

    return {
        "score": score,
        "verdict": "pass" if score >= PASS_SCORE else "reject",
        "issues": [f"{name} (-{pen})" for name, pen in issues],
        "metrics": m,
    }


def check(text: str, threshold: int = PASS_SCORE) -> dict:
    """Короткая форма для шлюза: ok + причина отказа."""
    res = analyze(text)
    res["ok"] = res["score"] >= threshold
    if not res["ok"]:
        res["reason"] = f"балл человечности {res['score']} < {threshold}"
    return res


if __name__ == "__main__":
    import json
    import sys
    from pathlib import Path

    try:
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    except (AttributeError, ValueError):
        pass

    if len(sys.argv) < 2:
        print("python -m core.humanity <файл|->")
        raise SystemExit(2)

    src = sys.argv[1]
    body = sys.stdin.read() if src == "-" else Path(src).read_text(encoding="utf-8")
    out = analyze(body)
    print(f"балл: {out['score']}/100  вердикт: {out['verdict']}")
    print("метрики:", json.dumps(out["metrics"], ensure_ascii=False))
    for i in out["issues"]:
        print("  -", i)
    raise SystemExit(0 if out["verdict"] == "pass" else 1)
