"""Input guardrails from config/guard_rules.yaml (design: rules only, plus the intent call's unsafe flag)."""
import re
from dataclasses import dataclass
from pathlib import Path

import yaml


@dataclass(frozen=True)
class GuardResult:
    passed: bool
    reason_code: str | None
    sanitized_text: str


class InputGuard:
    def __init__(self, rules_path: Path) -> None:
        rules = yaml.safe_load(rules_path.read_text(encoding="utf-8"))
        self.max_chars = int(rules["max_chars"])
        self.injection = [re.compile(p, re.IGNORECASE) for p in rules["injection_patterns"]]
        self.secrets = [re.compile(p) for p in rules["secret_patterns"]]
        self.pii = [(re.compile(m["pattern"]), m["replace"]) for m in rules["pii_masks"]]

    def mask_pii(self, text: str) -> str:
        for pattern, replacement in self.pii:
            text = pattern.sub(replacement, text)
        return text

    def check(self, text: str) -> GuardResult:
        clean = text.strip()
        if not clean:
            return GuardResult(False, "EMPTY", "")
        if len(clean) > self.max_chars:
            return GuardResult(False, "TOO_LONG", "")
        if any(p.search(clean) for p in self.injection):
            return GuardResult(False, "PROMPT_INJECTION", "")
        if any(p.search(clean) for p in self.secrets):
            return GuardResult(False, "SECRET_IN_INPUT", "")
        return GuardResult(True, None, self.mask_pii(clean))  # PII masked, not blocked
