"""A page reads in one order, and nothing from outside becomes its markup."""

from app.modules.notifications.notification_renderers import NotificationPhoto
from app.modules.telegram.rich import Page, Row, code, kept_photos

PHOTO = NotificationPhoto(b"x", "image/jpeg", "x.jpg")


def _button(text: str, **more: str) -> dict[str, str]:
    return {"text": text, "callback_data": "token", **more}


class TestCode:
    def test_puts_everything_in_the_order_it_is_read(self) -> None:
        written = code(
            Page(
                "words",
                heading="Title",
                photos=[PHOTO],
                rows=[Row("Voron", "Free", button=_button("Voron"))],
                keyboard=[[_button("Pause")]],
                note="note",
            )
        )
        marks = ["<h3>", "<img", "words", "<table>", "<tg-button-row>", "<footer>"]
        places = [written.index(mark) for mark in marks]
        assert places == sorted(places)

    def test_several_photos_are_one_collage(self) -> None:
        assert "<tg-collage>" not in code(Page(photos=[PHOTO]))
        written = code(Page(photos=[PHOTO, "kept"]))
        assert written.count("<tg-collage>") == 1
        assert 'photo?id=p0"' in written and 'photo?id=p1"' in written

    def test_names_from_outside_cannot_write_markup(self) -> None:
        written = code(
            Page(
                heading="<i>",
                rows=[Row("<i>", "ok", "<i>"), Row("", "ok", button=_button("<i>"))],
                keyboard=[[_button("<i>")]],
                note="<i>",
            )
        )
        assert "<i>" not in written and written.count("&lt;i&gt;") == 6

    def test_keeps_the_lines_of_its_words(self) -> None:
        assert code(Page("a\nb\n\nc")) == "<p>a<br>b</p><p>c</p>"

    def test_a_button_has_a_colour_only_when_it_is_given_one(self) -> None:
        written = code(Page(keyboard=[[_button("a", style="primary"), _button("b")]]))
        assert written.count("style=") == 1


class TestKeptPhotos:
    def test_are_the_largest_of_each_in_order(self) -> None:
        def photo(name: str) -> dict[str, object]:
            sizes = [{"file_id": f"{name}-small"}, {"file_id": name}]
            return {"type": "photo", "photo": sizes}

        collage = {"type": "collage", "blocks": [photo("a"), photo("b")]}
        message = {"blocks": [{"type": "heading"}, collage, photo("c")]}
        assert kept_photos(message) == ("a", "b", "c")

    def test_a_message_without_any_has_none(self) -> None:
        assert kept_photos(None) == ()
        assert kept_photos({"blocks": [{"type": "photo", "photo": []}]}) == ()
