"""Output validation (design: citations exist, numbers come from the cited sources, no PII)."""
import re
from dataclasses import dataclass

MARKER = re.compile(r"\[S(\d+)\]")
NUMBER = re.compile(r"\d[\d,]*(?:\.\d+)?")

# Models write citations in different shapes. All become the one shape [S1].
GROUPED = re.compile(r"\[\s*(S\d+(?:\s*[,;]\s*S\d+)+)\s*\]")   # [S1, S2]
FULLWIDTH = re.compile(r"【\s*S?(\d+)[^】]*】")                    # 【S1】, 【S1†L1-L3】, 【1】
ROUND = re.compile(r"\(\s*S(\d+)\s*\)")                          # (S1)


def normalize_markers(text: str) -> str:
    text = GROUPED.sub(
        lambda m: "".join(f"[{part.strip()}]" for part in re.split(r"[,;]", m.group(1))), text
    )
    text = FULLWIDTH.sub(lambda m: f"[S{m.group(1)}]", text)
    return ROUND.sub(lambda m: f"[S{m.group(1)}]", text)


def _numbers(text: str) -> set[str]:
    return {n.replace(",", "").rstrip(".") for n in NUMBER.findall(MARKER.sub(" ", text))}


@dataclass(frozen=True)
class ValidationResult:
    ok: bool
    reason: str | None
    used_markers: list[int]
    text: str  # the answer with citations in the [S1] shape


def validate_answer(answer: str, sources: list[dict]) -> ValidationResult:
    """sources[i] is S(i+1)."""
    text = normalize_markers(answer)
    used = sorted({int(n) for n in MARKER.findall(text)})
    if not used:
        return ValidationResult(False, "NO_CITATION", [], text)
    if any(n < 1 or n > len(sources) for n in used):
        return ValidationResult(False, "UNKNOWN_SOURCE", used, text)
    cited_text = " ".join(sources[n - 1]["content"] for n in used)
    if _numbers(text) - _numbers(cited_text):
        return ValidationResult(False, "UNGROUNDED_NUMBER", used, text)
    return ValidationResult(True, None, used, text)
