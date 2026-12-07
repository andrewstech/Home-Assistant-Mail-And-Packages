# UK carriers and parcels to collect

## Delivery sensors

| Carrier | Delivering (out for delivery today) | Delivered | Tracking number |
| :--- | :--- | :--- | :--- |
| **Evri** (`evri_*`) | "Your *shop* parcel is out for delivery" (and the older "is now with your local Evri courier for delivery") | "We've delivered your *shop* parcel" (and the older "successfully delivered") | `H` + 15 letters/digits |
| **DPD UK** (`dpd_uk_*`) | "Your *shop* order will be delivered today between …" from `yourdelivery@` / `yourorder@dpd.co.uk` and `yourdelivery@dpdlocal.co.uk` | "Great news, your *shop* parcel has been delivered" | 14 digits shown as `1234 5678 901 234` |
| **Royal Mail** (`royal_*`) | "Your parcel from *shop* is due to be delivered today" (and "is on its way") | "… has been delivered" | `AB123456789GB` |
| **DHL Express UK** (`dhl_*`) | On Demand Delivery emails, now also from `noreplyodd@dhl.com` | existing DHL rules | existing DHL rules |
| **Hermes** (`hermes_*`) | Pre-2022 `myhermes.co.uk` emails; Evri replaced Hermes in the UK | existing rules | — |

Not supported:

- **Parcelforce**: no genuine notification sample has been available to build from.
- **Yodel**: Yodel became "Yodel by InPost" and its services closed on 17 July 2026.

## Parcels to collect

`sensor.mail_parcels_to_collect` (select "Mail Parcels To Collect" in the sensor
list) counts parcels waiting at a ParcelShop, Post Office, DPD Pickup shop or
InPost locker. It reads the carriers' "ready to collect" notices:

| Carrier | Notice | Leaves the list when |
| :--- | :--- | :--- |
| Evri | "Your *shop* parcel is ready to collect" | "Thanks for collecting your *shop* parcel" arrives, or the "Collect by" date passes |
| DPD UK | "Your *shop* parcel is ready for you to collect from *pickup shop*" | the "Available to pickup until" date passes |
| Royal Mail | "Your *shop* parcel is ready to collect" | the notice is older than 14 days |
| InPost | "Your *carrier* parcel is ready for collection" | the 7 days in the notice pass |

Collection notices are searched for the last 14 days, independent of the
"days to search" option, because parcels wait at a pickup point for up to
18 days. DPD, Royal Mail and InPost send no collection confirmation that
has been verified against a genuine sample. Their parcels therefore stay listed
until their deadline passes, even if you have already collected them.

The sensor's `parcels` attribute lists each parcel:

```yaml
parcels:
  - carrier: evri
    carrier_name: Evri
    tracking: H00AAA0000000002
    location: Example Post Office
    address: Example Post Office, 1 High Street, Exampletown
    postcode: SW1A 1AA
    ready_since: "2026-06-04"
    collect_by: "2026-06-14"
    latitude: 51.50101      # only with "Look up pickup point locations"
    longitude: -0.14156
```

## Map of pickup points

Enable **Look up pickup point locations for the map** in the integration's
options. Each pickup point's postcode is then sent to
[postcodes.io](https://postcodes.io), a free UK open-data service, to get its
coordinates. Nothing else leaves Home Assistant. The option is off by default,
and each postcode is looked up only once.

Every pickup point holding parcels then appears as a `geo_location` entity named
after the pickup point and its carriers, for example "Example Post Office (DPD, Evri)".
Its state is the distance from home in km. Its attributes list the address,
parcel count, carriers, tracking numbers and earliest collect-by date. The
entity is removed once its parcels are collected.

[`collection-map-dashboard.yaml`](collection-map-dashboard.yaml) is a ready-made
dashboard view: a map of the pickup points next to a list of the parcels
waiting at them. To use it, open a dashboard, choose **Edit dashboard →
⋮ → Raw configuration editor**, and paste the view under `views:`.

To add only the map to an existing dashboard:

```yaml
type: map
title: Parcels to collect
geo_location_sources:
  - mail_and_packages
entities:
  - zone.home
```

All test messages, addresses and tracking numbers are synthetic.
