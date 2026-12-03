"""
THE QUERY TEXT, before and after PostgreSQL (Phase 6). Pure functions, no
database: tests/test_search_text.py checks them on thousands of random
strings (Hypothesis).

    clean_query()         remove what PostgreSQL can't store (NUL) or what
                          would confuse our highlight markers
    parse_query()         the words for websearch_to_tsquery + the LAST word
                          as a prefix ("corou" -> corou:*), for search-as-you-type
    any_word_query()      "rag pipeline" -> "rag or pipeline", the fallback
                          when no document has ALL the words
    query_words()         the words with their positions, for "did you mean"
    edit_distance()       how many typos apart two words are
    choose_correction()   the best vocabulary word for a misspelled one
    highlight_parts()     ts_headline's marked-up text -> [{text, highlighted}]

SEARCH AS YOU TYPE
------------------
Both apps search while you type (300 ms debounce). Full-text search matches
WHOLE words: "corou" finds nothing, because no document contains the word
"corou". So the last word, the one still being typed, becomes a PREFIX
query, `'corou':*` (every lexeme starting with "corou"). The words before
it are complete, and go to websearch_to_tsquery as usual:

    "kotlin corou"   ->  websearch_to_tsquery('kotlin') && to_tsquery('''corou'':*')
    "kotlin corou "  ->  websearch_to_tsquery('kotlin corou ')   (a space: the word is finished)

Not for the websearch operators: `-corou` (exclude), `"jetpack comp` (inside
a quoted phrase), a final `or`, or the word right after an `or` (the prefix
is ANDed with the rest, which would turn "room or datas" into an AND).

TYPO DISTANCE: WHY OUR OWN FUNCTION?
------------------------------------
pg_trgm's similarity counts shared 3-letter pieces. It is GREAT for finding
candidates fast (a GiST index), but it punishes swapped letters: "kotiln"
vs "kotlin" scores only 0.27, below its usual 0.3 cut-off. The most common
typo is two swapped letters, so the final choice uses the OPTIMAL STRING
ALIGNMENT distance: Levenshtein (insert, delete, replace) plus "swap two
neighbours" as ONE edit. "kotiln" -> "kotlin" = 1 edit.
"""

import re
import unicodedata
from dataclasses import dataclass

MIN_PREFIX_LENGTH = 2
MIN_CORRECTABLE_LENGTH = 3
MAX_TERM_LENGTH = 60

# ts_headline wraps every match in these two characters. They come from
# Unicode's "private use" area: no font draws them and no content uses them,
# so they can't collide with real text (clean_query removes them from queries).
HIGHLIGHT_START = ""
HIGHLIGHT_STOP = ""

WORD = re.compile(r"[^\W_]+")  # letters and digits (any alphabet), no underscore


def clean_query(raw: str) -> str:
    """
    Control characters (NUL can't even be stored in PostgreSQL text) and our
    highlight markers become spaces. "/" too: the index does the same
    (app/models/search.py weighted_vector_sql), so "async/await" is two words
    on both sides.
    """
    characters = []
    for character in raw:
        if character in (HIGHLIGHT_START, HIGHLIGHT_STOP, "/"):
            characters.append(" ")
        elif unicodedata.category(character) in ("Cc", "Cs") and not character.isspace():
            characters.append(" ")
        else:
            characters.append(character)
    return "".join(characters)


def normalize_word(word: str) -> str:
    """'Café' -> 'cafe': lower-case, accents removed (what PostgreSQL's lower(unaccent()) does)."""
    decomposed = unicodedata.normalize("NFKD", word)
    letters = []
    for character in decomposed:
        if not unicodedata.combining(character):
            letters.append(character)
    return "".join(letters).lower()


@dataclass(frozen=True)
class ParsedQuery:
    words: str  # for websearch_to_tsquery
    prefix: str | None  # for to_tsquery(... ':*'), already quoted; None = no prefix part

    def is_blank(self) -> bool:
        return self.prefix is None and WORD.search(self.words) is None


def parse_query(raw: str) -> ParsedQuery:
    text = clean_query(raw)
    match = re.search(r"[^\W_]+$", text)
    if match is None:
        return ParsedQuery(text, None)
    word = match.group()
    before = text[: match.start()]
    if before and not before[-1].isspace():
        return ParsedQuery(text, None)  # "-corou", '"corou', "c#corou": an operator or a glued word
    if before.count('"') % 2 == 1:
        return ParsedQuery(text, None)  # inside an open "quoted phrase"
    if word.lower() == "or" or len(word) < MIN_PREFIX_LENGTH:
        return ParsedQuery(text, None)
    if re.search(r"(^|\s)or\s+$", before, re.IGNORECASE):
        # "room or datas": the prefix would be ANDed with the rest
        # (&&), turning "room OR datastore" into "room AND datastore".
        return ParsedQuery(text, None)
    # Quoted ('corou':*) so to_tsquery reads it as ONE term whatever its
    # letters; a WORD match can never contain a quote.
    return ParsedQuery(before, f"'{word.lower()}':*")


