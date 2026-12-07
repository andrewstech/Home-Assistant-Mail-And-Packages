"""Tests for the parcels_to_collect sensor (UK pickup points and lockers)."""

import datetime as dt
from pathlib import Path
from unittest.mock import AsyncMock, patch

import aiohttp
import pytest
from aioresponses import aioresponses
from freezegun import freeze_time

from custom_components.mail_and_packages.const import (
    ATTR_COUNT,
    COLLECT_DETAILS,
    COLLECT_SENSOR,
    COLLECTION_LOOKBACK_DAYS,
    CONF_LOCATE_COLLECTION_POINTS,
    SENSOR_DATA,
    SENSOR_TYPES,
)
from custom_components.mail_and_packages.sensor import PackagesSensor
from custom_components.mail_and_packages.shippers.generic import GenericShipper
from custom_components.mail_and_packages.shippers.generic import (
    collection as collection_module,
)
from custom_components.mail_and_packages.shippers.generic.collection import (
    async_locate_postcode,
    location_name,
    parse_collection,
    summarize_collections,
)
from tests.conftest import _generate_search_side_effect

LOOKUP = "https://api.postcodes.io/postcodes/{}"


def _raw(fixture: str) -> bytes:
    """Return a fixture email as bytes."""
    return Path(f"tests/test_emails/{fixture}").read_bytes()


def _message(sender: str, subject: str, body: str, date: str) -> bytes:
    """Build a plain-text notice."""
    return (
        f"From: Notices <{sender}>\r\nSubject: {subject}\r\nDate: {date}\r\n"
        "Content-Type: text/plain; charset=UTF-8\r\n\r\n"
        f"{body}\r\n"
    ).encode()


@pytest.fixture(autouse=True)
def clear_postcode_cache():
    """Start each test without remembered postcode lookups."""
    collection_module._POSTCODE_CACHE.clear()
    yield
    collection_module._POSTCODE_CACHE.clear()


def test_registration():
    """The collection sensor has search data and an entity description."""
    assert COLLECT_SENSOR in SENSOR_DATA
    assert COLLECT_SENSOR in SENSOR_TYPES
    assert "Thanks for collecting" in SENSOR_DATA[COLLECT_SENSOR]["subject"]


@pytest.mark.parametrize(
    ("fixture", "expected"),
    [
        (
            "evri_ready_to_collect.eml",
            {
                "carrier": "evri",
                "carrier_name": "Evri",
                "tracking": "H00AAA0000000002",
                "location": "Example Post Office",
                "address": "Example Post Office, 1 High Street, Exampletown",
                "postcode": "SW1A 1AA",
                "collect_by": dt.date(2026, 6, 14),
            },
        ),
        (
            "dpd_uk_ready_to_collect.eml",
            {
                "carrier": "dpd_uk",
                "carrier_name": "DPD",
                "tracking": "1234 5678 901 299",
                "location": "Example Post Office",
                "postcode": "SW1A 1AA",
                "collect_by": dt.date(2026, 6, 11),
            },
        ),
        (
            "royal_mail_uk_ready_to_collect.eml",
            {
                "carrier": "royal",
                "carrier_name": "Royal Mail",
                "tracking": "AB987654321GB",
                "location": "Exampletown Post Office",
                "address": "Exampletown Post Office",
                "postcode": "EC1A 1BB",
                "collect_by": None,
            },
        ),
        (
            "inpost_uk_ready_for_collection.eml",
            {
                "carrier": "inpost_uk",
                "carrier_name": "InPost",
                "tracking": "1234567890",
                "location": "UKEXA00001 Example Store",
                "postcode": "W1A 1AA",
                "collect_by": dt.date(2026, 6, 11),
            },
        ),
    ],
)
def test_parse_ready_notices(fixture, expected):
    """Each carrier's notice yields the pickup point and deadline."""
    event = parse_collection(_raw(fixture))

    assert event is not None
    assert event["collected"] is False
    assert event["date"] == dt.date(2026, 6, 4)
    for key, value in expected.items():
        assert event[key] == value


def test_parse_collected_notice():
    """Evri's collection confirmation is read as a collected event."""
    event = parse_collection(_raw("evri_collected.eml"))

    assert event == {
        "carrier": "evri",
        "carrier_name": "Evri",
        "tracking": "H00AAA0000000002",
        "collected": True,
        "date": dt.date(2026, 6, 5),
    }


