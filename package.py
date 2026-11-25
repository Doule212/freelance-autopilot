"""Сборка архива для передачи: исходники без доступов.

    python package.py            — собрать kwork_agent_clean.zip и проверить его
    python package.py --list     — только показать, что попадёт в архив

Правило: в архив не едут токены, профиль браузера, переписка, очереди и снимки
кабинета. Всё это лежит рядом с кодом и в `.gitignore`, но упаковка «всей папки»
тащит их за собой — поэтому здесь белый список, а не чёрный.
"""
import fnmatch
import re
import sys
import zipfile
from pathlib import Path

try:
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
except (AttributeError, ValueError):
    pass

BASE = Path(__file__).parent
OUT = BASE.parent / "kwork_agent_clean.zip"

# Что кладём: код, документы, конфиг без секретов, обложки.
INCLUDE_DIRS = ("core", "transport", "docs", "covers")
INCLUDE_ROOT = ("*.py", "*.md", "*.yaml", "*.yml")
INCLUDE_DATA = ("kworks.json", "market_prices.json", "config.yaml", ".gitignore")

# Что не кладём никогда, даже если попадёт под маску.
FORBIDDEN_NAMES = {
    ".env", ".kwork_token.json", "approvals.json", "approvals.offset",
    "live_state.json", "ledger.jsonl", "grants.json", "limits.json",
    "scored.json", "picked.json", "first_jobs.json", "api_projects_sample.json",
}
FORBIDDEN_DIRS = {"chrome-profile", "__pycache__", ".git", "archive", "jobs",
                  "offers", "shots", "kwork-poster", "sessions"}
FORBIDDEN_SUFFIX = (".db", ".db-wal", ".db-shm", ".log", ".png", ".dump.js")

# Тело токена бота и приватные ключи: если такое встретилось в тексте файла,
# архив не собирается — значит секрет заехал в код, а не только в файл.
SECRET_PATTERNS = (
    re.compile(r"\b\d{8,10}:[A-Za-z0-9_-]{35}\b"),
    re.compile(r"TG_BOT_TOKEN\s*=\s*\S"),
    re.compile(r"password\s*[:=]\s*['\"][^'\"]{3,}['\"]", re.I),
)


def is_forbidden(rel: Path) -> bool:
    parts = set(rel.parts[:-1])
    if parts & FORBIDDEN_DIRS:
        return True
    if rel.name in FORBIDDEN_NAMES:
        return True
    if any(rel.name.endswith(s) for s in FORBIDDEN_SUFFIX):
        return True
    return False


def collect() -> list[Path]:
    picked: list[Path] = []
    for d in INCLUDE_DIRS:
        root = BASE / d
        if not root.exists():
            continue
        for p in root.rglob("*"):
            if p.is_file() and not is_forbidden(p.relative_to(BASE)):
                picked.append(p)
    for pattern in INCLUDE_ROOT:
        for p in BASE.glob(pattern):
            if p.is_file() and not is_forbidden(p.relative_to(BASE)):
                picked.append(p)
    for name in INCLUDE_DATA:
        p = BASE / name
        if p.exists() and not is_forbidden(Path(name)):
            picked.append(p)
    return sorted(set(picked))


def secrets_in(path: Path) -> list[str]:
    try:
        text = path.read_text(encoding="utf-8", errors="ignore")
    except OSError:
        return []
    return [m.group(0)[:12] + "…" for pat in SECRET_PATTERNS for m in pat.finditer(text)]


def build(paths: list[Path]) -> tuple[bool, list[str]]:
    problems: list[str] = []
    for p in paths:
        rel = p.relative_to(BASE)
        if is_forbidden(rel):
            problems.append(f"запрещённый путь: {rel}")
        hits = secrets_in(p)
        if hits:
            problems.append(f"секрет в тексте: {rel} -> {hits[:2]}")

    for p in paths:
        rel = p.relative_to(BASE).as_posix()
        if rel.endswith(".zip"):
            problems.append(f"архив внутри архива: {rel}")

    if problems:
        return False, problems

    with zipfile.ZipFile(OUT, "w", zipfile.ZIP_DEFLATED) as z:
        for p in paths:
            z.write(p, p.relative_to(BASE).as_posix())

    with zipfile.ZipFile(OUT) as z:
        names = z.namelist()
    leaked = [n for n in names if is_forbidden(Path(n))]
    if leaked:
        return False, [f"в архиве оказался запрещённый файл: {n}" for n in leaked]
    return True, names


def main() -> int:
    paths = collect()
    print(f"файлов к отправке: {len(paths)}")
    for p in paths:
        print("  ", p.relative_to(BASE).as_posix())

    if "--list" in sys.argv:
        return 0

    ok, result = build(paths)
    if not ok:
        print("\nАРХИВ НЕ СОБРАН:")
        for problem in result:
            print("  -", problem)
        return 1

    size = OUT.stat().st_size
    print(f"\nсобран: {OUT.name} | файлов {len(result)} | {size / 1024:.1f} КБ")
    print("проверка списка: запрещённых путей нет")
    return 0


if __name__ == "__main__":
    sys.exit(main())
