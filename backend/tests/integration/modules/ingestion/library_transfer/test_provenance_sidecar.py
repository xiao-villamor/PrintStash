"""Source images are accepted only when their bytes match what the sidecar declares.

The sidecar and the image members are separate parts of an untrusted archive. A member
that is missing, duplicated, oversized or altered must be refused before the first
write, so a tampered archive cannot swap one image for another.
"""

from __future__ import annotations

import zipfile
from pathlib import Path

import pytest

from app.modules.ingestion.library_transfer import (
    archive_rules,
    provenance_sidecar,
)


class TestSourceImages:
    def test_refuses_duplicate_portable_gallery_positions(
        self,
    ):
        import pytest

        with pytest.raises(ValueError, match="portable_provenance_invalid"):
            provenance_sidecar.source_images(
                {"images": [{"position": 1}, {"position": 1}]}
            )


class TestAppendedImages:
    @pytest.mark.parametrize(
        ("kept", "extra", "expected"),
        [
            pytest.param(
                [(0, "a")], [(0, "b"), (1, "c")], ["a", "b", "c"], id="behind"
            ),
            pytest.param([], [(0, "b"), (1, "c")], ["b", "c"], id="cover-is-free"),
        ],
    )
    def test_keeps_every_image(
        self,
        kept: list[tuple[int, str]],
        extra: list[tuple[int, str]],
        expected: list[str],
    ) -> None:
        assert provenance_sidecar.appended_images(kept, extra) == list(
            enumerate(expected)
        )

    def test_never_promotes_a_gallery_image_to_cover(self) -> None:
        assert provenance_sidecar.appended_images([], [(1, "c")]) == [(1, "c")]