def test_parse_ignores_other_senders_and_missing_locations():
    """Unknown senders and notices without a pickup point are skipped."""
    assert (
        parse_collection(
            _message(
                "shop@example.com",
                "Your parcel is ready to collect",
                "ParcelShop address Example Post Office, SW1A 1AA",
                "Thu, 04 Jun 2026 08:00:00 +0000",
            )
        )
        is None
    )
    assert (
        parse_collection(
            _message(
                "do-not-reply@evri.com",
                "Your parcel is ready to collect",
                "Your parcel is ready to collect from your selected ParcelShop.",
                "Thu, 04 Jun 2026 08:00:00 +0000",
            )
        )
        is None
    )
    # A collection confirmation without a tracking number cannot be matched.
    assert (
        parse_collection(
            _message(
                "do-not-reply@evri.com",
                "Thanks for collecting your parcel",
                "Your parcel was collected.",
                "Thu, 04 Jun 2026 08:00:00 +0000",
            )
        )
        is None
    )


def test_parse_handles_table_layout_and_compact_postcodes():
    """Table separators are dropped and compact postcodes are spaced."""
    event = parse_collection(
        _message(
            "yourdelivery@dpdlocal.co.uk",
            "Your parcel is ready for you to collect from Example Shop",
            "| Your parcel is waiting for you at your DPD Pickup Shop | | Example Shop "
            "| | 2 Main Road | | SW1A1AA | Available to pickup until * | | "
            "Friday 2nd Jan | Your parcel: 1111 2222 333 444 |",
            "Mon, 29 Dec 2025 10:00:00 +0000",
        )
    )

    assert event["location"] == "Example Shop"
    assert event["address"] == "Example Shop 2 Main Road"
    assert event["postcode"] == "SW1A 1AA"
    # The deadline falls in the next year.
    assert event["collect_by"] == dt.date(2026, 1, 2)


def test_parse_collect_by_with_year():
    """A deadline that names its year is used as written."""
    event = parse_collection(
        _message(
            "do-not-reply@evri.com",
            "Your parcel is ready to collect from your local Evri ParcelShop",
            "Please pick it up by Monday 25 December 2023 ParcelShop information "
            "Example Post Office 1 High Street, Exampletown, SW1A 1AA Open today "
            "Tracking number H00AAA0000000003",
            "Fri, 15 Dec 2023 12:39:55 +0000",
        )
    )

    assert event["collect_by"] == dt.date(2023, 12, 25)
    assert event["location"] == "Example Post Office"


def test_location_name_falls_back_to_address():
    """A pickup point without a leading name keeps its address."""
    assert location_name("1 High Street") == "1 High Street"


def _event(**kwargs):
    """Return a ready-to-collect event."""
    event = {
        "carrier": "evri",
        "carrier_name": "Evri",
        "tracking": "H00AAA0000000002",
        "collected": False,
        "date": dt.date(2026, 6, 4),
        "location": "Example Post Office",
        "address": "Example Post Office, 1 High Street",
        "postcode": "SW1A 1AA",
        "collect_by": dt.date(2026, 6, 14),
    }
    event.update(kwargs)
    return event


def test_summarize_lists_waiting_parcels():
    """A ready notice lists the parcel with its dates."""
    assert summarize_collections([_event()], dt.date(2026, 6, 6)) == [
        {
            "carrier": "evri",
            "carrier_name": "Evri",
            "tracking": "H00AAA0000000002",
            "location": "Example Post Office",
            "address": "Example Post Office, 1 High Street",
            "postcode": "SW1A 1AA",
            "ready_since": "2026-06-04",
            "collect_by": "2026-06-14",
        }
    ]


def test_summarize_drops_collected_and_expired_parcels():
    """Collected parcels and parcels past their deadline are not listed."""
    collected = _event(collected=True, date=dt.date(2026, 6, 5))
    expired = _event(tracking="H00AAA0000000009", collect_by=dt.date(2026, 6, 5))

    assert summarize_collections([_event(), collected], dt.date(2026, 6, 6)) == []
    assert summarize_collections([expired], dt.date(2026, 6, 6)) == []


def test_summarize_keeps_latest_reminder_and_untracked_parcels():
    """A reminder replaces the first notice; untracked parcels are kept apart."""
    reminder = _event(date=dt.date(2026, 6, 8), collect_by=dt.date(2026, 6, 15))
    untracked = _event(carrier="royal", tracking=None, collect_by=None, date=None)

    parcels = summarize_collections(
        [reminder, _event(), untracked], dt.date(2026, 6, 9)
    )

    assert [p["collect_by"] for p in parcels] == [None, "2026-06-15"]
    assert parcels[0]["ready_since"] is None


async def _process(hass, mock_imap, config: dict, fixtures: list[str]) -> dict:
    """Run the collection sensor over the given fixture emails."""
    mock_imap.select.return_value = ("OK", [b""])
    mock_imap.search.side_effect = _generate_search_side_effect()
    messages = {str(i): _raw(f) for i, f in enumerate(fixtures, start=1)}
    # Fall back from UID FETCH to the fetch mock below.
    mock_imap.uid.side_effect = AttributeError

    async def fetch(email_id, parts):
        uids = email_id.decode() if isinstance(email_id, bytes) else email_id
        response = AsyncMock(result="OK", lines=[])
        for uid in uids.split(","):
            response.lines.extend(
                [f"{uid} (UID {uid} BODY[TEXT] {{1234}}".encode(), messages[uid]]
            )
        return response

    mock_imap.fetch.side_effect = fetch
    shipper = GenericShipper(hass, config)
    search = AsyncMock(return_value=("OK", [" ".join(messages).encode()]))
    with patch(
        "custom_components.mail_and_packages.shippers.generic.search.email_search",
        search,
    ):
        result = await shipper.process(mock_imap, "06-Jun-2026", COLLECT_SENSOR)
    return result, search


