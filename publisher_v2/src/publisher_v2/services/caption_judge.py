"""LLM judge that scores one caption 1-5 for one photo against the tenant persona (PUB-103).

The judge runs only from ``scripts/caption_eval.py`` (``--calibrate``, ``--judge``)
until best-of-n selection (PUB-104) gives it a production call site. The OpenAI
client is injected, so the harness and the tests decide what it talks to.

No caption, persona, voice-example or reason text is ever logged or put in an
error message: the persona and voice profile are tenant material, and the
captions and reasons quote them.
"""

from __future__ import annotations

import dataclasses
import json
import logging
from collections.abc import Sequence
from dataclasses import dataclass
from typing import Any

from publisher_v2.core.exceptions import AIServiceError
from publisher_v2.core.models import ImageAnalysis
from publisher_v2.services.ai import _reasoning_request
from publisher_v2.utils.logging import log_json

logger = logging.getLogger(__name__)

# The longest reason kept from a reply (AC2).
MAX_REASON_CHARS = 300

RUBRIC = """You judge one social media caption written for one photograph.
Score it from 1 to 5 as a whole number against these criteria:
1. It names what is visible in this photograph, not a generic scene.
2. It is about the model, not the photographer.
3. It never invites the viewer's fantasies and never hints at what is not visible.
4. It uses no stock phrasing and does not repeat itself.
5. It sounds like the persona below and like the voice examples.

5 means publish as is. 4 means publish after a light touch. 3 means usable but flat.
2 means it needs rewriting. 1 means unusable.

Reply with a JSON object only: {"score": <integer 1-5>, "reason": "<one short sentence>"}."""

EMPTY_CAPTION_REASON = "empty caption"


@dataclass(frozen=True)
class JudgeVerdict:
    """One judged caption: a 1-5 ``score`` and a short ``reason`` (at most 300 characters)."""

    score: int
    reason: str


def _system_message(persona: str, voice_examples: Sequence[str]) -> str:
    parts = [RUBRIC, "", "Persona:", persona]
    if voice_examples:
        parts += ["", "Voice examples (captions the persona wrote):"]
        parts += [f"- {example}" for example in voice_examples]
    return "\n".join(parts)


def _user_message(analysis: ImageAnalysis, caption: str) -> str:
    """The analysis fields that are set, then the caption. Unset (empty) fields are left out."""
    lines = ["Photograph analysis:"]
    for field in dataclasses.fields(ImageAnalysis):
        value = getattr(analysis, field.name)
        if value is None or value is False or value == "" or value == []:
            continue
        rendered = ", ".join(str(item) for item in value) if isinstance(value, list) else str(value)
        lines.append(f"{field.name}: {rendered}")
    lines += ["", "Caption to judge:", caption]
    return "\n".join(lines)


def _parse_verdict(content: str | None) -> JudgeVerdict:
    """Parse a reply into a verdict. Errors never quote the reply (it can quote the caption)."""
    try:
        payload: Any = json.loads(content or "")
    except ValueError:
        raise AIServiceError("caption judge reply is not JSON") from None
    if not isinstance(payload, dict) or "score" not in payload:
        raise AIServiceError("caption judge reply has no score")
    raw = payload["score"]
    # bool is an int subclass; a JSON ``true`` is not a score.
    if isinstance(raw, bool) or not isinstance(raw, int | float):
        raise AIServiceError("caption judge score is not a number")
    if isinstance(raw, float) and not raw.is_integer():
        raise AIServiceError("caption judge score is not a whole number")
    score = int(raw)
    if not 1 <= score <= 5:
        raise AIServiceError("caption judge score is outside 1-5")
    reason = payload.get("reason")
    return JudgeVerdict(score=score, reason=(reason if isinstance(reason, str) else "")[:MAX_REASON_CHARS])


class CaptionJudge:
    """Scores captions 1-5 with one chat completion each.

    ``client`` is an ``AsyncOpenAI``-compatible object; ``model`` is the chat
    model the judge calls.
    """

    def __init__(self, client: Any, model: str) -> None:
        """Hold the injected client and the judge model name."""
        self.client = client
        self.model = model

    async def score(
        self,
        analysis: ImageAnalysis,
        caption: str,
        persona: str,
        voice_examples: Sequence[str] = (),
    ) -> JudgeVerdict:
        """Score ``caption`` for the photo ``analysis`` describes, against ``persona``.

        An empty or whitespace-only caption scores 1 without a call. A malformed
        reply raises :class:`AIServiceError` without the reply text.
        """
        if not caption.strip():
            return JudgeVerdict(score=1, reason=EMPTY_CAPTION_REASON)
        try:
            # Reasoning models reject ``temperature``: the production adapter (PUB-095) runs
            # them at effort "low" and drops it, as it does for vision. Others keep 0.
            request = _reasoning_request(
                {
                    "model": self.model,
                    "messages": [
                        {"role": "system", "content": _system_message(persona, voice_examples)},
                        {"role": "user", "content": _user_message(analysis, caption)},
                    ],
                    "response_format": {"type": "json_object"},
                    "temperature": 0,
                },
                stage="vision",
            )
            response = await self.client.chat.completions.create(**request)
        except Exception as exc:
            # Type name only: SDK messages can carry a partly masked key.
            raise AIServiceError(f"caption judge call failed ({type(exc).__name__})") from None
        try:
            content = response.choices[0].message.content
        except (AttributeError, IndexError, TypeError):
            raise AIServiceError("caption judge reply has no content") from None
        verdict = _parse_verdict(content)
        log_json(logger, logging.INFO, "caption_judge_scored", score=verdict.score, model=self.model)
        return verdict
