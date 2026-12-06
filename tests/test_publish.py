from datetime import UTC, datetime

import pytest

from pcfetch import publish

AT = datetime(2026, 12, 5, 11, 15, 2, tzinfo=UTC)


@pytest.fixture
def staged(tmp_path):
    path = tmp_path / "staging" / "download.xml"
    path.parent.mkdir()
    path.write_bytes(b"<PairCustomerList/>")
    return path


@pytest.fixture
def folder(tmp_path):
    path = tmp_path / "shared"
    path.mkdir()
    return path


class TestPublish:
    def test_the_file_lands_under_its_name_with_its_bytes(self, staged, folder):
        final = publish.publish(staged, folder, "a.xml", AT)
        assert final == folder / "a.xml"
        assert final.read_bytes() == b"<PairCustomerList/>"

    def test_its_mtime_is_the_download_time(self, staged, folder):
        """The app dates a correspondence file's coverage by its mtime."""
        final = publish.publish(staged, folder, "a.xml", AT)
        assert abs(final.stat().st_mtime - AT.timestamp()) < 2

    def test_nothing_partial_is_left_behind(self, staged, folder):
        publish.publish(staged, folder, "a.xml", AT)
        assert sorted(p.name for p in folder.iterdir()) == ["a.xml"]

    def test_a_taken_name_is_never_overwritten(self, staged, folder):
        (folder / "a.xml").write_bytes(b"theirs")

        final = publish.publish(staged, folder, "a.xml", AT)

        assert final.name == "a-2.xml"
        assert (folder / "a.xml").read_bytes() == b"theirs"

    def test_a_missing_folder_is_an_error_and_is_not_created(self, staged, tmp_path):
        """A missing share is an unmounted share; creating it writes to the local disk."""
        target = tmp_path / "unmounted"
        with pytest.raises(publish.PublishError, match="not reachable"):
            publish.publish(staged, target, "a.xml", AT)
        assert not target.exists()

    def test_a_failed_copy_leaves_no_partial(self, staged, folder, monkeypatch):
        def broken(src, dst):
            with open(dst, "wb") as handle:
                handle.write(b"half")
            raise OSError("disk full")

        monkeypatch.setattr(publish.shutil, "copyfile", broken)
        with pytest.raises(publish.PublishError):
            publish.publish(staged, folder, "a.xml", AT)
        assert list(folder.iterdir()) == []


def test_sha256_of_a_file(tmp_path):
    path = tmp_path / "x"
    path.write_bytes(b"abc")
    assert (
        publish.sha256(path)
        == "ba7816bf8f01cfea414140de5dae2223b00361a396177a9cb410ff61f20015ad"  # pragma: allowlist secret
    )
