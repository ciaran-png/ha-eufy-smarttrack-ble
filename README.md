<h1 align="center">eufy SmartTrack BLE — Local Bluetooth for Home Assistant</h1>

<p align="center">
  <b>Ring your keys, read the battery and react to the tag's button, entirely over local Bluetooth.</b><br>
  <sub>eufy Security SmartTrack Link (<code>T87B0</code>) · No cloud · No eufy account · No key or serial number · Works with Home Assistant Bluetooth adapters and ESPHome Bluetooth proxies</sub>
</p>

<p align="center">
  <a href="https://github.com/hacs/integration"><img alt="HACS: Integration" src="https://img.shields.io/badge/HACS-Integration-41BDF5"></a>
  <a href="https://github.com/ciaran-png/ha-eufy-smarttrack-ble/actions/workflows/validate.yml"><img alt="Hassfest" src="https://img.shields.io/github/actions/workflow/status/ciaran-png/ha-eufy-smarttrack-ble/validate.yml?branch=main&label=hassfest"></a>
  <a href="https://github.com/ciaran-png/ha-eufy-smarttrack-ble/actions/workflows/validate.yml"><img alt="Tests" src="https://img.shields.io/github/actions/workflow/status/ciaran-png/ha-eufy-smarttrack-ble/validate.yml?branch=main&label=tests"></a>
  <a href="LICENSE"><img alt="License: MIT" src="https://img.shields.io/badge/license-MIT-2ea44f"></a>
</p>

<p align="center">
  <img alt="The eufy tag card: SmartTrack Link 0004, Garage, heard just now, battery full, last double press, Find it" src="docs/images/card.png" width="520"><br>
  <sub>The card that comes with the integration, shown with a pretend tag.</sub>
</p>

## Why This Exists

The SmartTrack Link has been on sale for about three years. It is a good little tracker: a replaceable CR2032, a loud buzzer, a button on the front. This integration lets Home Assistant talk to the tag directly over Bluetooth.

It speaks the tag's own Bluetooth protocol, worked out from the author's own hardware and written down in [`docs/protocol-spec.md`](docs/protocol-spec.md):

- **No cloud and no subscription.** Nothing leaves your network, and it keeps working with the internet unplugged.
- **No account, key or serial number.** Ringing the tag and reading its battery need none of them.
- **The button works with no connection at all.** A double-tap is picked up passively from the air.
- **Kind to the coin cell.** The tag is only connected to when you ring it or when its battery is read, about twice a day.

## Supported Hardware

| Product | Model | SKU | FCC ID | Tested firmware | Status |
|---|---|---|---|---|---|
| eufy Security SmartTrack Link | `T87B0` | `E87B0011` (2-pack `E87B0011-4`) | `2AOKB-T87B0` | `2.6.4` | Supported |

