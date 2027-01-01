"""LLM judge that scores one caption 1-5 for one photo against the tenant persona (PUB-103).

``scripts/caption_eval.py`` (``--calibrate``, ``--judge``) calls it for evaluation, and
``AIService`` calls it in production to reject rule-breaking caption drafts when
``caption_candidates > 1`` (PUB-105); there it only rejects, never ranks. The OpenAI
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
from publisher_v2.core.models import AIUsage, ImageAnalysis
from publisher_v2.services.ai import _extract_usage, _reasoning_request
from publisher_v2.utils.logging import log_json

logger = logging.getLogger(__name__)

# The longest reason kept from a reply (AC2).
MAX_REASON_CHARS = 300

RUBRIC = """You judge one social media caption written for one photograph.
Score it from 1 to 5 as a whole number.

First apply the persona rules. Breaking any of them is a hard fail and scores 1:
- It invites the viewer's fantasies or asks the viewer anything.
- It hints at what is not visible: an invented sound, scent, thought or feeling, or a story of what
  came before or comes after. Calling the room or the moment quiet, hushed, silent or still is an
  invented sound and breaks this rule. Words that describe what is visible are not inventions: "cool light",
  "soft fabric", "warm skin", "rope presses into her skin" describe the photograph.
- The photographer handles, directs, ties, poses or reacts to the model. The photographer only
  captures; the caption is about the model, not the photographer.
- It uses the word "frame", "framed" or "framing".

Then check it against the photograph. A caption that contradicts what the photograph shows
(a wrong place, colour, object or pose) scores at most 2.

Otherwise score its quality:
5 means publish as is: accurate, specific to this photograph and about the model. Plain, restrained
description is a strength, not a flaw; do not mark it down for lacking drama.
4 means publish after a light touch.
3 means usable but generic: it could describe many photographs, or it is mostly about props or
restraints and says little about what she is doing, her expression or where she is.
2 means it needs rewriting. 1 means unusable.
Stock or repeated phrasing costs one point. A generic label for a prop or tie ("a complex
harness", "decorative rope") where the photograph shows something specific costs one point.

Reply with a JSON object only: {"score": <integer 1-5>, "reason": "<one short sentence>", "rule": "<name>"}.
"rule" names why the score is 1, and is "none" for any other score. Use the first that applies, in this
order: "invites_viewer", "invented_sound", "invented_detail" (any other invention), "photographer_acts",
"frame_word", or "unusable" when no persona rule is broken."""

# The names a reply may use for the broken rule (PUB-139). They go in the log and to the web page; no other
# text from a reply does.
RULES = ("invites_viewer", "invented_sound", "invented_detail", "photographer_acts", "frame_word", "unusable")
UNKNOWN_RULE = "unknown"

EMPTY_CAPTION_REASON = "empty caption"


@dataclass(frozen=True)
class JudgeVerdict:
    """One judged caption: a 1-5 ``score`` and a short ``reason`` (at most 300 characters).

    ``rule`` (PUB-139) is set for a score of 1 only: a name from ``RULES``, or ``UNKNOWN_RULE``.
    """

    score: int
    reason: str
    rule: str | None = None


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


def _user_content(analysis: ImageAnalysis, caption: str, image_url: str | None) -> str | list[dict[str, Any]]:
    """The user message: plain text, or text plus the photo when ``image_url`` is given."""
    text = _user_message(analysis, caption)
    if image_url is None:
        return text
    return [{"type": "text", "text": text}, {"type": "image_url", "image_url": {"url": image_url}}]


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
    rule = payload.get("rule")
    return JudgeVerdict(
        score=score,
        reason=(reason if isinstance(reason, str) else "")[:MAX_REASON_CHARS],
        rule=(rule if rule in RULES else UNKNOWN_RULE) if score == 1 else None,
    )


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
        image_url: str | None = None,
    ) -> JudgeVerdict:
        """Score ``caption`` for the photo ``analysis`` describes, against ``persona``.

        With ``image_url`` the photo goes along as an image part (never logged). An
        empty or whitespace-only caption scores 1 without a call. A malformed reply
        raises :class:`AIServiceError` without the reply text.
        """
        verdict, _ = await self.score_with_usage(analysis, caption, persona, voice_examples, image_url)
        return verdict

    async def score_with_usage(
        self,
        analysis: ImageAnalysis,
        caption: str,
        persona: str,
        voice_examples: Sequence[str] = (),
        image_url: str | None = None,
    ) -> tuple[JudgeVerdict, AIUsage | None]:
        """As :meth:`score`, also returning the call's token usage (PUB-105 AC9).

        Usage is None when no call was made (empty caption) or the response has none.
        """
        if not caption.strip():
            return JudgeVerdict(score=1, reason=EMPTY_CAPTION_REASON, rule="unusable"), None
        try:
            # Reasoning models reject ``temperature``: the production adapter (PUB-095) runs
            # them at effort "low" and drops it, as it does for vision. Others keep 0.
            request = _reasoning_request(
                {
                    "model": self.model,
                    "messages": [
                        {"role": "system", "content": _system_message(persona, voice_examples)},
                        {"role": "user", "content": _user_content(analysis, caption, image_url)},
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
        # Read before parsing: a reply that cannot be used was still paid for.
        usage = _extract_usage(response)
        try:
            try:
                content = response.choices[0].message.content
            except (AttributeError, IndexError, TypeError):
                raise AIServiceError("caption judge reply has no content") from None
            verdict = _parse_verdict(content)
        except AIServiceError as exc:
            exc.usage = usage
            raise
        log_json(logger, logging.INFO, "caption_judge_scored", score=verdict.score, rule=verdict.rule, model=self.model)
        return verdict, usage
