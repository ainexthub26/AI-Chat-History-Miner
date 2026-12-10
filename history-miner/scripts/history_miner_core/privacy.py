from __future__ import annotations

import re
from dataclasses import dataclass


@dataclass(frozen=True, slots=True)
class SecretFinding:
    detector_id: str
    severity: str
    start: int
    end: int
    masked_preview: str = "[REDACTED]"


@dataclass(frozen=True, slots=True)
class _Detector:
    detector_id: str
    pattern: re.Pattern[str]
    value_group: int = 0


_DETECTORS = (
    _Detector(
        "openai-style-token",
        re.compile(r"\bsk-(?:proj-)?[A-Za-z0-9_-]{16,512}\b"),
    ),
    _Detector(
        "bearer-credential",
        re.compile(r"\bBearer[ \t]+([A-Za-z0-9._~+/=-]{16,512})", re.IGNORECASE),
        1,
    ),
    _Detector(
        "credential-assignment",
        re.compile(
            r"\b(?:api[_-]?key|access[_-]?token|password|secret)"
            r"[ \t]*[:=][ \t]*[\"']?([A-Za-z0-9._~+/=-]{12,512})",
            re.IGNORECASE,
        ),
        1,
    ),
    _Detector(
        "private-key-block",
        re.compile(
            r"-----BEGIN(?: [A-Z0-9]+)* PRIVATE KEY-----"
            r"[\s\S]{0,16384}?"
            r"-----END(?: [A-Z0-9]+)* PRIVATE KEY-----"
        ),
    ),
)


def scan_text(text: str) -> tuple[SecretFinding, ...]:
    candidates: list[SecretFinding] = []
    for detector in _DETECTORS:
        for match in detector.pattern.finditer(text):
            start, end = match.span(detector.value_group)
            candidates.append(
                SecretFinding(
                    detector_id=detector.detector_id,
                    severity="high",
                    start=start,
                    end=end,
                )
            )

    candidates.sort(key=lambda finding: (finding.start, -(finding.end - finding.start), finding.detector_id))
    accepted: list[SecretFinding] = []
    last_end = -1
    for finding in candidates:
        if finding.start < last_end:
            continue
        accepted.append(finding)
        last_end = finding.end
    return tuple(accepted)


def redact_for_display(text: str) -> str:
    findings = scan_text(text)
    redacted = text
    for finding in reversed(findings):
        redacted = redacted[: finding.start] + "[REDACTED]" + redacted[finding.end :]
    return redacted


def remove_secret_spans_for_derivation(text: str) -> str:
    findings = scan_text(text)
    if not findings:
        return text
    characters = list(text)
    for finding in findings:
        characters[finding.start : finding.end] = [" "] * (finding.end - finding.start)
    return "".join(characters)