def any_word_query(text: str) -> str | None:
    """
    "rag pipeline" -> "rag or pipeline": the fallback when no document has
    every word. ts_rank still puts documents matching MORE words first.
    None when it can't help (one word) or would ignore what the learner
    asked for on purpose: a "quoted phrase" or an -excluded word.
    """
    cleaned = clean_query(text)
    if '"' in cleaned or re.search(r"(^|\s)-", cleaned):
        return None
    words = []
    for word in WORD.findall(cleaned):
        if word.lower() != "or":
            words.append(word)
    if len(words) < 2:
        return None
    return " or ".join(words)


@dataclass(frozen=True)
class QueryWord:
    start: int
    end: int
    normalized: str

    def correctable(self) -> bool:
        if not MIN_CORRECTABLE_LENGTH <= len(self.normalized) <= MAX_TERM_LENGTH:
            return False
        for character in self.normalized:
            if character.isdigit():
                return False
        return True


def query_words(text: str) -> list[QueryWord]:
    words = []
    for match in WORD.finditer(text):
        words.append(QueryWord(match.start(), match.end(), normalize_word(match.group())))
    return words


def edit_distance(a: str, b: str) -> int:
    """
    OPTIMAL STRING ALIGNMENT distance (dynamic programming, the classic
    interview table). row[i][j] = edits to turn a[:i] into b[:j]:

        replace/keep  row[i-1][j-1] + (0 if same letter else 1)
        delete        row[i-1][j] + 1
        insert        row[i][j-1] + 1
        swap          row[i-2][j-2] + 1   when a[i-1]a[i-2] == b[j-2]b[j-1]
    """
    rows = []
    for i in range(len(a) + 1):
        rows.append([0] * (len(b) + 1))
        rows[i][0] = i
    for j in range(len(b) + 1):
        rows[0][j] = j
    for i in range(1, len(a) + 1):
        for j in range(1, len(b) + 1):
            cost = 0 if a[i - 1] == b[j - 1] else 1
            best = min(rows[i - 1][j] + 1, rows[i][j - 1] + 1, rows[i - 1][j - 1] + cost)
            if i > 1 and j > 1 and a[i - 1] == b[j - 2] and a[i - 2] == b[j - 1]:
                best = min(best, rows[i - 2][j - 2] + 1)
            rows[i][j] = best
    return rows[len(a)][len(b)]


def max_typos(word: str) -> int:
    """
    Short words allow fewer typos (Elasticsearch's "fuzziness: AUTO" rule):
    3-5 letters: 1 ("vectr" -> "vector"), 6+: 2 ("kotiln" -> "kotlin").
    With 2 typos for 5 letters, the half-typed "corou" became "core".
    """
    if len(word) <= 5:
        return 1
    return 2


def choose_correction(word: str, candidates: list[tuple[str, int]]) -> str | None:
    """
    candidates: (term, document_count) from the trigram index. The closest
    term within max_typos wins; then the more common one; then A-Z (so the
    answer never depends on the database's row order).
    """
    best = None
    best_key = None
    for term, document_count in candidates:
        if term == word:
            return None  # the word exists: nothing to correct
        distance = edit_distance(word, term)
        if distance > max_typos(word):
            continue
        key = (distance, -document_count, term)
        if best_key is None or key < best_key:
            best = term
            best_key = key
    return best


def apply_corrections(text: str, corrections: dict[int, tuple[int, str]]) -> str:
    """{start: (end, new word)} -> the text with those words replaced (the rest kept as typed)."""
    pieces = []
    position = 0
    for start in sorted(corrections):
        end, replacement = corrections[start]
        pieces.append(text[position:start])
        pieces.append(replacement)
        position = end
    pieces.append(text[position:])
    return "".join(pieces)


def highlight_parts(marked: str | None) -> list[tuple[str, bool]]:
    """
    "Use \\ue000coroutines\\ue001 for..." -> [("Use ", False), ("coroutines", True), (" for...", False)]

    Parts, not offsets: Kotlin counts string positions in UTF-16 units,
    Swift in grapheme clusters, Python in code points, so an emoji before
    the match would shift offsets differently on each platform. A list of
    parts renders the same everywhere (AnnotatedString, AttributedString).
    """
    if not marked:
        return []
    parts: list[tuple[str, bool]] = []
    current = []
    highlighted = False
    for character in marked:
        if character in (HIGHLIGHT_START, HIGHLIGHT_STOP):
            if current:
                parts.append(("".join(current), highlighted))
                current = []
            highlighted = character == HIGHLIGHT_START
        else:
            current.append(character)
    if current:
        parts.append(("".join(current), highlighted))

    merged: list[tuple[str, bool]] = []
    for part_text, part_highlighted in parts:
        if merged and merged[-1][1] == part_highlighted:
            merged[-1] = (merged[-1][0] + part_text, part_highlighted)
        else:
            merged.append((part_text, part_highlighted))
    return merged
