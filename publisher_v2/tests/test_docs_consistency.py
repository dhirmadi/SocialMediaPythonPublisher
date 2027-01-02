"""PUB-124: the contributor and agent documents must not contradict the code.

`CONTRIBUTING.md` stated the wrong licence, `SECURITY.md` listed versions that do
not exist, and several agent files taught INI configuration and an admin login
that were both removed. These checks keep the known failures from coming back.
"""

from __future__ import annotations

import re
import tomllib
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parents[2]

ROOT_DOCS = tuple(sorted(path.name for path in REPO_ROOT.glob("*.md")))

# The changelog is history: it may name what was removed.
GUIDANCE_DOCS = (
    *(name for name in ROOT_DOCS if name != "CHANGELOG.md"),
    ".cursorrules",
    "dotenv.v2.example",
    "docs_v2/04_Security_Privacy/SECURITY_PRIVACY.md",
    ".github/DEVELOPMENT.md",
    ".github/PULL_REQUEST_TEMPLATE.md",
    *(
        path.relative_to(REPO_ROOT).as_posix()
        for pattern in (
            "publisher_v2/AGENTS.md",
            "publisher_v2/tests/AGENTS.md",
            "publisher_v2/src/**/AGENTS.md",
            ".claude/agents/*.md",
            ".claude/commands/*.md",
            ".claude/rules/*.md",
            ".cursor/rules/*.mdc",
            ".cursor/commands/experts/*.md",
        )
        for path in sorted(REPO_ROOT.glob(pattern))
    ),
)

BANNED_TERMS = {
    "INI configuration": re.compile(r"\bINI\b|\.ini\b|\bCONFIG="),
    "password login": re.compile(
        r"password (?:admin )?login|web_admin_pw|ADMIN_PASSWORD|/api/admin/login", re.IGNORECASE
    ),
    "old admin model": re.compile(
        r"admin(?: mode)? requires (?:\*\*both\*\*|both|HTTP auth)|HTTP auth \+", re.IGNORECASE
    ),
    "replaced linters": re.compile(r"\bflake8\b|\bpylint\b", re.IGNORECASE),
    "another licence": re.compile(r"\bMIT\b"),
    "placeholder": re.compile(r"ORIGINAL_OWNER|\byourusername\b"),
}

# Exact text that may use a banned term because it says the thing is gone, or warns about leftovers.
_LEFTOVER_INI = (
    "`configfiles/*.ini` (leftovers from the removed INI path may still hold credentials), `*session.json`, "
    "`*.key`, `*.pem`. `publisher_v2/alembic.ini` is tooling config and carries no secrets."
)
ALLOWED = {
    "AGENTS.md": (_LEFTOVER_INI,),
    "CLAUDE.md": (
        _LEFTOVER_INI,
        "INI config was removed in #97 stage 4",
        "no password login may be added back (#137)",
        "(replaces black/isort/flake8)",
    ),
    ".claude/rules/web-security.md": (
        "there is no password login, and adding one back is forbidden",
        "Never add, keep or reintroduce a password login path",
    ),
}


def find_banned_terms(text: str, allowed: tuple[str, ...] = ()) -> list[str]:
    """Return ``line: label: text`` for every banned term outside the allowed sentences."""
    for sentence in allowed:
        text = text.replace(sentence, "")
    return [
        f"{number}: {label}: {line.strip()}"
        for number, line in enumerate(text.splitlines(), start=1)
        for label, pattern in BANNED_TERMS.items()
        if pattern.search(line)
    ]


@pytest.mark.parametrize("name", GUIDANCE_DOCS)
def test_guidance_documents_contain_no_banned_term(name: str) -> None:
    found = find_banned_terms((REPO_ROOT / name).read_text(), ALLOWED.get(name, ()))

    assert not found, f"{name} teaches something that was removed or is untrue: {found}"


def test_every_allowed_sentence_is_still_used() -> None:
    """A stale entry would silently allow the term if the sentence came back elsewhere."""
    unused = [
        (name, sentence)
        for name, sentences in ALLOWED.items()
        for sentence in sentences
        if sentence not in (REPO_ROOT / name).read_text()
    ]

    assert not unused, f"remove these entries from ALLOWED: {unused}"


@pytest.mark.parametrize(
    ("line", "label"),
    [
        ("Secrets come from `.env` and INI config.", "INI configuration"),
        ("make preview-v2 CONFIG=configfiles/fetlife.ini", "INI configuration"),
        ("Sign in with the password login.", "password login"),
        ("Set `web_admin_pw` first.", "password login"),
        ("admin requires HTTP auth + cookie", "old admin model"),
        ("- Admin mode requires **both**:", "old admin model"),
        ("endpoints remain protected by HTTP auth + admin cookie", "old admin model"),
        ("# ADMIN_PASSWORD=your-password", "password login"),
        ("flake8 .", "replaced linters"),
        ("licensed under the MIT License", "another licence"),
        ("git clone https://github.com/ORIGINAL_OWNER/x.git", "placeholder"),
    ],
)
def test_a_reintroduced_banned_term_is_reported(line: str, label: str) -> None:
    allowed_everywhere = tuple(sentence for sentences in ALLOWED.values() for sentence in sentences)

    found = find_banned_terms(f"first line\n{line}\n", allowed_everywhere)

    assert [entry.split(": ")[:2] for entry in found] == [["2", label]]


