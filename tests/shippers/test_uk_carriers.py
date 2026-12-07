"""Tests for UK carrier email rules (Evri, DPD UK, Royal Mail).

The fixture emails are synthetic: their subjects, senders and body wording
follow genuine 2025-2026 notifications, with personal data, shop names,
addresses and tracking numbers replaced.
"""

from pathlib import Path
from unittest.mock import patch

import pytest

from custom_components.mail_and_packages.const import (
    ATTR_COUNT,
    ATTR_TRACKING,
    SENSOR_DATA,
)
from custom_components.mail_and_packages.shippers.generic import GenericShipper
from tests.conftest import _generate_fetch_side_effect, _generate_search_side_effect


def _read_fixture(fixture: str) -> str:
    """Return the text of a fixture email."""
    return Path(f"tests/test_emails/{fixture}").read_text(encoding="utf-8")


async def _process(hass, mock_imap, fixture: str, sensor: str) -> dict:
    """Run one generic sensor against a single fixture email."""
    mock_imap.select.return_value = ("OK", [b""])
    mock_imap.search.side_effect = _generate_search_side_effect()
    mock_imap.fetch.side_effect = _generate_fetch_side_effect(_read_fixture(fixture))
    shipper = GenericShipper(
        hass, {"image_path": "test/path/", "image_name": "testfilename.jpg"}
    )
    with patch(
        "custom_components.mail_and_packages.shippers.generic.helpers.Path.mkdir"
    ):
        return await shipper.process(mock_imap, "today", sensor)


@pytest.mark.parametrize(
    ("fixture", "sensor", "count", "tracking"),
    [
        (
            "evri_out_for_delivery_2026.eml",
            "evri_delivering",
            1,
            ["H00AAA0000000001"],
        ),
        ("evri_delivered_2026.eml", "evri_delivered", 1, ["H00AAA0000000001"]),
        ("dpd_uk_delivered.eml", "dpd_uk_delivered", 1, ["1234 5678 901 234"]),
        ("royal_mail_uk_due_today.eml", "royal_delivering", 1, ["AB123456789GB"]),
        (
            "royal_mail_uk_delivered_2026.eml",
            "royal_delivered",
            1,
            ["AB123456789GB"],
        ),
    ],
)
async def test_current_uk_formats_are_counted(
    hass, mock_imap, fixture, sensor, count, tracking
):
    """Current Evri, DPD UK and Royal Mail notices count on the right sensor."""
    result = await _process(hass, mock_imap, fixture, sensor)

    assert result[ATTR_COUNT] == count
    assert result[ATTR_TRACKING] == tracking


@pytest.mark.parametrize(
    ("fixture", "sensor"),
    [
        # Parcels waiting at a pickup point are reported by
        # parcels_to_collect, not as delivered to the door or out for delivery.
        ("evri_ready_to_collect.eml", "evri_delivered"),
        ("evri_ready_to_collect.eml", "evri_delivering"),
        ("evri_collected.eml", "evri_delivering"),
        ("dpd_uk_ready_to_collect.eml", "dpd_uk_delivered"),
        ("royal_mail_uk_ready_to_collect.eml", "royal_delivering"),
        # The delivered notice must not count as out for delivery.
        ("evri_delivered_2026.eml", "evri_delivering"),
    ],
)
async def test_other_uk_notices_are_not_counted(hass, mock_imap, fixture, sensor):
    """Collection and delivered notices do not leak into other sensors."""
    result = await _process(hass, mock_imap, fixture, sensor)

    assert result[ATTR_COUNT] == 0


def test_uk_sender_addresses():
    """The UK rules use the sender addresses seen on genuine notifications."""
    assert SENSOR_DATA["evri_delivered"]["email"] == ["do-not-reply@evri.com"]
    assert "yourdelivery@dpdlocal.co.uk" in SENSOR_DATA["dpd_uk_delivered"]["email"]
    assert "yourdelivery@dpdlocal.co.uk" in SENSOR_DATA["dpd_uk_delivering"]["email"]
    for sensor in ("dhl_delivered", "dhl_delivering"):
        assert "noreplyodd@dhl.com" in SENSOR_DATA[sensor]["email"]


def test_previous_evri_subjects_still_match():
    """The 2022-era Evri subjects stay configured alongside the current ones."""
    assert "successfully delivered" in SENSOR_DATA["evri_delivered"]["subject"]
    assert (
        "is now with your local Evri courier for delivery"
        in SENSOR_DATA["evri_delivering"]["subject"]
    )
