"""Tests for the pickup point map entities (geo_location platform)."""

from unittest.mock import patch

from homeassistant.const import CONF_RESOURCES
from pytest_homeassistant_custom_component.common import MockConfigEntry

from custom_components.mail_and_packages.const import (
    COLLECT_DETAILS,
    COLLECT_SENSOR,
    CONFIG_VER,
    DOMAIN,
)
from custom_components.mail_and_packages.geo_location import collection_points
from tests.const import FAKE_CONFIG_DATA, FAKE_UPDATE_DATA


def _parcel(**kwargs):
    """Return a located parcel waiting at a pickup point."""
    parcel = {
        "carrier": "evri",
        "carrier_name": "Evri",
        "tracking": "H00AAA0000000002",
        "location": "Example Post Office",
        "address": "Example Post Office, 1 High Street",
        "postcode": "SW1A 1AA",
        "ready_since": "2026-06-04",
        "collect_by": "2026-06-14",
        "latitude": 51.50101,
        "longitude": -0.14156,
    }
    parcel.update(kwargs)
    return parcel


def _data(parcels):
    """Return coordinator data holding the given parcels."""
    return {**FAKE_UPDATE_DATA, COLLECT_DETAILS: {"parcels": parcels}}


async def _setup(hass, parcels, resources=None):
    """Set up a mailbox whose scan returns the given parcels."""
    config = dict(FAKE_CONFIG_DATA)
    config[CONF_RESOURCES] = resources or [
        *FAKE_CONFIG_DATA[CONF_RESOURCES],
        COLLECT_SENSOR,
    ]
    entry = MockConfigEntry(
        domain=DOMAIN, title="imap.test.email", data=config, version=CONFIG_VER
    )
    entry.add_to_hass(hass)
    with patch(
        "custom_components.mail_and_packages.coordinator.MailDataUpdateCoordinator.process_emails",
        return_value=_data(parcels),
    ):
        assert await hass.config_entries.async_setup(entry.entry_id)
        await hass.async_block_till_done()
    return entry


def test_collection_points_group_parcels_and_skip_unlocated():
    """Parcels at the same pickup point share one map point."""
    points = collection_points(
        [
            _parcel(),
            _parcel(carrier="dpd_uk", carrier_name="DPD", tracking="1234"),
            _parcel(location="Other Shop", postcode="EC1A 1BB"),
            _parcel(location="Unlocated", latitude=None),
        ]
    )

    assert list(points) == ["sw1a 1aa|example post office", "ec1a 1bb|other shop"]
    assert len(points["sw1a 1aa|example post office"]["parcels"]) == 2


async def test_pickup_points_shown_on_map(hass):
    """A pickup point holding parcels becomes a geo_location entity."""
    entry = await _setup(
        hass,
        [
            _parcel(),
            _parcel(
                carrier="dpd_uk",
                carrier_name="DPD",
                tracking="1234 5678 901 299",
                collect_by="2026-06-11",
            ),
            _parcel(location="Not Found", latitude=None, longitude=None),
        ],
    )

    states = hass.states.async_all("geo_location")
    assert len(states) == 1
    state = states[0]
    assert state.name == "Example Post Office (DPD, Evri)"
    assert state.attributes["source"] == DOMAIN
    assert state.attributes["latitude"] == 51.50101
    assert state.attributes["longitude"] == -0.14156
    assert state.attributes["unit_of_measurement"] == "km"
    assert state.attributes["parcel_count"] == 2
    assert state.attributes["carriers"] == ["DPD", "Evri"]
    assert state.attributes["tracking"] == ["H00AAA0000000002", "1234 5678 901 299"]
    assert state.attributes["collect_by"] == "2026-06-11"
    assert state.attributes["postcode"] == "SW1A 1AA"
    assert float(state.state) > 0

    # A new scan moves one parcel and the other is collected.
    coordinator = entry.runtime_data.coordinator
    coordinator.async_set_updated_data(_data([_parcel(collect_by=None)]))
    await hass.async_block_till_done()

    state = hass.states.get(state.entity_id)
    assert state.name == "Example Post Office (Evri)"
    assert state.attributes["parcel_count"] == 1
    assert state.attributes["collect_by"] is None

    # Once every parcel is collected the pickup point leaves the map.
    coordinator.async_set_updated_data(_data([]))
    await hass.async_block_till_done()
    assert hass.states.async_all("geo_location") == []

    assert await hass.config_entries.async_unload(entry.entry_id)
    await hass.async_block_till_done()


async def test_no_map_without_collection_sensor(hass):
    """Mailboxes that do not track collections add no map entities."""
    await _setup(hass, [_parcel()], resources=FAKE_CONFIG_DATA[CONF_RESOURCES])

    assert hass.states.async_all("geo_location") == []