@freeze_time("2026-06-06 12:00:00")
async def test_process_lists_parcels_without_lookup(hass, mock_imap):
    """The sensor counts waiting parcels and searches its own window."""
    result, search = await _process(
        hass,
        mock_imap,
        {},
        ["evri_ready_to_collect.eml", "royal_mail_uk_ready_to_collect.eml"],
    )

    parcels = result[COLLECT_DETAILS]["parcels"]
    assert result[ATTR_COUNT] == 2
    assert [p["carrier"] for p in parcels] == ["evri", "royal"]
    assert all("latitude" not in p for p in parcels)

    since = search.call_args.kwargs["date"]
    expected = (
        dt.datetime.now() - dt.timedelta(days=COLLECTION_LOOKBACK_DAYS)
    ).strftime("%d-%b-%Y")
    assert since == expected


@freeze_time("2026-06-06 12:00:00")
async def test_process_drops_collected_parcel(hass, mock_imap):
    """Evri's collection confirmation removes the parcel."""
    result, _ = await _process(
        hass,
        mock_imap,
        {},
        ["evri_ready_to_collect.eml", "evri_collected.eml"],
    )

    assert result[ATTR_COUNT] == 0
    assert result[COLLECT_DETAILS] == {"parcels": []}


@freeze_time("2026-06-06 12:00:00")
async def test_process_adds_locations_when_enabled(hass, mock_imap):
    """With the option on, each pickup point gets coordinates."""
    with aioresponses() as mocked:
        mocked.get(
            LOOKUP.format("SW1A1AA"),
            payload={"status": 200, "result": {"latitude": 51.5, "longitude": -0.14}},
        )
        result, _ = await _process(
            hass,
            mock_imap,
            {CONF_LOCATE_COLLECTION_POINTS: True},
            ["evri_ready_to_collect.eml"],
        )

    parcel = result[COLLECT_DETAILS]["parcels"][0]
    assert (parcel["latitude"], parcel["longitude"]) == (51.5, -0.14)


async def test_locate_postcode_caches_results(hass):
    """Found and unknown postcodes are looked up once."""
    with aioresponses() as mocked:
        mocked.get(
            LOOKUP.format("SW1A1AA"),
            payload={"result": {"latitude": 51.5, "longitude": -0.14}},
        )
        mocked.get(LOOKUP.format("ZZ11ZZ"), status=404)

        assert await async_locate_postcode(hass, "sw1a 1aa") == (51.5, -0.14)
        assert await async_locate_postcode(hass, "SW1A 1AA") == (51.5, -0.14)
        assert await async_locate_postcode(hass, "ZZ1 1ZZ") is None
        assert await async_locate_postcode(hass, "ZZ1 1ZZ") is None

    assert collection_module._POSTCODE_CACHE == {
        "SW1A1AA": (51.5, -0.14),
        "ZZ11ZZ": None,
    }


async def test_locate_postcode_retries_after_errors(hass):
    """Network errors are not cached, so the next scan tries again."""
    with aioresponses() as mocked:
        mocked.get(LOOKUP.format("SW1A1AA"), exception=aiohttp.ClientError())
        assert await async_locate_postcode(hass, "SW1A 1AA") is None
        assert "SW1A1AA" not in collection_module._POSTCODE_CACHE

        mocked.get(LOOKUP.format("SW1A1AA"), status=500)
        assert await async_locate_postcode(hass, "SW1A 1AA") is None

        mocked.get(LOOKUP.format("SW1A1AA"), payload={"result": None})
        assert await async_locate_postcode(hass, "SW1A 1AA") is None
        assert collection_module._POSTCODE_CACHE["SW1A1AA"] is None


def test_sensor_exposes_parcels():
    """The sensor shows the waiting parcels as an attribute."""
    sensor = object.__new__(PackagesSensor)
    sensor.type = COLLECT_SENSOR
    sensor._name = "Mail Parcels To Collect"
    sensor._tracking_key = "parcels_to_tracking"
    sensor.coordinator = AsyncMock()
    parcels = summarize_collections([_event()], dt.date(2026, 6, 6))
    sensor.coordinator.data = {COLLECT_DETAILS: {"parcels": parcels}}

    assert sensor.extra_state_attributes == {"parcels": parcels}

    sensor.coordinator.data = {}
    assert sensor.extra_state_attributes == {"parcels": []}