You also need a Bluetooth radio Home Assistant can use: a local adapter or an [ESPHome Bluetooth proxy](https://esphome.io/components/bluetooth_proxy.html). Ringing and battery reads need one that allows **active connections**. Presence and the button work through any scanner, passive ones included.

Other eufy trackers (SmartTrack Card and others) are not supported. If you own one and want to help, open an issue.

## Features

| | |
|---|---|
| **Ring Tag / Stop Ring** | Starts the buzzer and sends the tag's stop command, by hand or after the configured duration. Not every tag stops on command: see [The tag keeps ringing](#the-tag-keeps-ringing). |
| **Button events** | One `double_press` event per double-tap of the tag's button, with no connection made. |
| **Battery** | The tag's own four-step battery state, plus a low-battery binary sensor. |
| **Presence** | A `device_tracker` that is `home` while any of your scanners hears the tag. |
| **Nearest scanner** | Which adapter or proxy heard the tag last, with its room as an attribute. |
| **Survives restarts** | Battery, firmware, button count and settings are restored from disk without waking the tag. |
| **Diagnostics** | Downloadable diagnostics with every address redacted. |

## Entities

Entity IDs below assume a tag named **Keys**.

| Entity | Type | Details |
|---|---|---|
| `button.keys_ring_tag` | Button | Rings the buzzer (`mdi:bell-ring`). Attributes `ringing`, `ring_started`, `ring_ends`, `stop_failed` and `stops_on_command` are Home Assistant's record of the last ring (the tag does not report it) |
| `button.keys_stop_ring` | Button | Sends the stop command (`mdi:bell-off`). An error with **Stops on Command** off |
| `button.keys_refresh_telemetry` | Button · diagnostic | Reads battery, firmware and TX power now (`mdi:refresh`) |
| `number.keys_ring_duration` | Number · config | `0`–`30` s, default `5`. `0` = no automatic stop; the tag plays its own built-in cycle, about a minute on the tag that was timed |
| `switch.keys_stops_on_command` | Switch · config | Default on. Off for a tag that keeps ringing after the stop command: it is then never sent, and Ring Duration is ignored |
| `event.keys_button` | Event · `button` | Event type `double_press`; attribute `press_count` |
| `sensor.keys_battery` | Sensor · `battery` | `100`, `60`, `25` or `5` % (see the note below) |
| `sensor.keys_battery_level` | Sensor · `enum` | `full`, `medium`, `low`, `critical` |
| `binary_sensor.keys_battery_low` | Binary sensor · `battery` | On at `low` or `critical` |
| `sensor.keys_nearest_scanner` | Sensor | Name of the adapter or proxy that heard the tag; attribute `room` is that receiver's area |
| `sensor.keys_last_seen` | Sensor · `timestamp` · diagnostic | When the tag was last heard, to the minute |
| `sensor.keys_last_button_press` | Sensor · `timestamp` | When the button was last double-tapped |
| `sensor.keys_button_press_count` | Sensor · `total_increasing` | Double-taps counted since the tag was added |
| `sensor.keys_signal_strength` | Sensor · diagnostic | RSSI in dBm |
| `sensor.keys_tx_power` | Sensor · diagnostic | The tag's transmit power in dBm |
| `device_tracker.keys` | Device tracker · `bluetooth_le` | `home` if heard in the last 15 minutes, otherwise `not_home` |

The tag reports its battery as one of four states, not as a percentage. The **Battery** sensor maps them to `100 / 60 / 25 / 5` so battery cards and low-battery automations work; **Battery Level** shows what the tag actually said.

### Services

| Service | Fields | What it does |
|---|---|---|
| `eufy_smarttrack_ble.ring` | `device_id`, optional `duration` (`0`–`30` s) | Rings one or more tags. `duration` overrides the tag's Ring Duration for that call. Ignored with **Stops on Command** off. |
| `eufy_smarttrack_ble.stop_ring` | `device_id` | Sends the stop command and cancels any pending automatic stop. |

## How Passive Double-Tap "Find Phone" Works Under the Hood

A double-tap of the tag's button is sent as a Bluetooth advertisement, so any scanner in range receives it:

1. For **15 seconds** after a double-tap the tag transmits a fast burst of advertisements, one roughly every 150 ms, about 96 packets in all.
2. The burst does not come from the tag's normal address. It comes from a second address derived from it, **`ADDR_BASE + 0x010101`**: each of the three low bytes is incremented by one, wrapping at `0xFF` with no carry.

   ```text
   tag address      AA:BB:CC:DD:EE:FF
   button address   AA:BB:CC:DE:EF:00
   ```

3. Each packet is an Apple iBeacon (company ID `0x004C`) with UUID `5f848136-ed6f-12e1-91d8-0b73d5de6570`, major `0x0102`, minor `0x0304`.

Home Assistant's scanners and ESPHome proxies see that burst like any other advertisement, so this integration listens for it. There is no connection and no extra drain on the tag, because the tag sends the burst whether or not anyone is listening.

Two details make it dependable:

- **One event per double-tap.** All ~96 packets collapse into a single `double_press`. A new press is counted once 16 seconds have passed since the burst began, or after 12 seconds of silence — wide enough that multi-second scan gaps on Wi-Fi proxies never split one burst into two events.
- **Repeat presses are not lost.** Every burst is byte-for-byte identical, and Home Assistant's Bluetooth stack only notifies integrations when an advertisement *changes*. Left alone, it would report the first double-tap and stay silent for later ones. The integration therefore also reads the Bluetooth stack's advertisement history every two seconds, and clears the button address from that history once a burst ends, so the next double-tap is reported on its very first packet.

## Quick Start

### 1. Install

**HACS (recommended)**

[![Open your Home Assistant instance and open a repository inside the Home Assistant Community Store.](https://my.home-assistant.io/badges/hacs_repository.svg)](https://my.home-assistant.io/redirect/hacs_repository/?owner=ciaran-png&repository=ha-eufy-smarttrack-ble&category=integration)

1. Open **HACS** and search for **eufy SmartTrack BLE**, or click the button above. Open it, then **Download**.
2. Restart Home Assistant.

Once the integration is in the HACS default list, the search finds it. Until then, add it as a custom repository first: open **HACS → ⋮ → Custom repositories**, add `https://github.com/ciaran-png/ha-eufy-smarttrack-ble` with type **Integration**, then search for it as in step 1.

On Home Assistant 2026.11 and newer the built-in Marketplace takes the place of HACS. The button above opens this repository there too, or go to **Settings > Marketplace**, choose **Add from link** and paste the address above. Adding a repository this way needs the Marketplace to be connected to GitHub.

**Manual**

Copy `custom_components/eufy_smarttrack_ble` into your Home Assistant `config/custom_components/` folder and restart.

### 2. Add your tag

1. Open **Settings > Devices & services**. A tag Home Assistant can hear shows up under **Discovered** as "SmartTrack Link 0A1B". Choose **Add**, then **Submit**. That is all: no name, no address, no account.
2. If you have a dashboard you edited yourself, Home Assistant asks once whether to put the tag's card on it. Pick one, or **Not now**. The card is added at the end of that dashboard's first view that can hold cards, and nothing else on the dashboard is changed.
3. On the last screen, name the device (for example **Keys**) and pick its area. Entity ids follow the name.

**Not in Discovered?** Choose **Add integration > eufy SmartTrack BLE**. With one tag in range it goes straight to that tag; with several it lists them, closest first. With none it listens for up to a minute: keep the tag close to a Bluetooth adapter or proxy and **press its button twice quickly**. A new or reset tag also shows up for 3 minutes after a 2 second hold. If nothing is heard, choose **Listen again** or **Enter the tag's address**.

**Proxies that only listen.** Home Assistant says so before it starts. Where the tag is and its button work through them; **Find it** and the battery need an adapter or proxy that can connect. A paired tag only says its name when a scanner asks, so a listen-only setup finds it by the double press, or you type its address (a Bluetooth scanner app or an ESPHome proxy log shows it next to the name `T87B0_XXXX`). Finding a tag by its double press is built from the protocol notes and the test suite; it has not been tried on the real tag yet.

**Settings later.** How long **Find it** rings is the tag's **Ring Duration** setting, on its device page under Configuration.

### 3. Try it

Press **Find it** on the card, or **Ring Tag** on the device page. The tag usually starts chiming within a few seconds; with a weak signal it can take about half a minute. After five seconds Home Assistant sends the stop. If the tag chimes on for about a minute, see [The tag keeps ringing](#the-tag-keeps-ringing). Then double-press the tag's button and watch **Button** fire.

## Dashboard card

The integration brings its own card, **eufy tag**. Nothing to download. When you add a tag, the integration adds the card to **Settings > Dashboards > Resources** by itself (one entry, updated on each version, removed with the last tag). A tag that is only shown in Discovered, ignored or not finished in the setup dialog changes nothing there. If your resources are set in YAML, it loads the card another way instead.

If you chose a dashboard during setup, the card is already on it. To add it yourself, open a dashboard, choose **Edit**, then **Add card**. Pick any of the tag's sensors, then scroll the suggestions down to **eufy tag** under **Community**. Or choose **By card** and search for **eufy tag**. The only setting you need is the tag.

The card shows the room the tag was last heard in ("Bedroom, heard 2 min ago"), the battery word the tag reports (Full, Medium, Low or Critical, read about twice a day), the last double press, and **Find it**. While the tag rings, **Find it** turns into **Stop** with the seconds left. "Ringing" is Home Assistant's own record: it starts when the tag answers the ring command and ends when it answers the stop. The tag never reports whether it is ringing. With Ring Duration 0 the tag stops by itself, so the card shows it as ringing for about a minute, as long as a ring left alone lasted on the tag that was timed. With **Stops on Command** off it does the same and offers no **Stop**. If the tag does not answer, the card says so and never shows it as ringing. An out-of-range tag turns grey: "Last heard in Bedroom, 2:14 PM". In YAML:

```yaml
type: custom:eufy-tag-card
device: <device id>   # the visual editor fills this in
layout: full          # or compact
```

**Give each Bluetooth proxy and adapter a room** under Settings, Devices and services, so the card can say which room the tag is in. The **Nearest Scanner** sensor carries it as a `room` attribute.

**When to refresh.** A browser tab reads the card list once, the first time it shows a dashboard. If the tab showed a dashboard before the tag was set up, refresh it once. With resources set in YAML, a tab opened before the first tag was added needs one refresh. "Configuration error" where the card should be means the same: refresh.

**Heard times.** Home Assistant passes on an advert only when it changes, and an idle tag sends the same one over and over, so the integration reads the advert history every 30 seconds, and **Last Seen** is kept to the minute. "Heard just now" can therefore be up to a minute and a half old.

Limits: the card is added for you only to a dashboard you have edited yourself, and Google Cast gets the card only through dashboard resources (not tried here).

## Automation Examples

### Ring your keys from a dashboard button or a voice command

```yaml
script:
  find_my_keys:
    alias: "Find my keys"
    sequence:
      - action: button.press
        target:
          entity_id: button.keys_ring_tag
```

Or pick the ring length per call with the service:

```yaml
action: eufy_smarttrack_ble.ring
data:
  device_id: "{{ device_id('button.keys_ring_tag') }}"
  duration: 15
```

### Double-tap the tag to do anything

```yaml
automation:
  - alias: "Keys button: toggle the hallway light"
    triggers:
      - trigger: state
        entity_id: event.keys_button
        not_from: unavailable
        not_to: unavailable
    conditions:
      - condition: template
        value_template: "{{ trigger.to_state.attributes.event_type == 'double_press' }}"
    actions:
      - action: light.toggle
        target:
          entity_id: light.hallway
```

The two `unavailable` lines keep the automation from running when the integration is reloaded or updated.

### Double-tap the tag to find your phone

```yaml
automation:
  - alias: "Keys button: ring my phone"
    triggers:
      - trigger: state
        entity_id: event.keys_button
        not_from: unavailable
        not_to: unavailable
    actions:
      - action: notify.mobile_app_my_phone
        data:
          title: "Found you"
          message: "Your keys are looking for this phone."
          data:
            ttl: 0
            priority: high
            channel: alarm_stream
```

### Remind me if I leave without my keys

The tag counts as home for 15 minutes after it was last heard, so this checks 20 minutes after you left. Checked any sooner, the keys would look left behind every time.

```yaml
automation:
  - alias: "Left home without keys"
    triggers:
      - trigger: template
        value_template: >-
          {{ states('person.me') not in ['home', 'unknown', 'unavailable'] }}
        for: "00:20:00"
    conditions:
      - condition: state
        entity_id: device_tracker.keys
        state: "home"
    actions:
      - action: notify.mobile_app_my_phone
        data:
          message: >-
            Your keys are still at home, last heard near
            {{ states('sensor.keys_nearest_scanner') }}.
```

### Tell me when the coin cell needs replacing

```yaml
automation:
  - alias: "Keys tag battery low"
    triggers:
      - trigger: state
        entity_id: binary_sensor.keys_battery_low
        to: "on"
    actions:
      - action: notify.persistent_notification
        data:
          message: "The Keys tag battery is {{ states('sensor.keys_battery_level') }}. Time for a new CR2032."
```

## Coin-Cell Battery Stewardship

The tag runs on one CR2032, and this integration is built to leave it alone:

- **Listening costs the tag nothing.** Presence, signal strength, the nearest scanner and button events all come from advertisements the tag sends anyway.
- **Connections are short and rare.** Each one connects, does its job and disconnects, so the tag drops straight back to low-power advertising. The longest is a ring: it stays connected until its stop is sent, about 30 seconds, a few more if the tag does not answer. Ringing again during a ring starts that time over.
- **Battery is read lazily.** Once when the tag is first heard, then at most every 12 hours. A failed attempt backs off instead of retrying on every advertisement.
- **Ringing refreshes the battery for free.** Every ring start reads battery, firmware and TX power right after starting the chime on the connection it already has, which pushes the next scheduled read back.
- **State is restored from disk.** Restarting Home Assistant does not wake the tag.

What you can do:

- Keep **Ring Duration** short. The buzzer is by far the biggest drain.
- Do not put **Refresh Telemetry** or **Ring Tag** on a fast timer. Each press is a connection.
- Replace the cell when **Battery Low** turns on. At `critical` the buzzer may be too weak to hear.

## Good to Know

- **Verified on firmware `2.6.4`.** On firmware `2.6.4`, the `0x00E4` ring start and stop frames are the same static frames on every connection, and the tags tested acknowledge both without session negotiation (details in [the protocol notes](docs/protocol-spec.md)). The start frame rang every tag tested; the stop frame silenced one of two (see [The tag keeps ringing](#the-tag-keeps-ringing)). On this firmware, ringing therefore works from any Bluetooth central within radio range. If ringing behaves differently on another firmware, please open an issue with debug logs (see below).
- **A brand new tag works without the vendor app.** Pull the battery tab and it shows up by itself. Battery, room, Find it and the double press were checked on a tag that was never paired. The stop command may not work on such a tag: see [The tag keeps ringing](#the-tag-keeps-ringing).
- **The stop goes out on the ring's own connection.** It is sent when the Ring Duration is over, or at once when you press Stop. If that connection was lost, Home Assistant has to connect again first, which can take from a few seconds to a minute.
- **"Did not answer" can still mean a ring.** If the ring command went out and only the tag's answer was lost, the tag may be ringing. The automatic stop is sent anyway, unless Ring Duration is 0 or Stops on Command is off.
- **`home` means "within Bluetooth range of one of your scanners".** A tag heard through a wall by a single proxy can flicker; add a proxy or use the 15-minute window as your debounce.
- **Home Assistant's iBeacon Tracker may notice the button burst** and offer it as a separate beacon. It is the same double-tap; ignore that discovery.
- **Nothing on the tag is changed.** The integration does not pair, bind, rename or update it, so the tag keeps working with the vendor app.

## Troubleshooting

### The tag keeps ringing

A tag can answer the stop command and chime on. Home Assistant only knows that the tag accepted the stop, not whether it went quiet.

1. While the tag rings, press **Stop** once.
2. If it chimes on, turn off **Stops on Command** on the tag's device page, under Configuration. From then on no stop is sent to this tag. A ring lasts until the tag ends it, and the card shows it as ringing for about a minute.

A ring left alone lasted about a minute on both tags tested.

On releases up to 0.2.5, which do not have that switch, set **Ring Duration** to 0 and do not press Stop. That has the same effect.

Do not keep pressing Stop on such a tag: the stop command can start the chime again. This was heard on one of the two tags tested, both on firmware `2.6.4`. The tag that had been set up in the vendor app went quiet on the stop command. The one added to Home Assistant without the app acknowledged it and started to ring for about a minute. [Issue #1](https://github.com/ciaran-png/ha-eufy-smarttrack-ble/issues/1) describes a tag never linked to the app that does not stop either. That is a correlation in very few tags. It does not show that setting the tag up in the app is what makes the difference.

### Debug log

Enable debug logging when reporting a problem. It shows which receiver was used, how long connecting took, and when the ring and the stop were sent and acknowledged:

```yaml
logger:
  logs:
    custom_components.eufy_smarttrack_ble: debug
```

## Wire Protocol

Everything this integration knows about the tag is written down in [`docs/protocol-spec.md`](docs/protocol-spec.md): advertising behaviour and addressing, the GATT table, the `FF09` frame format with its XOR-8 checksum, and the ring and stop sequence. [`protocol.py`](custom_components/eufy_smarttrack_ble/protocol.py) implements it in plain Python with no Home Assistant imports, so it is easy to reuse.

## Development

```bash
pip install -r requirements_test.txt
pip install $(python scripts/ha_bluetooth_requirements.py)
pytest -v
python3 scripts/audit_no_secrets.py
```

That tests against Home Assistant 2026.10.4. For 2026.12.3, install `requirements_test_current.txt` instead of the first two lines, in a separate virtual environment.

The tests run a real Home Assistant core with its real Bluetooth manager against a scripted fake tag. Every address, name and payload in the suite is synthetic. `scripts/audit_no_secrets.py` fails the build if a real MAC address, device UUID, key, private IP address, home path, capture file or image metadata gets into the repository, and `scripts/generate_brand_assets.py` redraws the icon and logo. Before publishing a change, also run the audit with `--private-values` and a file, kept outside the repository, that lists your own addresses, serial numbers and names.

## License & Legal Notice

Released under the [MIT License](LICENSE).

- **Interoperability notice (17 U.S.C. § 1201(f)).** This is an independent implementation, written from observation of the author's own hardware, for the sole purpose of making user-owned tags interoperate with Home Assistant. It contains no vendor source code, firmware, account credentials or encryption keys.
- **Trademarks.** *eufy*, *eufy Security* and *SmartTrack* are trademarks of Anker Innovations Limited. *Apple*, *Find My*, *AirTag* and *iBeacon* are trademarks of Apple Inc. The *Bluetooth* word mark is a trademark of Bluetooth SIG, Inc. This project is a community integration and is not affiliated with, endorsed by or sponsored by any of them. The brand artwork in this repository is original and contains no vendor logos.
- **No warranty.** Provided as is. This is not a safety or anti-theft product.
