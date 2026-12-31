"""A search that only a past Revision answers names that Revision.

The model page keeps showing its recommended Revision, so a result that matched on an
older one looks wrong unless the result says which Revision holds the words.
"""

import pytest

from app.modules.search.revision_matches import past_revision_matches
from tests.factories import build_design_version


@pytest.fixture
def bracket(make_model):
    return make_model("Bracket", description="Wall mount")


@pytest.fixture
def ask(db_session, bracket):
    def _ask(query):
        return past_revision_matches(db_session, [bracket.id], query).get(bracket.id)

    return _ask


class TestPastRevisionMatches:
    @pytest.mark.parametrize("field", ["revision_label", "revision_notes", "filename"])
    def test_names_the_past_revision_that_holds_the_words(
        self, bracket, make_file, ask, field
    ):
        past = make_file(bracket, **{field: "Calibración lenta.gcode"})
        make_file(bracket, recommended=True)

        match = ask("calibracion")

        assert match is not None
        assert (match.file_id, match.number) == (past.id, 1)

    def test_links_to_the_revision(self, bracket, make_file, ask):
        past = make_file(bracket, revision_notes="calibration")
        make_file(bracket, recommended=True)

        assert ask("calibration").href == (
            f"/models/{bracket.id}?tab=revisions&revision={past.id}"
        )

    def test_prefers_the_newest_of_equal_matches(self, bracket, make_file, ask):
        make_file(bracket, revision_notes="calibration")
        newer = make_file(bracket, revision_notes="calibration")
        make_file(bracket, recommended=True)

        assert ask("calibration").file_id == newer.id

    def test_prefers_the_revision_holding_more_of_the_words(
        self, bracket, make_file, ask
    ):
        fuller = make_file(bracket, revision_notes="slow calibration")
        make_file(bracket, revision_notes="calibration")
        make_file(bracket, recommended=True)

        assert ask("slow calibration").file_id == fuller.id

    def test_is_silent_when_the_recommended_revision_matches(
        self, bracket, make_file, ask
    ):
        make_file(bracket, revision_notes="calibration")
        make_file(bracket, recommended=True, revision_notes="calibration")

        assert ask("calibration") is None

    def test_is_silent_when_the_latest_unrecommended_revision_matches(
        self, bracket, make_file, ask
    ):
        make_file(bracket)
        make_file(bracket, revision_notes="calibration")

        assert ask("calibration") is None

    @pytest.mark.parametrize("query", ["bracket", "wall"])
    def test_is_silent_when_the_model_itself_matches(
        self, bracket, make_file, ask, query
    ):
        make_file(bracket, revision_notes=query)
        make_file(bracket, recommended=True)

        assert ask(query) is None

    def test_ignores_a_revision_in_the_trash(self, bracket, make_file, ask):
        make_file(bracket, revision_notes="calibration", trashed=True)
        make_file(bracket, recommended=True)

        assert ask("calibration") is None

    def test_numbers_a_revision_within_its_design_version(
        self, bracket, make_file, db_session, ask
    ):
        make_file(bracket)
        make_file(bracket)
        other = build_design_version(db_session, bracket)
        make_file(bracket, design_version=other, revision_notes="calibration")

        assert ask("calibration").number == 1

    def test_finds_nothing_for_a_blank_search(self, bracket, make_file, ask):
        make_file(bracket, revision_notes="calibration")

        assert ask("   ") is None
