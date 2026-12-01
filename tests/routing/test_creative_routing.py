"""Routing-snapshot tests for creative workflow skills.

These tests load ``evals/creative-evals.json`` and assert that each
positive-trigger prompt matches its target skill's trigger phrases using
word-boundary, stopword-filtered matching, and that each negative prompt does
NOT match any creative skill's trigger phrases.
"""

from __future__ import annotations

import re

CREATIVE_SKILLS = ("ads-dna", "ads-create", "ads-generate", "ads-photoshoot")

STOPWORDS = {
    "a", "an", "and", "or", "the", "to", "for", "from", "with", "my", "our",
    "of", "in", "on", "is", "are", "ads", "ad", "campaign", "campaigns",
}


def _normalize_word(word: str) -> str:
    if len(word) > 3 and word.endswith("s") and not word.endswith("ss"):
        return word[:-1]
    return word


def _content_words(text: str) -> set[str]:
    return {
        _normalize_word(token)
        for token in re.findall(r"\b[a-z0-9]+\b", text.lower())
        if len(token) > 2 and token not in STOPWORDS
    }


def _extract_triggers(description: str) -> list[str]:
    """Pull comma-separated trigger phrases out of a description's Use-when
    or Triggers-on tail. Returns lowercased phrases for comparison."""
    match = re.search(
        r"(?:Use when user says|Triggers on:)\s*(.+?)\.(?:\s|$)",
        description,
        re.IGNORECASE | re.DOTALL,
    )
    if not match:
        return []
    tail = match.group(1)
    raw_phrases = re.split(r",|\bor\b|\band\b", tail)
    return [phrase.strip().lower() for phrase in raw_phrases if phrase.strip()]


def _matching_triggers(prompt: str, description: str) -> list[str]:
    """Return trigger phrases whose stopword-filtered content words all appear
    as whole words in the prompt."""
    prompt_words = _content_words(prompt)
    matched: list[str] = []
    for phrase in _extract_triggers(description):
        phrase_words = _content_words(phrase)
        if phrase_words and phrase_words.issubset(prompt_words):
            matched.append(phrase)
    return matched


def test_positive_triggers_route_to_expected_skill(creative_evals, skill_descriptions):
    """Every positive eval entry must match at least one trigger phrase of its
    expected skill using word-boundary, stopword-filtered matching."""
    failures: list[str] = []
    for entry in creative_evals:
        if not entry["should_trigger"]:
            continue
        skill = entry["expected_skill"]
        desc = skill_descriptions.get(skill)
        if desc is None:
            failures.append(f"{entry['id']}: skill '{skill}' has no description")
            continue
        if not _extract_triggers(desc):
            failures.append(f"{entry['id']}: skill '{skill}' has no parseable trigger list")
            continue
        if not _matching_triggers(entry["prompt"], desc):
            failures.append(
                f"{entry['id']}: prompt '{entry['prompt'][:60]}' has no trigger match with {skill}"
            )
    assert not failures, "Routing regressions:\n  " + "\n  ".join(failures)


def test_negative_cases_have_listed_expected_skill(creative_evals, skill_descriptions):
    """Every negative case must reference a real non-creative skill AND must
    NOT match trigger phrases of any creative skill."""
    failures: list[str] = []
    for entry in creative_evals:
        if entry["should_trigger"]:
            continue
        expected = entry["expected_skill"]
        assert expected in skill_descriptions, (
            f"{entry['id']} references unknown skill: {expected}"
        )
        assert expected not in CREATIVE_SKILLS, (
            f"{entry['id']} negative case unexpectedly expects creative skill {expected}"
        )
        for creative_skill in CREATIVE_SKILLS:
            matches = _matching_triggers(entry["prompt"], skill_descriptions[creative_skill])
            if matches:
                failures.append(
                    f"{entry['id']}: negative prompt '{entry['prompt']}' matched "
                    f"{creative_skill} triggers {matches}"
                )
    assert not failures, "False-positive creative trigger matches:\n  " + "\n  ".join(failures)


def test_all_creative_skill_names_resolve(creative_evals, skill_descriptions):
    """Every expected_skill in the fixture must resolve to a real skill."""
    for entry in creative_evals:
        skill = entry["expected_skill"]
        assert skill in skill_descriptions, (
            f"{entry['id']} expects skill {skill!r} but it does not exist in any SKILL.md"
        )
