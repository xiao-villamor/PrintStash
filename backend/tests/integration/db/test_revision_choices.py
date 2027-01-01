"""Automatic Revision choice never endorses an experimental slice."""

from app.db import revision_choices


class TestRevisionChoices:
    def test_repair_leaves_only_experimental_choices_unselected(
        self, db_session, make_model, make_file
    ):
        model = make_model()
        experiment = make_file(model, manual_promotion_only=True)

        revision_choices.repair_recommendation(db_session, model.id)

        assert not experiment.is_recommended

    def test_repair_uses_newest_eligible_revision(
        self, db_session, make_model, make_file
    ):
        model = make_model()
        older = make_file(model)
        newest = make_file(model)
        experiment = make_file(model, manual_promotion_only=True)

        revision_choices.repair_recommendation(db_session, model.id)

        assert newest.is_recommended
        assert not older.is_recommended
        assert not experiment.is_recommended

    def test_repair_respects_an_explicit_operator_choice(
        self, db_session, make_model, make_file
    ):
        model = make_model()
        choice = make_file(model, manual_promotion_only=True, recommended=True)
        newer = make_file(model)

        revision_choices.repair_recommendation(db_session, model.id)

        assert choice.is_recommended
        assert not newer.is_recommended

    def test_purge_skips_experimental_replacement(
        self, db_session, make_model, make_file
    ):
        model = make_model()
        removed = make_file(model, recommended=True)
        experiment = make_file(model, manual_promotion_only=True)

        revision_choices.promote_after_purge(db_session, removed)

        assert not experiment.is_recommended
