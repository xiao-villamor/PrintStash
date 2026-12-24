"""What a Model made from a marketplace print profile is called.

A print profile is titled after its settings ("0.2mm layer, 3 walls"), which says nothing
about the object once the file is in a library. The publication's title has to lead, and
the profile adds only what tells one download from another. A file that is not a print
profile keeps the name its author gave it.
"""

from __future__ import annotations

from typing import Any

from tests.factories.content import ascii_stl, zip_bytes
from tests.integration.api.v1.inbox.conftest import Library

LAYERS = "0.2mm layer, 3 walls, 15% infill"
FAST = ascii_stl(triangles=1)
FINE = ascii_stl(triangles=2)
STAND = ascii_stl(triangles=3)


def _import(
    library: Library,
    files: dict[str, bytes],
    profiles: dict[str, dict[str, Any]],
    **payload: Any,
) -> dict[str, str]:
    """The name each captured file's Model got."""
    item = library.capture(
        files,
        schema_version=3,
        profiles={
            file: {"id": file, "origin": "provider", **facts}
            for file, facts in profiles.items()
        },
        **payload,
    )
    return {
        row["original_filename"]: library.client.get(
            f"/api/v1/models/{row['model_id']}", headers=library.headers
        ).json()["name"]
        for row in item["results"]
    }


class TestOneProfile:
    def test_takes_the_publication_title(self, library: Library) -> None:
        names = _import(library, {"a.stl": FAST}, {"a.stl": {"name": LAYERS}})

        assert names == {"a.stl": "Hinged Box"}

    def test_takes_the_title_the_reviewer_typed(self, library: Library) -> None:
        item_id = library.start(
            ["a.stl"],
            schema_version=3,
            profiles={"a.stl": {"id": "a.stl", "name": LAYERS, "origin": "provider"}},
        )["id"]
        library.upload(item_id, {"a.stl": FAST})
        edited = library.client.patch(
            f"/api/v1/inbox/{item_id}",
            headers=library.headers,
            json={"title": "Toolbox"},
        )
        assert edited.status_code == 200, edited.text

        model_id = library.accept(item_id)["results"][0]["model_id"]

        saved = library.client.get(
            f"/api/v1/models/{model_id}", headers=library.headers
        ).json()
        assert saved["name"] == "Toolbox"

    def test_a_later_profile_of_the_page_says_which_it_is(
        self, library: Library
    ) -> None:
        _import(library, {"a.stl": FAST}, {"a.stl": {"name": LAYERS}})

        names = _import(
            library,
            {"b.stl": FINE},
            {"b.stl": {"name": "Fine"}},
            request_key="second",
            import_again=True,
        )

        assert names == {"b.stl": "Hinged Box - Fine"}

    def test_importing_it_again_keeps_its_name(self, library: Library) -> None:
        _import(library, {"a.stl": FAST}, {"a.stl": {"name": LAYERS}})

        names = _import(
            library,
            {"a.stl": FAST},
            {"a.stl": {"name": LAYERS}},
            request_key="second",
            import_again=True,
        )

        assert names == {"a.stl": "Hinged Box"}


class TestSeveralProfiles:
    def test_each_adds_its_own_name_to_the_title(self, library: Library) -> None:
        names = _import(
            library,
            {"a.stl": FAST, "b.stl": FINE},
            {"a.stl": {"name": LAYERS}, "b.stl": {"name": "Fine"}},
        )

        assert names == {
            "a.stl": f"Hinged Box - {LAYERS}",
            "b.stl": "Hinged Box - Fine",
        }

    def test_does_not_repeat_a_title_the_profile_already_says(
        self, library: Library
    ) -> None:
        names = _import(
            library,
            {"a.stl": FAST, "b.stl": FINE},
            {"a.stl": {"name": "hinged box"}, "b.stl": {"name": "Hinged Box, fine"}},
        )

        assert names == {"a.stl": "Hinged Box", "b.stl": "Hinged Box, fine"}

    def test_same_named_profiles_say_who_made_them_and_for_what(
        self, library: Library
    ) -> None:
        names = _import(
            library,
            {"a.stl": FAST, "b.stl": FINE},
            {
                "a.stl": {"name": LAYERS, "author": "Ana", "printer": "A1"},
                "b.stl": {"name": LAYERS, "author": "Ana", "printer": "P1S"},
            },
        )

        assert names == {
            "a.stl": f"Hinged Box - {LAYERS} (Ana, A1)",
            "b.stl": f"Hinged Box - {LAYERS} (Ana, P1S)",
        }


class TestOtherFiles:
    def test_a_plain_file_beside_a_profile_keeps_its_own_name(
        self, library: Library
    ) -> None:
        names = _import(
            library,
            {"a.stl": FAST, "stand.stl": STAND},
            {"a.stl": {"name": LAYERS}},
        )

        assert names == {"a.stl": "Hinged Box", "stand.stl": "stand"}

    def test_the_contents_of_a_profile_archive_keep_their_names(
        self, library: Library
    ) -> None:
        names = _import(
            library,
            {"all.zip": zip_bytes({"base.stl": FAST, "lid.stl": FINE})},
            {"all.zip": {"name": LAYERS}},
        )

        assert names == {"base.stl": "base", "lid.stl": "lid"}

    def test_a_name_too_long_to_store_falls_back_to_the_file(
        self, library: Library
    ) -> None:
        names = _import(
            library,
            {"a.stl": FAST, "b.stl": FINE},
            {"a.stl": {"name": "x" * 255}, "b.stl": {"name": "Fine"}},
        )

        assert names == {"a.stl": "a", "b.stl": "Hinged Box - Fine"}
