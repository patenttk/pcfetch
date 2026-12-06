import json

from pcfetch import manifest
from pcfetch.manifest import Entry, Manifest


def entry(**overrides):
    values = {
        "kind": "correspondence",
        "file": "outgoingCorrespondence-2026-12-05_061502.xml",
        "downloaded_at": "2026-12-05T06:15:02-05:00",
        "window_start": "2026-12-03",
        "window_end": "2026-12-05",
        "purpose": "daily",
        "rows": 12,
        "customer_numbers": ["47973"],
        "sha256": "ab" * 32,
        "size": 4096,
    }
    values.update(overrides)
    return Entry(**values)


class TestLoad:
    def test_no_file_is_an_empty_manifest(self, tmp_path):
        loaded = manifest.load(tmp_path / "manifest.json")
        assert loaded.entries == []

    def test_round_trips(self, tmp_path):
        path = tmp_path / "manifest.json"
        manifest.save(path, Manifest(folder="/srv/pc", entries=[entry()]))

        loaded = manifest.load(path)

        assert loaded.folder == "/srv/pc"
        assert loaded.entries == [entry()]

    def test_a_corrupt_file_is_set_aside_and_fetching_carries_on(self, tmp_path):
        """Losing the window history costs one wider fetch; refusing to run
        costs the firm its correspondence until somebody notices.
        """
        path = tmp_path / "manifest.json"
        path.write_text("{not json", encoding="utf-8")

        loaded = manifest.load(path)

        assert loaded.entries == []
        assert not path.exists()
        assert list(tmp_path.glob("manifest.json.corrupt-*"))

    def test_an_unknown_field_from_a_newer_version_is_kept_out_of_the_way(self, tmp_path):
        path = tmp_path / "manifest.json"
        raw = {"version": 1, "folder": "/srv/pc", "entries": [{**entry().__dict__, "future": 1}]}
        path.write_text(json.dumps(raw), encoding="utf-8")
        assert manifest.load(path).entries == [entry()]


class TestSave:
    def test_leaves_no_temporary_file(self, tmp_path):
        path = tmp_path / "manifest.json"
        manifest.save(path, Manifest(folder="/srv/pc", entries=[entry()]))
        assert sorted(p.name for p in tmp_path.iterdir()) == ["manifest.json"]


class TestQueries:
    def test_correspondence_windows_include_fetches_that_published_nothing(self):
        m = Manifest(
            folder="/srv/pc",
            entries=[
                entry(),
                entry(file=None, window_start="2026-12-05", window_end="2026-12-06"),
                entry(kind="applications", window_start=None, window_end=None),
            ],
        )
        assert [str(end) for _, end in m.correspondence_windows()] == ["2026-12-05", "2026-12-06"]
