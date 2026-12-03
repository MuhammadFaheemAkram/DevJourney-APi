"""
The query text's rules (app/domain/search_text.py), on thousands of random
strings (Hypothesis). Pure functions: no database, milliseconds per test.
"""

import re

from hypothesis import given, settings
from hypothesis import strategies as st

from app.domain.search_text import (
    HIGHLIGHT_START,
    any_word_query,
    HIGHLIGHT_STOP,
    apply_corrections,
    choose_correction,
    clean_query,
    edit_distance,
    highlight_parts,
    max_typos,
    normalize_word,
    parse_query,
    query_words,
)

SETTINGS = settings(max_examples=400, deadline=None)
short_words = st.text(alphabet="abcdefgh", max_size=8)


# ------------------------------------------------------------------ edit_distance


def test_edit_distance_examples():
    assert edit_distance("kotiln", "kotlin") == 1  # a swap is ONE edit (Levenshtein says 2)
    assert edit_distance("corutines", "coroutines") == 1
    assert edit_distance("room", "rooms") == 1
    assert edit_distance("", "abc") == 3
    assert edit_distance("flow", "flow") == 0


@SETTINGS
@given(short_words, short_words)
def test_edit_distance_is_symmetric_and_bounded(a, b):
    distance = edit_distance(a, b)
    assert distance == edit_distance(b, a)
    assert (distance == 0) == (a == b)
    assert abs(len(a) - len(b)) <= distance <= max(len(a), len(b))


@SETTINGS
@given(st.text(alphabet="abcdefgh", min_size=1, max_size=8), st.data())
def test_one_typo_is_distance_one(word, data):
    """Delete, insert, replace or swap ONE letter: never more than 1 edit away."""
    index = data.draw(st.integers(min_value=0, max_value=len(word) - 1))
    letter = data.draw(st.sampled_from("abcdefgh"))
    typos = [
        word[:index] + word[index + 1 :],
        word[:index] + letter + word[index:],
        word[:index] + letter + word[index + 1 :],
    ]
    if index + 1 < len(word):
        typos.append(word[:index] + word[index + 1] + word[index] + word[index + 2 :])
    for typo in typos:
        assert edit_distance(word, typo) <= 1, (word, typo)


# -------------------------------------------------------------- choose_correction


@SETTINGS
@given(
    st.text(alphabet="abcdef", min_size=3, max_size=8),
    st.lists(st.tuples(st.text(alphabet="abcdef", min_size=1, max_size=9), st.integers(1, 9)), max_size=10),
    st.randoms(),
)
def test_the_correction_is_close_and_never_depends_on_row_order(word, candidates, shuffler):
    choice = choose_correction(word, candidates)
    shuffled = list(candidates)
    shuffler.shuffle(shuffled)
    assert choose_correction(word, shuffled) == choice
    if choice is not None:
        assert choice != word
        assert edit_distance(word, choice) <= max_typos(word)
    if any(term == word for term, _count in candidates):
        assert choice is None  # a known word is never "corrected"


def test_the_closest_then_the_most_common_wins():
    candidates = [("roam", 50), ("rook", 1), ("room", 9)]
    # rook and room: 1 edit each, room is more common; roam is 2 edits away
    assert choose_correction("roon", candidates) == "room"
    assert choose_correction("roon", [("swift", 50)]) is None  # too far


# ------------------------------------------------------------------- parse_query


def test_parse_query_examples():
    assert parse_query("kotlin corou").prefix == "'corou':*"
    assert parse_query("kotlin corou").words == "kotlin "
    for no_prefix in ("kotlin corou ", "-corou", '"jetpack comp', "kotlin or", "room or datas", "x", "c++"):
        assert parse_query(no_prefix).prefix is None, no_prefix
    assert parse_query("async/await").prefix == "'await':*"  # the slash is a space


@SETTINGS
@given(st.text(max_size=40))
def test_parse_query_never_lets_syntax_into_the_prefix(raw):
    parsed = parse_query(raw)
    cleaned = clean_query(raw)
    if parsed.prefix is None:
        assert parsed.words == cleaned
    else:
        # one quoted run of letters/digits: to_tsquery can always read it
        assert re.fullmatch(r"'[^\W_]+':\*", parsed.prefix), parsed.prefix
        assert cleaned.startswith(parsed.words)
    assert "\x00" not in parsed.words and HIGHLIGHT_START not in parsed.words


# ------------------------------------------------------------- words, corrections


def test_words_are_normalized_like_postgres():
    words = query_words("Café, Résumé & SQLite3!")
    assert [word.normalized for word in words] == ["cafe", "resume", "sqlite3"]
    assert [word.correctable() for word in words] == [True, True, False]  # digits: never corrected
    assert normalize_word("ÉCOLE") == "ecole"


@SETTINGS
@given(st.text(max_size=40))
def test_no_correction_keeps_the_text(raw):
    assert apply_corrections(raw, {}) == raw


def test_corrections_keep_everything_else_as_typed():
    raw = 'Structured "Concurrrency"!'
    corrections = {}
    for word in query_words(raw):
        if word.normalized == "concurrrency":
            corrections[word.start] = (word.end, "concurrency")
    assert apply_corrections(raw, corrections) == 'Structured "concurrency"!'


# ------------------------------------------------------------- highlight_parts


@SETTINGS
@given(st.lists(st.tuples(st.text(alphabet="ab c", min_size=1, max_size=5), st.booleans()), max_size=6))
def test_highlight_parts_round_trip(pieces):
    marked = ""
    for piece_text, highlighted in pieces:
        marked += f"{HIGHLIGHT_START}{piece_text}{HIGHLIGHT_STOP}" if highlighted else piece_text
    parts = highlight_parts(marked)
    assert "".join(part_text for part_text, _ in parts) == "".join(piece_text for piece_text, _ in pieces)
    for (_, first), (_, second) in zip(parts, parts[1:]):
        assert first != second  # neighbours are merged: no two plain parts in a row
    for part_text, _ in parts:
        assert part_text  # no empty parts


def test_highlight_parts_example():
    marked = f"Use {HIGHLIGHT_START}coroutines{HIGHLIGHT_STOP} wisely"
    assert highlight_parts(marked) == [("Use ", False), ("coroutines", True), (" wisely", False)]
    assert highlight_parts(None) == [] and highlight_parts("") == []


def test_clean_query_removes_what_postgres_cannot_store():
    assert clean_query("a\x00b\x07c/d") == "a b c d"
    assert clean_query("tab\tand\nnewline") == "tab\tand\nnewline"  # whitespace stays (it separates words)


# ---------------------------------------------------------------- any_word_query


def test_any_word_query_examples():
    assert any_word_query("rag pipeline") == "rag or pipeline"
    assert any_word_query("Kotlin, Flow & Room!") == "Kotlin or Flow or Room"
    assert any_word_query("room or datastore") == "room or datastore"  # no "or or"
    for no_fallback in ("room", '"rag pipeline"', "rag -pipeline", "!!!"):
        assert any_word_query(no_fallback) is None, no_fallback


@SETTINGS
@given(st.text(max_size=40))
def test_any_word_query_is_plain_words_joined_by_or(raw):
    result = any_word_query(raw)
    if result is not None:
        words = result.split(" or ")
        assert len(words) >= 2
        for word in words:
            assert re.fullmatch(r"[^\W_]+", word) and word.lower() != "or"
        assert parse_query(result).prefix is None  # the last word follows an "or": never a prefix
