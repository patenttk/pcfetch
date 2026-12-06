import re
from datetime import datetime

from pcfetch import naming

AT = datetime(2026, 12, 5, 6, 15, 2)


class TestApplicationsName:
    def test_patent_centers_own_name_is_kept(self):
        """The app reads the export's vintage from exactly this name."""
        name = "ApplicationsByCustomer-12-05-2026_06_14_58.xml"
        assert naming.applications_name(name, AT) == name

    def test_a_changed_name_is_replaced_by_one_in_the_old_pattern(self):
        name = naming.applications_name("applications.xml", AT)

        assert name == "ApplicationsByCustomer-12-05-2026_06_15_02.xml"
        assert naming.APPLICATIONS_NAME.match(name)

    def test_a_path_in_the_suggested_name_is_not_followed(self):
        name = naming.applications_name("../../ApplicationsByCustomer-12-05-2026_06_14_58.xml", AT)
        assert "/" not in name and "\\" not in name


class TestCorrespondenceName:
    def test_carries_the_download_time(self):
        """Patent Center names every one `outgoingCorrespondence.xml`."""
        assert naming.correspondence_name(AT) == "outgoingCorrespondence-2026-12-05_061502.xml"

    def test_is_visible_to_the_scan(self):
        name = naming.correspondence_name(AT)
        assert name.lower().endswith(".xml")
        assert not name.startswith((".", "~$"))


class TestUniqueName:
    def test_a_free_name_is_unchanged(self, tmp_path):
        assert naming.unique_name(tmp_path, "a.xml") == "a.xml"

    def test_a_taken_name_gets_a_counter_before_the_suffix(self, tmp_path):
        (tmp_path / "a.xml").write_text("x")
        (tmp_path / "a-2.xml").write_text("x")
        assert naming.unique_name(tmp_path, "a.xml") == "a-3.xml"

    def test_a_countered_applications_name_still_carries_its_vintage(self, tmp_path):
        name = "ApplicationsByCustomer-12-05-2026_06_14_58.xml"
        (tmp_path / name).write_text("x")
        vintage = r"ApplicationsByCustomer-12-05-2026_06_14_58"  # pragma: allowlist secret
        assert re.search(vintage, naming.unique_name(tmp_path, name))


class TestPartialName:
    def test_is_invisible_to_the_scan(self):
        """The scan skips dot-prefixed names and anything not ending .xml."""
        partial = naming.partial_name("outgoingCorrespondence-2026-12-05_061502.xml")
        assert partial.startswith(".")
        assert not partial.lower().endswith(".xml")
