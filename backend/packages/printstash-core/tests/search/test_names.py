"""Name tolerance accepts a single edit without weakening short keyword matching."""

from itertools import product

import pytest

from printstash_core.search.names import nearby_spellings, one_edit_apart


def _describes(spellings, word):
    return word in spellings.words or any(
        len(word) == len(gap.prefix) + 1 + len(gap.suffix)
        and word.startswith(gap.prefix)
        and word.endswith(gap.suffix)
        for gap in spellings.gaps
    )


class TestOneEditApart:
    @pytest.mark.parametrize(
        ("left", "right"),
        [
            ("specter", "spectre"),
            ("holder", "holer"),
            ("holder", "hollder"),
            ("holder", "holfer"),
            ("holder", "holders"),
            ("holder", "xholder"),
        ],
        ids=["transpose", "delete", "insert", "substitute", "suffix", "prefix"],
    )
    def test_accepts_one_edit(self, left, right):
        assert one_edit_apart(left, right)

    @pytest.mark.parametrize(
        ("left", "right"),
        [("holder", "holder"), ("holder", "hacker"), ("goose", "looser")],
        ids=["equal", "two-substitutions", "two-edits"],
    )
    def test_rejects_non_matches(self, left, right):
        assert not one_edit_apart(left, right)


class TestNearbySpellings:
    @pytest.mark.parametrize(
        "token", ["cat", "", "boat"], ids=["short", "empty", "four"]
    )
    def test_rejects_short_tokens(self, token):
        with pytest.raises(ValueError, match="search_spelling_token_too_short"):
            nearby_spellings(token)

    @pytest.mark.parametrize("token", ["abcab", "aabbc", "caaaa", "bécab"])
    def test_describes_exactly_the_single_edits(self, token):
        spellings = nearby_spellings(token)
        candidates = [
            "".join(letters)
            for length in range(3, 8)
            for letters in product("abcé" if "é" in token else "abc", repeat=length)
        ]
        assert [word for word in candidates if _describes(spellings, word)] == [
            word for word in candidates if word == token or one_edit_apart(token, word)
        ]

    @pytest.mark.parametrize(
        ("word", "described"),
        [("éracket", False), ("béacket", False), ("brécket", True)],
        ids=["first", "second", "third"],
    )
    def test_accepts_any_character_after_the_first_two(self, word, described):
        assert _describes(nearby_spellings("bracket"), word) is described

    def test_bounds_probes_for_the_longest_token(self):
        spellings = nearby_spellings("a" * 128)
        assert len(spellings.words) < 200
        assert len(spellings.gaps) == 253