class TestValidateCoverMembers:
    """Preflighting the cover images in a portable archive before any writes.

    A portable archive is a zip from a stranger's machine, and its provenance sidecar
    *names* members of that zip. Every one of those names is untrusted: it can point
    outside the archive, at a directory, at a member that does not exist, at one that
    exists twice, or at bytes that do not match the hash the sidecar claims. The whole
    check runs **before** a single row or file is written, because a partially imported
    library with half its covers wrong is worse than a refused import.
    """

    @staticmethod
    def _archive(tmp_path: Path, members: dict[str, bytes]) -> zipfile.ZipFile:
        path = tmp_path / "portable.zip"
        with zipfile.ZipFile(path, "w") as bundle:
            for name, data in members.items():
                bundle.writestr(name, data)
        return zipfile.ZipFile(path)

    @staticmethod
    def _sidecar(cover: object) -> dict:
        return {"models": [{"sources": [{"cover": cover}]}]}

    @staticmethod
    def _cover(data: bytes, entry: str = "covers/1.webp") -> dict:
        import hashlib as _hashlib

        return {
            "entry": entry,
            "content_type": "image/webp",
            "size_bytes": len(data),
            "sha256": _hashlib.sha256(data).hexdigest(),
        }

    def test_accepts_a_cover_whose_bytes_match_its_hash(self, tmp_path: Path) -> None:
        data = b"webp-bytes"
        archive = self._archive(tmp_path, {"covers/1.webp": data})

        provenance_sidecar.validate_cover_members(
            archive, self._sidecar(self._cover(data))
        )

    def test_accepts_an_archive_with_no_sidecar(self, tmp_path: Path) -> None:
        archive = self._archive(tmp_path, {"manifest.json": b"{}"})

        provenance_sidecar.validate_cover_members(archive, None)

    def test_accepts_a_source_that_declares_no_cover(self, tmp_path: Path) -> None:
        archive = self._archive(tmp_path, {"manifest.json": b"{}"})

        provenance_sidecar.validate_cover_members(
            archive, {"models": [{"sources": [{}]}]}
        )

    @pytest.mark.parametrize(
        "sidecar",
        [
            pytest.param({"models": ["not-a-dict"]}, id="model-not-a-dict"),
            pytest.param(
                {"models": [{"sources": "not-a-list"}]}, id="sources-not-a-list"
            ),
        ],
    )
    def test_refuses_a_sidecar_that_is_not_the_right_shape(
        self, tmp_path: Path, sidecar: dict
    ) -> None:
        archive = self._archive(tmp_path, {"manifest.json": b"{}"})

        with pytest.raises(ValueError, match="portable_provenance_invalid"):
            provenance_sidecar.validate_cover_members(archive, sidecar)

    @pytest.mark.parametrize(
        ("mutation", "identifier"),
        [
            pytest.param({"entry": "../escape.webp"}, "path-traversal", id="traversal"),
            pytest.param({"entry": "/absolute.webp"}, "absolute", id="absolute-path"),
            pytest.param({"entry": "elsewhere/1.webp"}, "outside", id="outside-covers"),
            pytest.param(
                {"content_type": "image/png"}, "type", id="wrong-content-type"
            ),
            pytest.param({"size_bytes": -1}, "negative", id="negative-size"),
            pytest.param({"size_bytes": True}, "bool", id="bool-size"),
            pytest.param({"size_bytes": "10"}, "string", id="string-size"),
            pytest.param({"sha256": "not-a-hash"}, "hash", id="malformed-hash"),
        ],
    )
    def test_refuses_a_cover_field_it_does_not_trust(
        self, tmp_path: Path, mutation: dict, identifier: str
    ) -> None:
        data = b"webp-bytes"
        archive = self._archive(tmp_path, {"covers/1.webp": data})
        cover = {**self._cover(data), **mutation}

        with pytest.raises(ValueError, match="portable_provenance_invalid"):
            provenance_sidecar.validate_cover_members(archive, self._sidecar(cover))

    def test_refuses_a_cover_that_is_not_an_object(self, tmp_path: Path) -> None:
        archive = self._archive(tmp_path, {"covers/1.webp": b"webp-bytes"})

        with pytest.raises(ValueError, match="portable_provenance_invalid"):
            provenance_sidecar.validate_cover_members(
                archive, self._sidecar("not-a-dict")
            )

    def test_refuses_a_cover_carrying_a_field_it_does_not_know(
        self, tmp_path: Path
    ) -> None:
        """An exact key set, not a superset: an unknown field is a manifest from a newer
        or forged writer and is not safe to guess at.
        """
        data = b"webp-bytes"
        archive = self._archive(tmp_path, {"covers/1.webp": data})
        cover = {**self._cover(data), "surprise": 1}

        with pytest.raises(ValueError, match="portable_provenance_invalid"):
            provenance_sidecar.validate_cover_members(archive, self._sidecar(cover))

    def test_refuses_a_cover_larger_than_the_cap(self, tmp_path: Path) -> None:
        data = b"webp-bytes"
        archive = self._archive(tmp_path, {"covers/1.webp": data})
        cover = {
            **self._cover(data),
            "size_bytes": archive_rules.MAX_COVER_BYTES + 1,
        }

        with pytest.raises(ValueError, match="portable_provenance_invalid"):
            provenance_sidecar.validate_cover_members(archive, self._sidecar(cover))

    def test_refuses_a_member_the_archive_does_not_contain(
        self, tmp_path: Path
    ) -> None:
        data = b"webp-bytes"
        archive = self._archive(tmp_path, {"manifest.json": b"{}"})

        with pytest.raises(ValueError, match="portable_provenance_invalid"):
            provenance_sidecar.validate_cover_members(
                archive, self._sidecar(self._cover(data))
            )

    def test_refuses_the_same_member_claimed_twice(self, tmp_path: Path) -> None:
        data = b"webp-bytes"
        archive = self._archive(tmp_path, {"covers/1.webp": data})
        cover = self._cover(data)

        with pytest.raises(ValueError, match="portable_provenance_invalid"):
            provenance_sidecar.validate_cover_members(
                archive,
                {"models": [{"sources": [{"cover": cover}, {"cover": dict(cover)}]}]},
            )

    def test_refuses_a_member_that_appears_twice_in_the_archive(
        self, tmp_path: Path
    ) -> None:
        """A zip may hold two members with one name; a reader picking either is a place
        to smuggle different bytes past the hash check.
        """
        data = b"webp-bytes"
        path = tmp_path / "duplicated.zip"
        with zipfile.ZipFile(path, "w") as bundle:
            bundle.writestr("covers/1.webp", data)
            bundle.writestr("covers/1.webp", data)

        with pytest.raises(ValueError, match="portable_provenance_invalid"):
            provenance_sidecar.validate_cover_members(
                zipfile.ZipFile(path), self._sidecar(self._cover(data))
            )

    def test_refuses_a_member_whose_declared_size_is_wrong(
        self, tmp_path: Path
    ) -> None:
        data = b"webp-bytes"
        archive = self._archive(tmp_path, {"covers/1.webp": data})
        cover = {**self._cover(data), "size_bytes": len(data) + 5}

        with pytest.raises(ValueError, match="portable_provenance_invalid"):
            provenance_sidecar.validate_cover_members(archive, self._sidecar(cover))

    def test_refuses_a_member_whose_bytes_do_not_match_the_hash(
        self, tmp_path: Path
    ) -> None:
        archive = self._archive(tmp_path, {"covers/1.webp": b"different"})
        cover = self._cover(b"webp-bytes")
        cover["size_bytes"] = len(b"different")

        with pytest.raises(ValueError, match="portable_provenance_invalid"):
            provenance_sidecar.validate_cover_members(archive, self._sidecar(cover))

    def test_refuses_a_directory_entry(self, tmp_path: Path) -> None:
        path = tmp_path / "dir.zip"
        with zipfile.ZipFile(path, "w") as bundle:
            bundle.writestr("covers/1.webp/", b"")

        with pytest.raises(ValueError, match="portable_provenance_invalid"):
            provenance_sidecar.validate_cover_members(
                zipfile.ZipFile(path),
                self._sidecar(
                    {
                        "entry": "covers/1.webp/",
                        "content_type": "image/webp",
                        "size_bytes": 0,
                        "sha256": "0" * 64,
                    }
                ),
            )
