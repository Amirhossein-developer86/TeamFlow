from django.test import SimpleTestCase

from apps.projects.search import (
    MARK_START,
    MARK_STOP,
    MAX_TERM_LENGTH,
    MAX_TERMS,
    build_tsquery,
    marked,
    search_terms,
)


class SearchQueryBuilderTests(SimpleTestCase):
    """The text of `?q=` becomes a tsquery that the user cannot shape (no database needed)."""

    def test_every_word_is_a_prefix_and_all_of_them_must_match(self):
        self.assertEqual(build_tsquery("log bu"), "'log':* & 'bu':*")

    def test_case_spaces_and_duplicates_do_not_matter(self):
        self.assertEqual(build_tsquery("  Login   LOGIN login "), "'login':*")

    def test_text_without_a_word_is_nothing_to_search_for(self):
        for text in ("", "   ", "!!", "&|!:*", "'", "___"):
            self.assertIsNone(build_tsquery(text), repr(text))

    def test_tsquery_operators_and_quotes_cannot_get_into_the_query(self):
        self.assertEqual(
            build_tsquery("a'b:c & d|e!f <-> g"),
            "'a':* & 'b':* & 'c':* & 'd':* & 'e':* & 'f':* & 'g':*",
        )
        injected = build_tsquery("x'); DROP TABLE tasks_task; --")
        self.assertEqual(injected.count("'"), 2 * len(search_terms("x'); DROP TABLE tasks_task; --")))

    def test_the_underscore_separates_words(self):
        self.assertEqual(build_tsquery("foo_bar"), "'foo':* & 'bar':*")

    def test_persian_and_digits(self):
        self.assertEqual(build_tsquery("خطای ورود ۱۲۳"), "'خطای':* & 'ورود':* & '۱۲۳':*")

    def test_a_zero_width_non_joiner_separates_words(self):
        self.assertEqual(build_tsquery("می\u200cخواهم"), "'می':* & 'خواهم':*")

    def test_only_the_first_words_are_used(self):
        terms = search_terms(" ".join(f"w{i}" for i in range(MAX_TERMS + 5)))
        self.assertEqual(len(terms), MAX_TERMS)
        self.assertEqual(terms[0], "w0")

    def test_a_very_long_word_is_cut(self):
        self.assertEqual(search_terms("x" * 500), ["x" * MAX_TERM_LENGTH])


class HeadlineHelperTests(SimpleTestCase):
    def test_marked_keeps_only_a_headline_with_a_match(self):
        self.assertEqual(marked(f"Fix {MARK_START}login{MARK_STOP}"), f"Fix {MARK_START}login{MARK_STOP}")
        self.assertIsNone(marked("Users cannot reset"))  # PostgreSQL returns the start of the text
        self.assertIsNone(marked(""))
        self.assertIsNone(marked(None))
