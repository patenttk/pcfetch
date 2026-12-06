import pytest
from conftest import applications_xml, correspondence_xml, d

from pcfetch import exports
from pcfetch.windows import Window


class TestApplications:
    def test_reads_rows_and_customer_numbers(self, write):
        path = write("a.xml", applications_xml([("18000003", "47973"), ("63000001", "182094")]))

        info = exports.inspect_export(path, exports.APPLICATIONS)

        assert info.kind == exports.APPLICATIONS
        assert info.rows == 2
        assert info.customer_numbers == frozenset({"47973", "182094"})
        assert info.document_ids == frozenset()

    def test_an_export_listing_nothing_is_refused(self, write):
        """The bot account's view is filtered, or its customer numbers are unlinked."""
        path = write("a.xml", applications_xml([]))
        with pytest.raises(exports.ExportRejected, match="no applications"):
            exports.inspect_export(path, exports.APPLICATIONS)

    def test_a_correspondence_file_is_not_an_applications_export(self, write):
        path = write("c.xml", correspondence_xml([("DOC1", "47973", "2026-12-01")]))
        with pytest.raises(exports.ExportRejected, match="Outgoing_Correspondence_List"):
            exports.inspect_export(path, exports.APPLICATIONS)


class TestCorrespondence:
    def test_reads_documents_customers_and_image_dates(self, write):
        path = write(
            "c.xml",
            correspondence_xml([("DOC1", "47973", "2026-11-28"), ("DOC2", "182094", "2026-12-03")]),
        )

        info = exports.inspect_export(path, exports.CORRESPONDENCE)

        assert info.rows == 2
        assert info.document_ids == frozenset({"DOC1", "DOC2"})
        assert info.customer_numbers == frozenset({"47973", "182094"})
        assert (info.earliest_image, info.latest_image) == (d("2026-11-28"), d("2026-12-03"))

    def test_an_empty_log_is_accepted_and_says_so(self, write):
        """A quiet window is real. Whether to publish it is the runner's call."""
        info = exports.inspect_export(
            write("c.xml", correspondence_xml([])), exports.CORRESPONDENCE
        )
        assert info.rows == 0
        assert info.earliest_image is None


class TestNotAnExport:
    def test_a_sign_in_page_saved_as_xml_is_named_as_one(self, write):
        path = write("a.xml", "<!DOCTYPE html><html><body>Sign in</body></html>")
        with pytest.raises(exports.ExportRejected, match="web page"):
            exports.inspect_export(path, exports.APPLICATIONS)

    def test_an_empty_file_is_refused(self, write):
        with pytest.raises(exports.ExportRejected, match="empty"):
            exports.inspect_export(write("a.xml", ""), exports.APPLICATIONS)

    def test_truncated_xml_is_refused(self, write):
        text = applications_xml([("18000003", "47973")])[:-20]
        with pytest.raises(exports.ExportRejected, match="not well-formed"):
            exports.inspect_export(write("a.xml", text), exports.APPLICATIONS)

    def test_entity_expansion_is_refused(self, write):
        bomb = (
            '<?xml version="1.0"?><!DOCTYPE l [<!ENTITY a "aaaaaaaa">'
            '<!ENTITY b "&a;&a;&a;&a;">]><PairCustomerList>&b;</PairCustomerList>'
        )
        with pytest.raises(exports.ExportRejected):
            exports.inspect_export(write("a.xml", bomb), exports.APPLICATIONS)


class TestWindowCheck:
    WINDOW = Window(start=d("2026-11-20"), end=d("2026-12-05"), purpose="daily")

    def test_rows_inside_the_window_pass(self, write):
        info = exports.inspect_export(
            write(
                "c.xml",
                correspondence_xml([("DOC1", "1", "2026-11-20"), ("DOC2", "1", "2026-12-05")]),
            ),
            exports.CORRESPONDENCE,
        )
        exports.check_window(info, self.WINDOW)

    def test_a_day_either_side_is_tolerated(self, write):
        """The page and the export may not agree on the time zone of a date."""
        info = exports.inspect_export(
            write("c.xml", correspondence_xml([("DOC1", "1", "2026-11-19")])),
            exports.CORRESPONDENCE,
        )
        exports.check_window(info, self.WINDOW)

    def test_rows_well_outside_mean_the_filter_did_not_apply(self, write):
        info = exports.inspect_export(
            write("c.xml", correspondence_xml([("DOC1", "1", "2026-09-01")])),
            exports.CORRESPONDENCE,
        )
        with pytest.raises(exports.ExportRejected, match="outside the requested window"):
            exports.check_window(info, self.WINDOW)
