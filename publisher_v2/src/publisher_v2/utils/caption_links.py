"""Find links and @mentions in a caption that the tenant never configured."""

from __future__ import annotations

import re
import unicodedata
from typing import TYPE_CHECKING

from publisher_v2.utils.captions import format_caption

if TYPE_CHECKING:
    from publisher_v2.config.schema import ApplicationConfig

# The repeats are bounded (DNS allows 63 characters per label) so long input stays fast.
_DOMAIN = r"(?:[^\W_](?:[\w\-]{0,61}[^\W_])?\.){1,10}(?:xn--[a-z0-9\-]{1,59}|[^\W\d_]{2,63})(?![^\W_])"
# In order: any scheme, email addresses, @mentions, then bare domains with an optional
# port, path or query. An underscore before a link may be Markdown italics.
_LINK_RE = re.compile(
    r"[a-z][a-z0-9+.\-]{0,30}://\S+"
    rf"|(?<![\w.+\-])[\w.+\-]{{1,64}}@{_DOMAIN}"
    r"|(?<![^\W_])@\w(?:[\w.\-]*\w)?"
    rf"|(?<![^\W_]){_DOMAIN}(?:[/:?#]\S*)?",
    re.IGNORECASE,
)
# No underscore or tilde: both can be the last character of a different, real name.
_TRAILING_PUNCTUATION = ".,;:!?)]}>'\"*’”»…"
# More different links than this are all rejected, without searching for each one.
_MAX_LINKS = 20


def _normalize(text: str) -> str:
    """Fold compatibility characters (such as full-width letters) and drop invisible ones."""
    visible = "".join(ch for ch in text if unicodedata.category(ch) != "Cf")
    return unicodedata.normalize("NFKC", visible)


def _is_configured(link: str, configured: str) -> bool:
    """True when ``link`` appears in the text as itself, not as part of a longer name."""
    return re.search(rf"(?<![\w@.\-]){re.escape(link)}(?![\w\-]|\.\w)", configured) is not None


def unlisted_links(caption: str, configured_text: str) -> list[str]:
    """The different links and @mentions in ``caption`` absent from ``configured_text``.

    Links are URLs, email addresses and bare domains. One counts as configured only
    when it appears there verbatim. ``word.Word`` without a space reads as a domain
    and is reported: chat clients may turn it into a link as well.
    """
    found = (match.group(0).rstrip(_TRAILING_PUNCTUATION) for match in _LINK_RE.finditer(_normalize(caption)))
    links = list(dict.fromkeys(link for link in found if link))
    if not links or len(links) > _MAX_LINKS:
        return links
    configured = _normalize(configured_text)
    return [link for link in links if not _is_configured(link, configured)]


def has_unlisted_link(platform: str, caption: str, configured_text: str, *, smart_hashtags: bool) -> bool:
    """Whether the caption, as written or as formatted for ``platform``, holds an unlisted link.

    Formatting can create one: removing a hashtag joins the text on either side of it.
    """
    formatted = format_caption(platform, caption, smart_hashtags=smart_hashtags)
    return any(unlisted_links(text, configured_text) for text in dict.fromkeys((caption, formatted)))


def configured_caption_text(config: ApplicationConfig) -> str:
    """Every text the tenant configured that may put a link or @mention in a caption."""
    from publisher_v2.core.models import CaptionSpec

    parts = [
        config.openai.system_prompt,
        config.openai.role_prompt,
        config.content.hashtag_string,
        *(config.content.voice_profile or []),
    ]
    for spec in CaptionSpec.for_platforms(config).values():
        parts += [spec.style, spec.guidance]
    return "\n".join(part for part in parts if part)