_FENCE = re.compile(r"^(```|~~~).*?^\1", re.MULTILINE | re.DOTALL)
_COMMENT = re.compile(r"<!--.*?-->", re.DOTALL)
_LINK = re.compile(r"\]\((?P<target>[^)\s]+)\)")
_HEADING = re.compile(r"^#{1,6}\s+(?P<text>.+?)\s*$", re.MULTILINE)


def _anchors(text: str) -> set[str]:
    """Return the anchors GitHub gives the headings: lower case, punctuation dropped, spaces to dashes."""
    headings = (match.group("text").lower() for match in _HEADING.finditer(_FENCE.sub("", text)))
    return {re.sub(r"[^\w\- ]", "", heading).replace(" ", "-") for heading in headings}


def find_broken_links(path: Path, text: str) -> list[str]:
    """Return the relative links in ``text`` whose file or heading does not exist."""
    broken = []
    for match in _LINK.finditer(_COMMENT.sub("", _FENCE.sub("", text))):
        target = match.group("target")
        if re.match(r"[a-z]+:", target):
            continue
        file_part, _, anchor = target.partition("#")
        linked = (path.parent / file_part) if file_part else path
        if not linked.exists():
            broken.append(target)
        elif anchor and linked.suffix == ".md":
            linked_text = linked.read_text() if file_part else text
            if anchor not in _anchors(linked_text):
                broken.append(target)
    return broken


@pytest.mark.parametrize("name", [*ROOT_DOCS, ".github/DEVELOPMENT.md"])
def test_relative_links_resolve(name: str) -> None:
    path = REPO_ROOT / name

    assert not find_broken_links(path, path.read_text())


def test_a_broken_link_or_anchor_is_reported() -> None:
    text = "# Real heading\n[a](DOCUMENTATION.md) [b](#missing) [c](#real-heading) [d](https://example.com/x)\n"

    assert find_broken_links(REPO_ROOT / "README.md", text) == ["DOCUMENTATION.md", "#missing"]


def test_every_licence_statement_is_gpl_3_or_later() -> None:
    project = tomllib.loads((REPO_ROOT / "pyproject.toml").read_text())["project"]
    assert project["license"] == {"text": "GPL-3.0-or-later"}
    assert "GNU GENERAL PUBLIC LICENSE\n                       Version 3" in (REPO_ROOT / "LICENSE").read_text()

    for name in ("README.md", "CONTRIBUTING.md"):
        text = (REPO_ROOT / name).read_text()
        section = re.split(r"^## .*License.*$", text, flags=re.MULTILINE)[-1]
        assert "GPL-3.0-or-later" in section, f"{name} does not state the licence of pyproject.toml"


_EMAIL = re.compile(r"[\w.+-]+@[\w-]+\.[\w.]+")


def test_security_policy_points_to_private_reporting_without_an_email_address() -> None:
    text = (REPO_ROOT / "SECURITY.md").read_text()

    assert "https://github.com/dhirmadi/SocialMediaPythonPublisher/security/advisories/new" in text
    assert not _EMAIL.findall(text)


def test_contributing_states_the_enforced_coverage_gate() -> None:
    addopts = tomllib.loads((REPO_ROOT / "pyproject.toml").read_text())["tool"]["pytest"]["ini_options"]["addopts"]
    (gate,) = [option.removeprefix("--cov-fail-under=") for option in addopts if "--cov-fail-under=" in option]

    percentages = set(re.findall(r"(\d+)\s?%", (REPO_ROOT / "CONTRIBUTING.md").read_text()))

    assert percentages == {gate}


_ROADMAP_LINK = re.compile(r"\((docs_v2/roadmap/(?:archive/)?PUB-\d{3}_[\w-]+\.md)\)")
_STATUS = re.compile(r"^\| \*\*Status:?\*\* \| (?P<status>[^|]+?) \|", re.MULTILINE)


def test_readme_priorities_are_open_roadmap_items() -> None:
    """README promoted two publishers for months after they were deferred."""
    targets = _ROADMAP_LINK.findall((REPO_ROOT / "README.md").read_text())
    assert targets, "README no longer names a current priority"

    for target in targets:
        status = _STATUS.search((REPO_ROOT / target).read_text())
        assert status is not None, f"{target} has no status row"
        assert status.group("status").split()[0] in {"Proposal", "Not", "In"}, f"{target} is {status.group('status')}"


def test_view_permission_docstring_states_the_real_default() -> None:
    from publisher_v2.config.schema import FeaturesConfig
    from publisher_v2.web.app import verify_view_permissions

    default = FeaturesConfig.model_fields["auto_view_enabled"].default
    docstring = verify_view_permissions.__doc__ or ""

    assert f"FEATURE_AUTO_VIEW={str(default).lower()} (the default)" in docstring
    assert docstring.count("default") == 1
