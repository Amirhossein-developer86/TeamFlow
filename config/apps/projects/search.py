"""
PostgreSQL full-text search (section 8): the building blocks shared by the
projects, tasks and comments searches.

How it works
------------
* Every searchable model has a *functional GIN index* on a weighted
  `tsvector` expression (see `project_vector`, `task_vector`, `comment_vector`
  and the `Meta.indexes` of the models). There is no extra column to keep in
  sync: PostgreSQL maintains the index itself, so a row is searchable as soon
  as it is saved (no signal, no Celery task, no reindex command).
* The query side uses the *same* expression, so the planner can use the index:
  `WHERE <vector> @@ <tsquery>`.
* The text search configuration is `simple`: it lower-cases the words but does
  no stemming and drops no stop words. PostgreSQL ships no Persian dictionary,
  and `simple` is the one configuration that behaves the same for Persian,
  English or mixed text. Prefix matching (`:*`) makes up for the missing stemmer
  (`login` finds "logins" and "login-page").
* The text typed by the user is NEVER given to `to_tsquery` as it is (its
  syntax has operators and can raise errors). It is cut into words made only of
  letters and digits, and the tsquery is built from those words, so no input can
  change the structure of the query.

The index expression is repeated, on purpose, inside the migrations (a
migration must not change when this module changes). If you change a vector or
the configuration here, write a new migration that drops and recreates the index.
"""

import re

from django.contrib.postgres.search import SearchHeadline, SearchQuery, SearchRank, SearchVector

# Used by the indexes (migrations) and by every query: they must be identical,
# otherwise PostgreSQL cannot use the index.
SEARCH_CONFIG = "simple"

MAX_QUERY_LENGTH = 200  # characters of `?q=`
MAX_TERMS = 8  # words of the query that are used (the rest is ignored)
MAX_TERM_LENGTH = 50  # characters of one word that are used

# Highlight markers of the headlines. They are NOT HTML: the text around them is
# the user's text and is not escaped, so the frontend must escape the whole string
# first and only then turn the markers into <mark> ... </mark>.
MARK_START = "\u27e6"
MARK_STOP = "\u27e7"

# A word = a run of letters / digits of any alphabet (Persian included). `_` is
# a separator, so a word can never contain a quote, a colon or any tsquery operator.
_WORD_RE = re.compile(r"[^\W_]+")


def search_terms(text):
    """The distinct words of `text`, lower-cased, in order (at most `MAX_TERMS`)."""
    terms = []
    for word in _WORD_RE.findall(text.lower()):
        word = word[:MAX_TERM_LENGTH]
        if word not in terms:
            terms.append(word)
        if len(terms) == MAX_TERMS:
            break
    return terms


def build_tsquery(text):
    """
    The `to_tsquery` text for what the user typed: every word is a prefix and
    all of them must match, `"log bu"` -> `'log':* & 'bu':*`. None when the text
    has no word at all (for example `"!!"`).
    """
    terms = search_terms(text)
    if not terms:
        return None
    return " & ".join(f"'{term}':*" for term in terms)


def search_query(text):
    """The `SearchQuery` for the text, or None when there is nothing to search for."""
    raw = build_tsquery(text)
    if raw is None:
        return None
    return SearchQuery(raw, config=SEARCH_CONFIG, search_type="raw")


# ---------------------------------------------------------------------------
# The vectors. Weights: A (title, name) counts more than B (description).
# A function, not a constant: every use gets its own expression object.
# ---------------------------------------------------------------------------


def project_vector():
    return SearchVector("name", weight="A", config=SEARCH_CONFIG) + SearchVector(
        "description", weight="B", config=SEARCH_CONFIG
    )


def task_vector():
    return SearchVector("title", weight="A", config=SEARCH_CONFIG) + SearchVector(
        "description", weight="B", config=SEARCH_CONFIG
    )


def comment_vector():
    return SearchVector("body", weight="A", config=SEARCH_CONFIG)


# ---------------------------------------------------------------------------
# Rank and headlines (annotations of the queries)
# ---------------------------------------------------------------------------


def rank(vector, query):
    """How well the row matches (bigger = better); weights A..D count 1.0 .. 0.1."""
    return SearchRank(vector, query)


def headline(field, query, whole=False):
    """
    The text of `field` with the matched words between `MARK_START` and
    `MARK_STOP`. `whole=True` returns all of the text (titles); otherwise only a
    short fragment around the first matches (descriptions, comments).
    """
    options = {"config": SEARCH_CONFIG, "start_sel": MARK_START, "stop_sel": MARK_STOP}
    if whole:
        return SearchHeadline(field, query, highlight_all=True, **options)
    return SearchHeadline(field, query, max_words=30, min_words=12, **options)


def marked(text):
    """The headline only when it really contains a match (PostgreSQL otherwise returns the start of the text)."""
    return text if text and MARK_START in text else None
