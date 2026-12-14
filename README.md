# Neakasa for Home Assistant

[![Home Assistant Marketplace custom repository](https://img.shields.io/badge/Marketplace-custom%20repository-blue.svg?style=for-the-badge)](https://www.home-assistant.io/integrations/marketplace/)

A custom integration that brings Neakasa self-cleaning litter boxes into Home Assistant through the Neakasa cloud.
It shows the litter box's status, the litter and waste bin levels and each cat's weight, and lets you start a cleaning
cycle and change the box's settings.

Supported devices: **Neakasa M1**.

## What you get

Each litter box becomes a device with these entities.

### Sensors

| Entity | Shows | Example | Enabled by default |
|---|---|---|---|
| Status | What the box is doing: idle, cleaning, leveling, tipped over, cat inside, paused, side bin panels missing, cleaning interrupted | Idle | yes |
| Litter level | Litter fill level | 80 % | yes |
| Litter amount | Too little / medium / enough / too much | Enough | yes |
| Waste bin | In place / full / not in place | In place | yes |
| Last visit | When a cat last left the box | 2026-12-14 14:52 | yes |
| Last visit duration | How long that visit took | 45 s | no |
| Wi-Fi signal | Signal strength (diagnostic) | -60 dB | no |
| *Cat* weight | Each cat's weight at its latest visit, one sensor per cat | 4.2 kg | yes |

### Binary sensor

| Entity | On when | Enabled by default |
|---|---|---|
| Waste bin full | The waste bin needs emptying | yes |

### Buttons

| Entity | Does | Enabled by default |
|---|---|---|
| Start cleaning | Starts a cleaning cycle | yes |
| Level litter | Levels the litter | yes |

### Switches

The box's settings, as in the Neakasa app.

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

## Installation

### From the Marketplace (Home Assistant 2026.11 and newer)

1. Go to **Settings → Marketplace**.
2. Add `https://github.com/AndreiArdelean1/hass-neakasa` as a custom repository with the type **Integration**.
   Adding a custom repository asks you to sign in with GitHub.
3. Find **Neakasa** in the Marketplace and download it.
4. Restart Home Assistant.

Installed it through HACS before? Nothing to do: Home Assistant 2026.11 moved it into the Marketplace, which keeps
updating it.

### With HACS (Home Assistant 2026.10 and older)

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

Sign in with the email and password of your Neakasa app account. Every litter box on the account is added. If you
add a litter box to the account later, reload the integration to pick it up.

**Update interval:** the integration asks the cloud for updates every 60 seconds. You can change this between 30 and 3600
seconds with the integration's **Configure** button.

### Upgrading from 1.x

Version 1.x made one integration entry per litter box. On upgrade, the entries of an account are merged into one
account entry. Entity IDs and history are kept.

## Troubleshooting

- **The Neakasa app keeps signing you out.** Signing in from Home Assistant can end the app's session. Create a
  second Neakasa account, share the litter box with it from the app, and sign in to Home Assistant with that one.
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

The tests run the integration in a real Home Assistant instance against a fake Neakasa cloud.

## Credits

This project began as a fork of hass-neakasa by @timniklas, which is no longer maintained. Thanks to @timniklas and
that project's contributors, whose work on the Neakasa cloud protocol made this integration possible.

## License

[MIT](LICENSE).

This integration isn't made, endorsed or supported by Neakasa. Use it at your own risk and within Neakasa's terms of
service.
