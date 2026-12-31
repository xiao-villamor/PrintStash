"""The path of a part says which library file it is, and nothing else may.

OrcaSlicer remembers one thing about a part that a plugin decides: where it was loaded
from. A wrong answer here files a G-code under somebody else's model.
"""

from __future__ import annotations

import os
from pathlib import Path

import pytest

HOME = "http://nas:3000"


@pytest.fixture
def module(orca):
    return orca.plugin.shelf


@pytest.fixture
def shelf(module, tmp_path):
    return module.Shelf(tmp_path / "library", HOME)


class TestFileId:
    @pytest.mark.parametrize("kind", ["model", "project"])
    def test_recognises_what_the_library_gave(self, module, shelf, kind):
        path = getattr(shelf, kind)(7, "bracket.stl")

        assert shelf.file_id(module.Part("bracket.stl", str(path))) == 7

    @pytest.mark.parametrize(
        "path",
        [
            pytest.param("", id="no-path"),
            pytest.param("/home/ana/bracket.stl", id="another-folder"),
            pytest.param("models/7/bracket.stl", id="relative"),
            pytest.param("{folder}/models/x/bracket.stl", id="not-a-number"),
            pytest.param("{folder}/models/7/old/bracket.stl", id="deeper"),
        ],
    )
    def test_does_not_guess(self, module, shelf, path):
        folder = shelf.model(1, "a.stl").parents[2]

        part = module.Part("bracket.stl", path.format(folder=folder))

        assert shelf.file_id(part) is None

    def test_ignores_the_files_of_another_server(self, module, shelf, tmp_path):
        other = module.Shelf(tmp_path / "library", "http://workshop:3000")

        part = module.Part("bracket.stl", str(other.model(7, "bracket.stl")))

        assert shelf.file_id(part) is None


class TestPlace:
    @pytest.mark.parametrize(
        ("name", "leaf"),
        [
            pytest.param("bracket.stl", "bracket.stl", id="plain"),
            pytest.param("../../evil.stl", "_.._evil.stl", id="climbs"),
            pytest.param(r"C:\parts\a:b.stl", "C__parts_a_b.stl", id="windows"),
            pytest.param("..", "model", id="only-dots"),
            pytest.param("", "model", id="empty"),
            pytest.param("x" * 300 + ".stl", "x" * 197 + ".stl", id="long"),
        ],
    )
    def test_keeps_a_file_in_its_own_folder(self, shelf, name, leaf):
        path = shelf.model(7, name)

        assert (path.parent.name, path.name) == ("7", leaf)


class TestSources:
    def test_lists_each_library_part_once(self, module, shelf):
        bracket = module.Part("bracket.stl", str(shelf.model(7, "bracket.stl")))
        stranger = module.Part("cube.stl", "/home/ana/cube.stl")

        sources = shelf.sources([bracket, stranger, bracket])

        assert sources == ({"name": "bracket.stl", "file_id": 7},)


class TestNames:
    @pytest.mark.parametrize(
        ("name", "path", "names"),
        [
            pytest.param("cube.stl", "/a/cube.stl", ("cube.stl",), id="same"),
            pytest.param("Lid", "/a/box.3mf", ("box.3mf", "Lid"), id="renamed"),
            pytest.param("Lid", r"C:\a\box.3mf", ("box.3mf", "Lid"), id="windows"),
            pytest.param("Cube", "", ("Cube",), id="made-in-orca"),
        ],
    )
    def test_gives_the_file_before_the_part(self, module, name, path, names):
        assert module.Part(name, path).names == names


class TestTidy:
    @pytest.mark.parametrize(("days", "kept"), [(29, True), (31, False)])
    def test_forgets_what_was_not_placed_for_a_month(self, shelf, days, kept):
        file = shelf.model(7, "bracket.stl")
        file.parent.mkdir(parents=True)
        file.write_text("solid")
        os.utime(file.parent, (0, 0))

        shelf.tidy(now=days * 86400)

        assert file.exists() is kept

    def test_starts_without_a_folder(self, module):
        module.Shelf(Path("/nowhere/at/all"), HOME).tidy()
