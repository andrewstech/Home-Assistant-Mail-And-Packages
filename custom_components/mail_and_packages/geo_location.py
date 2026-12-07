"""Show pickup points holding parcels on the Home Assistant map.

One geo_location entity is created for each pickup point (ParcelShop, Post
Office, DPD Pickup shop or locker) that holds parcels waiting to be collected,
and removed again once they are collected. Entities need coordinates, so they
only appear when "Look up pickup point locations" is enabled.

Add them to a map card with:

    type: map
    geo_location_sources:
      - mail_and_packages
"""

from __future__ import annotations

import logging
from typing import Any

from homeassistant.components.geo_location import GeolocationEvent
from homeassistant.const import CONF_RESOURCES, UnitOfLength
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers.entity_platform import AddEntitiesCallback
from homeassistant.util.location import distance

from . import MailAndPackagesConfigEntry
from .const import COLLECT_DETAILS, COLLECT_SENSOR, DOMAIN

_LOGGER = logging.getLogger(__name__)

SOURCE = DOMAIN


async def async_setup_entry(
    hass: HomeAssistant,
    entry: MailAndPackagesConfigEntry,
    async_add_entities: AddEntitiesCallback,
) -> None:
    """Set up pickup point entities for a mailbox."""
    coordinator = entry.runtime_data.coordinator
    if COLLECT_SENSOR not in coordinator.config.get(CONF_RESOURCES, []):
        return

    manager = CollectionPointManager(hass, coordinator, async_add_entities)
    entry.async_on_unload(coordinator.async_add_listener(manager.async_update))
    entry.async_on_unload(manager.async_remove_all)
    manager.async_update()


def collection_points(parcels: list[dict[str, Any]]) -> dict[str, dict[str, Any]]:
    """Group located parcels by the pickup point that holds them."""
    points: dict[str, dict[str, Any]] = {}
    for parcel in parcels:
        if parcel.get("latitude") is None or parcel.get("longitude") is None:
            continue
        key = f"{parcel['postcode']}|{parcel['location']}".lower()
        point = points.setdefault(
            key,
            {
                "location": parcel["location"],
                "address": parcel["address"],
                "postcode": parcel["postcode"],
                "latitude": parcel["latitude"],
                "longitude": parcel["longitude"],
                "parcels": [],
            },
        )
        point["parcels"].append(parcel)
    return points


class CollectionPointManager:
    """Add, update and remove pickup point entities as parcels change."""

    def __init__(
        self,
        hass: HomeAssistant,
        coordinator: Any,
        async_add_entities: AddEntitiesCallback,
    ) -> None:
        """Initialize the manager."""
        self.hass = hass
        self.coordinator = coordinator
        self.async_add_entities = async_add_entities
        self.entities: dict[str, CollectionPointEvent] = {}

    @callback
    def async_update(self) -> None:
        """Reconcile entities with the latest scan."""
        data = self.coordinator.data or {}
        parcels = (data.get(COLLECT_DETAILS) or {}).get("parcels") or []
        points = collection_points(parcels)

        for key in list(self.entities):
            if key not in points:
                entity = self.entities.pop(key)
                self.hass.async_create_task(entity.async_remove(force_remove=True))

        new_entities = []
        for key, point in points.items():
            if key in self.entities:
                self.entities[key].async_set_point(point)
            else:
                entity = CollectionPointEvent(self.hass, point)
                self.entities[key] = entity
                new_entities.append(entity)
        if new_entities:
            self.async_add_entities(new_entities)

    @callback
    def async_remove_all(self) -> None:
        """Forget all entities when the mailbox is unloaded."""
        self.entities.clear()


class CollectionPointEvent(GeolocationEvent):
    """A pickup point holding one or more parcels."""

    _attr_should_poll = False
    _attr_icon = "mdi:package-variant"
    _attr_source = SOURCE
    _attr_unit_of_measurement = UnitOfLength.KILOMETERS

    def __init__(self, hass: HomeAssistant, point: dict[str, Any]) -> None:
        """Initialize the entity."""
        self.hass = hass
        self._point = point
        self._apply(point)

    def _apply(self, point: dict[str, Any]) -> None:
        """Set name, position and distance from a pickup point."""
        self._point = point
        carriers = sorted({p["carrier_name"] for p in point["parcels"]})
        self._attr_name = f"{point['location']} ({', '.join(carriers)})"
        self._attr_latitude = point["latitude"]
        self._attr_longitude = point["longitude"]
        home = self.hass.config
        meters = distance(
            home.latitude, home.longitude, point["latitude"], point["longitude"]
        )
        self._attr_distance = meters / 1000 if meters is not None else None

    @callback
    def async_set_point(self, point: dict[str, Any]) -> None:
        """Update the entity from a newer scan."""
        # Setting the _attr_ values also clears Home Assistant's cached
        # property values, so the new position is written.
        self._apply(point)
        if self.entity_id:
            self.async_write_ha_state()

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        """Return the parcels waiting at this pickup point."""
        parcels = self._point["parcels"]
        collect_by = sorted(p["collect_by"] for p in parcels if p.get("collect_by"))
        return {
            "address": self._point["address"],
            "postcode": self._point["postcode"],
            "parcel_count": len(parcels),
            "carriers": sorted({p["carrier_name"] for p in parcels}),
            "tracking": [p["tracking"] for p in parcels if p.get("tracking")],
            "collect_by": collect_by[0] if collect_by else None,
        }
