"""Parse "ready to collect" notices from UK pickup points and lockers.

Each carrier sends a notice when a parcel reaches a ParcelShop, Post Office,
pickup shop or locker. These notices name the pickup point and its postcode,
which ``parcels_to_collect`` exposes and the geo_location platform maps.
"""

from __future__ import annotations

import datetime as dt
import email
import email.utils
import logging
import re
from dataclasses import dataclass
from email.header import decode_header, make_header
from html import unescape
from typing import Any
from urllib.parse import quote

import aiohttp
from homeassistant.core import HomeAssistant
from homeassistant.helpers.aiohttp_client import async_get_clientsession
from homeassistant.util import dt as dt_util

_LOGGER = logging.getLogger(__name__)

# UK postcode, e.g. "SW1A 1AA", "LE67 8LQ", "W1A 1AA".
POSTCODE = r"[A-Z]{1,2}\d[A-Z\d]?\s*\d[A-Z]{2}"

POSTCODE_LOOKUP_URL = "https://api.postcodes.io/postcodes/{}"
POSTCODE_LOOKUP_TIMEOUT = aiohttp.ClientTimeout(total=10)

# Postcode -> (latitude, longitude), or None when the lookup found nothing.
# Pickup points do not move, so results are kept for the life of the process.
_POSTCODE_CACHE: dict[str, tuple[float, float] | None] = {}


@dataclass(frozen=True)
class CollectionCarrier:
    """How to read one carrier's collection notices."""

    key: str
    name: str
    domains: tuple[str, ...]
    tracking: str
    # Text that comes just before the pickup point's name and address.
    location_anchor: str


CARRIERS: tuple[CollectionCarrier, ...] = (
    CollectionCarrier(
        key="evri",
        name="Evri",
        domains=("evri.com",),
        tracking=r"\bH[0-9A-Z]{15}\b",
        location_anchor=r"(?:ParcelShop|Locker) (?:address|information)",
    ),
    CollectionCarrier(
        key="dpd_uk",
        name="DPD",
        domains=("dpd.co.uk", "dpdlocal.co.uk"),
        tracking=r"(?<!\d)\d{4}\s\d{4}\s\d{3}\s\d{3}(?!\d)",
        location_anchor=r"waiting for you at your DPD Pickup (?:Shop|Locker|Point)",
    ),
    CollectionCarrier(
        key="royal",
        name="Royal Mail",
        domains=("royalmail.com",),
        tracking=r"\b[A-Z]{2}\d{9}GB\b",
        location_anchor=r"ready to collect\W*from\W*",
    ),
    CollectionCarrier(
        key="inpost_uk",
        name="InPost",
        domains=("inpost.co.uk",),
        tracking=r"\bparcel\s+\(?([A-Z]{0,4}\d{8,24})\b",
        location_anchor=r"collect from the InPost locker at:",
    ),
)

COLLECTED_MARKERS = re.compile(
    r"thanks for collecting|was collected from|has been collected", re.IGNORECASE
)

# "Collect by Sunday 14 June", "pick it up by Monday 25 December 2023",
# "Available to pickup until Thursday 11th Jun".
COLLECT_BY = re.compile(
    r"(?:collect by|pick it up by|pick ?up until)\W+(?:[A-Za-z]+day\W+)?"
    r"(\d{1,2})(?:st|nd|rd|th)?\s+([A-Za-z]+)(?:\s+(\d{4}))?",
    re.IGNORECASE,
)
# "You now have 7 days to pick up your parcel"
COLLECT_WITHIN = re.compile(r"you now have (\d{1,2}) days", re.IGNORECASE)


def message_text(message: email.message.Message) -> str:
    """Return the visible text of a message as a single line."""
    html = plain = ""
    for part in message.walk():
        content_type = part.get_content_type()
        if content_type not in ("text/html", "text/plain"):
            continue
        payload = part.get_payload(decode=True)
        if not isinstance(payload, bytes):
            continue
        text = payload.decode(part.get_content_charset() or "utf-8", "replace")
        if content_type == "text/html" and not html:
            html = re.sub(
                r"<(script|style)\b.*?</\1>", " ", text, flags=re.DOTALL | re.IGNORECASE
            )
            html = re.sub(r"<[^>]+>", " ", html)
        elif content_type == "text/plain" and not plain:
            plain = text
    return " ".join(unescape(html or plain).split())


def _carrier_for(sender: str) -> CollectionCarrier | None:
    """Return the carrier whose domain sent the message."""
    _, address = email.utils.parseaddr(sender)
    domain = address.rpartition("@")[2].lower()
    for carrier in CARRIERS:
        if any(domain == d or domain.endswith(f".{d}") for d in carrier.domains):
            return carrier
    return None


def _message_date(message: email.message.Message) -> dt.date | None:
    """Return the local date a message was sent."""
    try:
        sent = email.utils.parsedate_to_datetime(str(message.get("Date", "")))
    except (TypeError, ValueError):
        return None
    if sent.tzinfo is not None:
        sent = dt_util.as_local(sent)
    return sent.date()


def _subject(message: email.message.Message) -> str:
    """Return the decoded subject."""
    try:
        return str(make_header(decode_header(str(message.get("Subject", "")))))
    except (UnicodeError, LookupError):
        return str(message.get("Subject", ""))


