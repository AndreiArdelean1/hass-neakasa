# Neakasa for Home Assistant

[![Home Assistant Marketplace custom repository](https://img.shields.io/badge/Marketplace-custom%20repository-blue.svg?style=for-the-badge)](https://www.home-assistant.io/integrations/marketplace/)

A custom integration that brings Neakasa self-cleaning litter boxes into Home Assistant through the Neakasa cloud.
It shows the litter box's status, the litter and waste bin levels and every visit of each cat, lets you start or stop
a cleaning or leveling cycle and change the box's settings, and fires an event for each visit and cycle.

Supported devices: **Neakasa M1**.

## What you get

Each litter box becomes a device, each of its cats a device under it, and the account itself a device for the cloud
session.

### Litter box

| Entity | Type | Shows / does | Enabled by default |
|---|---|---|---|
| Status | Sensor | What the box is doing: idle, cleaning, leveling, tipped over, cat inside, paused, side bin panels missing, cleaning interrupted | yes |
| Litter level | Sensor | Litter fill level, e.g. 80 % | yes |
| Litter amount | Sensor | Too little / medium / enough / too much | yes |
| Waste bin | Sensor | In place / full / not in place | yes |
| Last visit | Sensor | When a cat last left the box | yes |
| Last visit duration | Sensor | How long that visit took | no |
| Last litter added | Sensor | When litter was last added | yes |
| Wi-Fi signal | Sensor | Signal strength (diagnostic) | no |
| Waste bin full | Binary sensor | On when the waste bin needs emptying | yes |
| Needs cleaning | Binary sensor | On when the box asks for a cleaning, off again once a cleaning ran | yes |
| Start cleaning / Stop cleaning | Button | Starts or stops a cleaning cycle | yes |
| Level litter / Stop leveling | Button | Starts or stops leveling the litter | yes |
| Activity | Event | Each visit, cleaning and leveling: see [Events](#events) | yes |

### Settings

The box's settings, as switches, as in the Neakasa app.

| Entity | Enabled by default |
|---|---|
| Automatic cleaning | yes |
| Kitten mode | no |
| Child lock | yes |
| Automatic cover | yes |
| Automatic leveling | yes |
| Silent mode | yes |
| Automatic recovery | no: use with care |
| Unstoppable cycle | yes |

A setting the box doesn't report shows as unknown and can still be switched; switching it makes the box report it
again. Automatic cleaning is the exception: it shows as unavailable until the box reports it. The log names the
missing properties once.

### Each cat

Cats come from the cat profiles in the Neakasa app, and new ones appear on their own.

| Entity | Type | Shows / does |
|---|---|---|
| Measured weight | Sensor | The weight measured at the cat's latest visit |
| Last visit | Sensor | When the cat last used the box |
| Visits today | Sensor | Visits since midnight |
| Time in box today | Sensor | Minutes in the box since midnight |
| Photo | Image | The photo from the cat's profile |
| Profile weight | Number | The weight saved in the cat's profile. The box compares each visit with the profile weights to tell the cats apart, so keeping it current keeps visits on the right cat. Changing it changes the profile in the Neakasa cloud, as the app does. |

The cat sensors use the visit history, which covers the last 7 days unless you change it in the options. A cat with
no visit in that time shows no last visit or weight.

Upgrading from an earlier version: each cat's weight sensor moves to the cat's device and is now called *Measured
weight*. Its entity ID and history stay.

### Account

| Entity | Type | Shows / does |
|---|---|---|
| Cloud session | Sensor | **Home Assistant** while the Neakasa cloud accepts Home Assistant's session; **Taken over** once it refused it, usually because the Neakasa app signed in with the same account. Its attributes say when Home Assistant signed in, and when the session was last accepted and refused. |
| Refresh data now | Button | Signs in again, taking the session back, and reads everything. This signs the Neakasa app out. |

### Events

The **Activity** entity of each litter box fires once for every record the Neakasa cloud keeps about the box:

| Event type | When |
|---|---|
| `cat_visit` | A cat left the box |
| `cleaning_completed` | A cleaning cycle finished |
| `leveling_completed` | A leveling cycle finished |

Every event has `started_at`, `ended_at`, `duration_seconds` and `record_id`. A `cat_visit` also has `cat_id`,
`cat_name`, `weight` and `weight_unit`; the cat is empty when the box didn't recognise it.

Each record fires once, also across restarts, and activity while Home Assistant was stopped fires when it starts
again. Activity from before the integration was set up isn't reported. Events come with the visit history, which is
read again after each visit and each finished cycle, so an event can fire a few minutes after the activity; use
`started_at` and `ended_at` for the real time.

```yaml
triggers:
  - trigger: state
    entity_id: event.litter_box_activity
conditions:
  - condition: state
    entity_id: event.litter_box_activity
    attribute: event_type
    state: cat_visit
actions:
  - action: notify.notify
    data:
      message: "{{ trigger.to_state.attributes.cat_name or 'A cat' }} used the litter box."
```

### Actions

**Calibrate litter level** (`neakasa.calibrate_litter`): tells the box how full the litter is now, from 1 to 100 %,
as the calibration in the Neakasa app does.

```yaml
action: neakasa.calibrate_litter
data:
  device_id: 0123456789abcdef0123456789abcdef  # the litter box
  percent: 60
```

**Set cat weight** (`neakasa.set_cat_weight`): saves a weight to a cat's profile, like the cat's Profile weight
entity. `unit` is `kg` or `lb`; leave it out to keep the unit of the profile.

```yaml
action: neakasa.set_cat_weight
data:
  device_id: 0123456789abcdef0123456789abcdef  # the cat
  weight: 4.8
  unit: kg
```

## Installation

Needs Home Assistant 2025.3 or newer.

### From the Marketplace (Home Assistant 2026.11 and newer)

1. Go to **Settings → Marketplace**.
2. Add `https://github.com/AndreiArdelean1/hass-neakasa` as a custom repository with the type **Integration**.
   Adding a custom repository asks you to sign in with GitHub.
3. Find **Neakasa** in the Marketplace and download it.
4. Restart Home Assistant.

Installed it through HACS before? Nothing to do: Home Assistant 2026.11 moved it into the Marketplace, which keeps
updating it.

### With HACS (Home Assistant 2025.3 to 2026.10)

1. In HACS, open the menu (⋮) and choose **Custom repositories**.
2. Add `https://github.com/AndreiArdelean1/hass-neakasa` with the type **Integration**.
3. Search for **Neakasa** in HACS and download it.
4. Restart Home Assistant.

### By hand

Download `neakasa.zip` from the [latest release](https://github.com/AndreiArdelean1/hass-neakasa/releases/latest)
and unpack it into `custom_components/neakasa` in your Home Assistant configuration folder:

```bash
mkdir -p custom_components/neakasa
cd custom_components/neakasa
wget https://github.com/AndreiArdelean1/hass-neakasa/releases/latest/download/neakasa.zip
unzip neakasa.zip && rm neakasa.zip
```

Then restart Home Assistant.

## Setup

[![Add the Neakasa integration to your Home Assistant.](https://my.home-assistant.io/badges/config_flow_start.svg)](https://my.home-assistant.io/redirect/config_flow_start/?domain=neakasa)

Or go to **Settings → Devices & services → Add integration** and pick **Neakasa**.

> **Use a separate Neakasa account for Home Assistant, not your main one.** The Neakasa cloud allows one sign-in per
> account: when Home Assistant signs in, the Neakasa app on your phone is signed out, and when you sign in to the app,
> Home Assistant loses its session. Create a second account in the Neakasa app, share the litter box with it from
> your main account, and sign in to Home Assistant with the second account.

Sign in with the email and password of that account. Every litter box on the account is added, and litter boxes
added to the account later appear on their own within 30 minutes (or at once with **Refresh data now**).

Home Assistant keeps its session across restarts, so a restart doesn't sign in again. When the session's token
expires, it is renewed without a new sign-in where possible.

To change the password, or to switch to another account, open the integration's menu (⋮) and choose
**Reconfigure**.

### Options

The integration's **Configure** button:

| Option | Default | Effect |
|---|---|---|
| Update interval | 60 seconds | How often to ask the cloud for the litter box status, from 30 to 3600 seconds |
| History | 7 days | How many days of visits and cleanings to load, from 1 to 30. The cat sensors use this history. |
| Live updates | off | Keeps a connection to the Neakasa cloud open, as the app does, so changes show up within seconds instead of at the next update. The regular updates continue alongside, and if the connection drops it is reopened, waiting longer after each failure (up to 5 minutes). |

### Upgrading from 1.x

Version 1.x made one integration entry per litter box. On upgrade, the entries of an account are merged into one
account entry. Entity IDs and history are kept.

## Troubleshooting

- **The Neakasa app keeps signing you out**, or the **Cloud session** sensor shows *Taken over*. The app and Home
  Assistant are using the same account. Use a separate account for Home Assistant, as described under
  [Setup](#setup), and change it with **Reconfigure**.
- **Visits show up late.** Visits and events come with the visit history. Turn on **Live updates** in the options so
  Home Assistant hears about each visit right away. The cloud can take a few minutes to add the visit to the history,
  so Home Assistant checks it again every 2 minutes, for up to 10 minutes.
- **A cat's visits go to the wrong cat.** The box tells cats apart by their profile weights. Set each cat's
  **Profile weight** to a recent measured weight.
- **Settings show as unknown.** The box isn't reporting them to the cloud, which some firmware does until a setting
  changes. Switch the setting once, from Home Assistant or the Neakasa app, and the box reports it again.
- **Reporting a problem:** open an [issue](https://github.com/AndreiArdelean1/hass-neakasa/issues) and attach the
  integration's diagnostics (device page → ⋮ → Download diagnostics). Passwords and network details are removed
  from them.

## Contributing

Pull requests are welcome. For a new feature, open an issue first so we can agree on the approach.

```bash
pip install -r requirements_test.txt
ruff check . && ruff format --check .
pytest
```

The tests run the integration in a real Home Assistant instance against a fake Neakasa cloud and a stand-in MQTT
broker.

## Credits

This project began as a fork of hass-neakasa by @timniklas, which is no longer maintained. Thanks to @timniklas and
that project's contributors, whose work on the Neakasa cloud protocol made this integration possible.

The live updates, the cat profile and calibration calls and the activity events follow what
[@roquerodrigo](https://github.com/roquerodrigo) worked out in
[neakasa-litterbox-sdk](https://github.com/roquerodrigo/neakasa-litterbox-sdk) and
[ha-neakasa-litterbox](https://github.com/roquerodrigo/ha-neakasa-litterbox) (MIT), and the cloud session sensor and
refresh button follow [@tabascoz](https://github.com/tabascoz)'s
[hass-neakasa](https://github.com/tabascoz/hass-neakasa) (MIT). Thanks to both.

## License

[MIT](LICENSE). Parts based on other MIT-licensed projects carry their own notices, in
[THIRD_PARTY_NOTICES](THIRD_PARTY_NOTICES).

This integration isn't made, endorsed or supported by Neakasa. Use it at your own risk and within Neakasa's terms of
service.
