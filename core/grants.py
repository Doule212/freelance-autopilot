"""Разрешения с бюджетом и жёсткими стопами.

Идея из paulopierrondi/autoapply-os: агент не «доверенный» по умолчанию,
он действует только внутри выданного гранта. Всё остальное — человеку.

Грант = право делать перечисленные действия, не потратив больше бюджета,
не чаще лимита в день, до истечения срока.
"""
import json
import time
from dataclasses import asdict, dataclass, field
from datetime import date
from pathlib import Path


class GrantDenied(Exception):
    pass


@dataclass
class Grant:
    name: str
    actions: list[str]
    budget_rub: int
    max_per_day: int
    expires_at: float
    spent_rub: int = 0
    used_today: int = 0
    day: str = ""
    history: list[dict] = field(default_factory=list)

    def _roll_day(self) -> None:
        today = date.today().isoformat()
        if self.day != today:
            self.day = today
            self.used_today = 0


class GrantStore:
    """Хранит гранты в JSON рядом с проектом. Правки руками допустимы и журналируются."""

    def __init__(self, path: str | Path):
        self.path = Path(path)
        self.grants: dict[str, Grant] = {}
        if self.path.exists():
            raw = json.loads(self.path.read_text(encoding="utf-8"))
            self.grants = {k: Grant(**v) for k, v in raw.items()}

    def save(self) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.path.write_text(
            json.dumps({k: asdict(v) for k, v in self.grants.items()},
                       ensure_ascii=False, indent=2),
            encoding="utf-8")

    def issue(self, name: str, actions: list[str], budget_rub: int,
              max_per_day: int, hours: float) -> Grant:
        g = Grant(name=name, actions=actions, budget_rub=budget_rub,
                  max_per_day=max_per_day, expires_at=time.time() + hours * 3600)
        self.grants[name] = g
        self.save()
        return g

    def check(self, action: str, price_rub: int = 0) -> tuple[bool, str]:
        """Разрешение на действие: ищет любой грант, который его покрывает.

        Раньше возвращался первый попавшийся грант с этим действием, и старый
        грант с нулевым бюджетом блокировал только что выданный.
        """
        now = time.time()
        reasons: list[str] = []
        for g in self.grants.values():
            if action not in g.actions:
                continue
            g._roll_day()
            if now > g.expires_at:
                reasons.append(f"грант {g.name} истёк")
                continue
            if g.used_today >= g.max_per_day:
                reasons.append(f"грант {g.name}: дневной лимит {g.max_per_day}")
                continue
            if g.spent_rub + price_rub > g.budget_rub:
                reasons.append(f"грант {g.name}: бюджет {g.budget_rub} ₽ исчерпан")
                continue
            return True, g.name
        if reasons:
            return False, "; ".join(reasons)
        return False, f"нет гранта на действие {action!r}"

    def _grant_for(self, action: str, price_rub: int) -> str:
        ok, who = self.check(action, price_rub)
        if not ok:
            raise GrantDenied(who)
        return who

    def consume(self, action: str, price_rub: int = 0, note: str = "") -> None:
        who = self._grant_for(action, price_rub)
        g = self.grants[who]
        g._roll_day()
        g.used_today += 1
        g.spent_rub += price_rub
        g.history.append({"ts": int(time.time()), "action": action,
                          "price": price_rub, "note": note, "released": False})
        self.save()

    def release(self, action: str, price_rub: int = 0) -> bool:
        """Откат одного списания: сбой до отправки не должен тратить грант.

        Возвращает False, если откатывать нечего — двойной откат запрещён,
        иначе счётчик уезжает в минус и лимит перестаёт что-либо значить.
        """
        for g in self.grants.values():
            for rec in reversed(g.history):
                if (rec.get("action") == action and int(rec.get("price", 0)) == price_rub
                        and not rec.get("released")):
                    rec["released"] = True
                    g.used_today = max(0, g.used_today - 1)
                    g.spent_rub = max(0, g.spent_rub - price_rub)
                    self.save()
                    return True
        return False
