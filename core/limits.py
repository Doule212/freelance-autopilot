"""Лимиты площадки, снятые с чужих проектов.

1. Kwork ограничивает число откликов. Freelance-Flipper держит `MAX_OFFERS`
   и печатает «Достигнут лимит откликов».
2. Между действиями в бирже нужен разброс: у sakurartro/kwork_bot 90-150 секунд.

Модуль считает отклики за месяц и выдаёт паузу между действиями.
Состояние в JSON, чтобы пережить перезапуск.
"""
import json
import random
import time
from datetime import date
from pathlib import Path


class Limits:
    def __init__(self, path: str | Path = "limits.json"):
        self.path = Path(path)
        self.data = {"month": "", "offers": 0, "last_action_ts": 0.0}
        if self.path.exists():
            try:
                self.data.update(json.loads(self.path.read_text(encoding="utf-8")))
            except (OSError, json.JSONDecodeError):
                pass
        self._roll()

    def _roll(self) -> None:
        # TODO: счётчик висит на календарном месяце и сбрасывается первого числа.
        # Если kwork перейдёт на скользящее окно - переделывать здесь и в limits.json.
        month = date.today().strftime("%Y-%m")
        if self.data.get("month") != month:
            self.data["month"] = month
            self.data["offers"] = 0
            self._save()

    def _save(self) -> None:
        self.path.write_text(json.dumps(self.data, ensure_ascii=False, indent=2),
                             encoding="utf-8")

    @property
    def offers_left(self) -> int:
        return max(0, int(self.data.get("max_per_month", 29)) - int(self.data["offers"]))

    def set_month_cap(self, cap: int) -> None:
        self.data["max_per_month"] = int(cap)
        self._save()

    def can_offer(self) -> tuple[bool, str]:
        self._roll()
        cap = int(self.data.get("max_per_month", 29))
        used = int(self.data["offers"])
        if used >= cap:
            return False, f"месячный лимит откликов исчерпан: {used}/{cap}"
        return True, f"осталось откликов: {cap - used}"

    def register_offer(self) -> int:
        self._roll()
        self.data["offers"] = int(self.data["offers"]) + 1
        self.data["last_action_ts"] = time.time()
        self._save()
        return int(self.data["offers"])

    def wait_gap(self, cfg: dict, rng: random.Random | None = None) -> float:
        """Сколько ещё ждать до следующего действия на бирже.

        Принимает и полный CFG, и готовый раздел pacing: раньше вызывающий
        передавал CFG["pacing"], а функция снова лезла в cfg["pacing"] и падала
        с KeyError уже после списания гранта.
        """
        r = rng or random
        pacing = cfg.get("pacing", cfg) if isinstance(cfg, dict) else {}
        lo, hi = pacing.get("bid_gap", [90, 150])
        need = r.uniform(float(lo), float(hi))
        elapsed = time.time() - float(self.data.get("last_action_ts", 0))
        left = max(0.0, need - elapsed)
        return round(left, 1)

    def mark_action(self) -> None:
        self.data["last_action_ts"] = time.time()
        self._save()