def _location(text: str, anchor: str) -> tuple[str, str] | None:
    """Return (address, postcode) of the pickup point after the anchor."""
    match = re.search(
        # Postcodes are printed in capitals; matching them case-sensitively
        # keeps ordinary words out while the anchor stays case-insensitive.
        rf"{anchor}\W*(.{{0,250}}?)\[?\b(?-i:({POSTCODE}))\b",
        text,
        re.IGNORECASE,
    )
    if not match:
        return None
    postcode = " ".join(match.group(2).upper().split())
    if " " not in postcode:
        postcode = f"{postcode[:-3]} {postcode[-3:]}"
    # Drop separators left over from table layouts ("|", "*", "-").
    words = [w for w in match.group(1).split() if any(c.isalnum() for c in w)]
    address = " ".join(words).strip(" ,*[")
    return address, postcode


def location_name(address: str) -> str:
    """Return a short name for the pickup point, e.g. "Example Post Office"."""
    first = address.split(",", maxsplit=1)[0].strip()
    words: list[str] = []
    for word in first.split():
        if word[0].isdigit() or not any(char.isalnum() for char in word):
            break
        words.append(word)
    return " ".join(words) or first or address


def _collect_by(text: str, sent: dt.date | None) -> dt.date | None:
    """Return the last day the parcel can be collected, when the notice says."""
    if sent and (within := COLLECT_WITHIN.search(text)):
        return sent + dt.timedelta(days=int(within.group(1)))
    match = COLLECT_BY.search(text)
    if not match:
        return None
    day, month, year = match.groups()
    base_year = int(year) if year else (sent or dt_util.now().date()).year
    for fmt in ("%d %B %Y", "%d %b %Y"):
        try:
            found = dt.datetime.strptime(f"{day} {month} {base_year}", fmt).date()
        except ValueError:
            continue
        if not year and sent and found < sent:
            found = found.replace(year=found.year + 1)
        return found
    return None


def parse_collection(raw: bytes) -> dict[str, Any] | None:
    """Return a collection event from a carrier notice, or None."""
    message = email.message_from_bytes(raw)
    carrier = _carrier_for(str(message.get("From", "")))
    if carrier is None:
        return None

    subject = _subject(message)
    text = message_text(message)
    sent = _message_date(message)
    collected = bool(COLLECTED_MARKERS.search(f"{subject} {text}"))

    tracking_match = re.search(carrier.tracking, f"{subject} {text}")
    tracking = None
    if tracking_match:
        tracking = tracking_match.group(tracking_match.lastindex or 0)

    event: dict[str, Any] = {
        "carrier": carrier.key,
        "carrier_name": carrier.name,
        "tracking": tracking,
        "collected": collected,
        "date": sent,
    }
    if collected:
        return event if tracking else None

    location = _location(text, carrier.location_anchor)
    if location is None:
        _LOGGER.debug(
            "No pickup point found in %s collection notice: %s",
            carrier.name,
            subject,
        )
        return None
    event["address"], event["postcode"] = location
    event["location"] = location_name(event["address"])
    event["collect_by"] = _collect_by(text, sent)
    return event


def summarize_collections(
    events: list[dict[str, Any]], today: dt.date
) -> list[dict[str, Any]]:
    """Return the parcels still waiting to be collected, oldest first."""
    waiting: dict[tuple[str, str], dict[str, Any]] = {}
    collected: set[tuple[str, str]] = set()
    for event in sorted(events, key=lambda e: e.get("date") or dt.date.min):
        key = (
            event["carrier"],
            event.get("tracking") or f"{event.get('postcode')}|{event.get('date')}",
        )
        if event["collected"]:
            collected.add(key)
            waiting.pop(key, None)
        elif key not in collected:
            # A reminder for the same parcel replaces the earlier notice.
            waiting[key] = event

    parcels = []
    for event in waiting.values():
        collect_by = event.get("collect_by")
        if collect_by and collect_by < today:
            continue
        parcels.append(
            {
                "carrier": event["carrier"],
                "carrier_name": event["carrier_name"],
                "tracking": event.get("tracking"),
                "location": event["location"],
                "address": event["address"],
                "postcode": event["postcode"],
                "ready_since": event["date"].isoformat() if event["date"] else None,
                "collect_by": collect_by.isoformat() if collect_by else None,
            }
        )
    return parcels


async def async_locate_postcode(
    hass: HomeAssistant, postcode: str
) -> tuple[float, float] | None:
    """Return the coordinates of a UK postcode from postcodes.io."""
    key = postcode.replace(" ", "").upper()
    if key in _POSTCODE_CACHE:
        return _POSTCODE_CACHE[key]

    session = async_get_clientsession(hass)
    try:
        async with session.get(
            POSTCODE_LOOKUP_URL.format(quote(key)),
            timeout=POSTCODE_LOOKUP_TIMEOUT,
        ) as response:
            if response.status == 404:
                _POSTCODE_CACHE[key] = None
                return None
            response.raise_for_status()
            result = (await response.json()).get("result") or {}
    except (aiohttp.ClientError, TimeoutError, ValueError) as err:
        # Not cached, so the lookup is retried on the next scan.
        _LOGGER.debug("Could not look up postcode %s: %s", postcode, err)
        return None

    latitude, longitude = result.get("latitude"), result.get("longitude")
    if latitude is None or longitude is None:
        _POSTCODE_CACHE[key] = None
        return None
    _POSTCODE_CACHE[key] = (float(latitude), float(longitude))
    return _POSTCODE_CACHE[key]


async def async_add_locations(
    hass: HomeAssistant, parcels: list[dict[str, Any]]
) -> None:
    """Add latitude and longitude to each parcel whose postcode is known."""
    for parcel in parcels:
        if coordinates := await async_locate_postcode(hass, parcel["postcode"]):
            parcel["latitude"], parcel["longitude"] = coordinates
