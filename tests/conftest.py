"""Builders for the two Patent Center exports, in the shapes Patent Center writes.

The element names are the tool's copies in `pcfetch/exports.py`.
"""

from __future__ import annotations

from datetime import date
from pathlib import Path

import pytest


def applications_xml(records: list[tuple[str, str]]) -> str:
    """An applications export: one `PairCustomer` per (application, customer)."""
    rows = "".join(
        f"<PairCustomer><applId>{app}</applId><customerNo>{customer}</customerNo>"
        f"<applicationStatusText>Docketed New Case - Ready for Examination </applicationStatusText>"
        f"</PairCustomer>"
        for app, customer in records
    )
    return f'<?xml version="1.0" encoding="UTF-8"?><PairCustomerList>{rows}</PairCustomerList>'


def correspondence_xml(rows: list[tuple[str, str, str]]) -> str:
    """A correspondence export: one row per (document id, customer, image date)."""
    body = "".join(
        f"<OutgoingCorrespondence><documentIdentifier>{doc}</documentIdentifier>"
        f"<applicationNumberText>18000003</applicationNumberText>"
        f"<customerNumber>{customer}</customerNumber>"
        f"<imageUploadDate>{imaged}T09:12:00</imageUploadDate>"
        f"<officialDate>{imaged}</officialDate></OutgoingCorrespondence>"
        for doc, customer, imaged in rows
    )
    return (
        '<?xml version="1.0" encoding="UTF-8"?>'
        f"<Outgoing_Correspondence_List>{body}</Outgoing_Correspondence_List>"
    )


@pytest.fixture
def write(tmp_path):
    """Write text to a file under tmp_path and return its path."""

    def _write(name: str, text: str) -> Path:
        path = tmp_path / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")
        return path

    return _write


def d(iso: str) -> date:
    return date.fromisoformat(iso)
