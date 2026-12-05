"""Keyword terms for Azerbaijani, Turkish and English (a port of the BE KnowledgeTermNormalizer).

Each word is indexed as up to three terms, so different spellings and word forms meet:
1. the word itself (exact matches score highest, since they also match the terms below)
2. its accent-folded form (qiymət → qiymet, şirkət → sirket) for text typed without diacritics
3. a light stem of the folded form with common AZ/TR inflection endings removed
   (qiymətlərimizdən → qiymet)

The stemmer only strips inflection (plural, case, possessive, copula), never derivation, and keeps
a minimum stem length, so it stays conservative on English. The same expansion runs on documents
(at ingestion) and on queries, so both sides use the same terms.
"""

import re

_WORD_RE = re.compile(r"[^\W_]+", re.UNICODE)

_FOLD = str.maketrans({"ə": "e", "Ə": "e", "ı": "i", "İ": "i", "î": "i", "ş": "s", "ç": "c", "ğ": "g", "ö": "o",
                       "ü": "u", "û": "u", "â": "a", "̇": None})  # fmt: skip

_MIN_STEMMABLE = 4
_MIN_STEM = 3
_MIN_STEM_SINGLE_LETTER_SUFFIX = 4
_MAX_PASSES = 4
# Folded inflection endings, longest first so the longest match wins in each pass.
_SUFFIXES = (
    "imiz", "umuz", "iniz", "unuz",  # possessive plural
    "ndan", "nden",  # ablative after a possessive
    "dan", "den", "tan", "ten",  # ablative
    "nda", "nde",  # locative after a possessive
    "lar", "ler",  # plural
    "nin", "nun",  # genitive after a vowel
    "dir", "dur", "tir", "tur",  # copula
    "ile", "yla", "yle",  # instrumental
    "miz", "muz", "niz", "nuz",  # possessive plural after a vowel
    "da", "de", "ta", "te",  # locative
    "in", "un",  # genitive
    "ya", "ye",  # dative after a vowel
    "si", "su",  # possessive after a vowel
    "ni", "nu", "yi", "yu",  # accusative after a vowel
    "i", "u", "a", "e",  # accusative / possessive / dative
)  # fmt: skip

# Words too common to rank on: Postgres ts_rank has no IDF, so "what are your hours?" would
# otherwise match every chunk containing "are" or "your". Skipped in queries only.
STOP_WORDS = frozenset(
    # English
    "a an and are as at be but by can do does for from have how i if in is it its me my no not of on or"
    " our so than that the their them then there these they this to us was we were what when where which"
    " who why will with you your much many any some about please"
    # Azerbaijani
    " və ilə bu o bir da də ki üçün nə necə niyə hansı mən sən siz biz onlar var yox mi mı mu mü"
    # Turkish
    " ve ile bu şu bir de da ki için ne nasıl neden hangi ben sen siz biz onlar var yok mi mı mu mü".split()
)


def words(text: str) -> list[str]:
    return _WORD_RE.findall(text.lower())


def fold(token: str) -> str:
    return token.translate(_FOLD)


def stem(folded: str) -> str:
    if len(folded) < _MIN_STEMMABLE or not folded.isascii() or not folded.isalpha():
        return folded
    for _ in range(_MAX_PASSES):
        stripped = _strip_one(folded)
        if stripped is None:
            break
        folded = stripped
    return folded


def _strip_one(word: str) -> str | None:
    for suffix in _SUFFIXES:
        if word.endswith(suffix):
            remaining = len(word) - len(suffix)
            if remaining >= (_MIN_STEM_SINGLE_LETTER_SUFFIX if len(suffix) == 1 else _MIN_STEM):
                return word[:remaining]
    return None


def expand(token: str) -> list[str]:
    """The token, then its folded form and stem when they differ."""
    folded = fold(token)
    out = [token]
    for term in (folded, stem(folded)):
        if term and term not in out:
            out.append(term)
    return out


def index_terms(text: str) -> str:
    """Space-separated terms to store for a piece of text (fed to to_tsvector('simple', ...))."""
    return " ".join(term for word in words(text) for term in expand(word))


def query_terms(query: str) -> list[str]:
    """Distinct search terms for a query, without stop words and one-letter words."""
    out: list[str] = []
    for word in words(query):
        if len(word) < 2 or word in STOP_WORDS:
            continue
        for term in expand(word):
            if term not in out:
                out.append(term)
    return out
