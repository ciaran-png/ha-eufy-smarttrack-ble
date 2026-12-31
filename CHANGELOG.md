# Changelog

## 0.3.2, 2026-12-31

- When Home Assistant can't write to its storage folder, a tag can still be reloaded, disabled and removed without a restart. Home Assistant 2027.1 raises this error; earlier releases only log it.
- README: the integration is in the store now, the search finds it.
- The tests also pass on the beta of Home Assistant 2027.1. Not run on a tag.

## 0.3.1, 2026-12-26

- Removing the last tag now also removes the card from the dashboard resources when another tag is ignored. The ignored tag kept it there before.
- README: the button examples no longer run when the integration is reloaded or updated, and the "left without my keys" example waits until the keys can count as away. Before, it reported the keys as left behind every time.
- README: how to add the repository in the Marketplace, on Home Assistant 2026.11 and newer.
- Stop: when the ring's connection was lost and the caller gives up on Stop while it connects again, for example an automation that is restarted, the ring still gets its automatic stop. Before, it was dropped and the tag rang to the end of its own cycle.

Checked with the test suite only, not on a tag.

## 0.3.0, 2026-12-25

- The ring keeps its connection open and the stop is sent on it, so a ring ends close to its Ring Duration. Before, the stop needed a second connection: a 5 second ring was measured at about 21 seconds. **Stop** uses the open connection too, at once. If the connection was lost or the stop gets no answer, Home Assistant connects again as before. Pressing **Find it** during a ring starts the time over.
- New setting **Stops on Command** on each tag, on by default. One of two tags tested acknowledged the stop command and started to chime because of it, and issue #1 describes a tag that does not stop either. Turn the setting off for such a tag: no stop is ever sent to it, Stop Ring says that it cannot be stopped, and the card shows it as ringing for about a minute with no Stop. Left alone, a ring lasted about a minute on both tags.
- Going back to 0.2.5 and up again turns Stops on Command back on, because 0.2.5 does not keep the setting. Turn it off again for a tag that needs it.
- A ring with no automatic stop is no longer shown as ringing until the next stop. The record ends after about a minute.
- The card and the texts say that the tag accepted the stop, not that it is silent. The tag does not report that.
- When a stop is to follow, Find it returns as soon as the tag has answered, and the battery is read after that on the same connection. With Ring Duration 0 or Stops on Command off it still returns after the battery read.
- A tag that is unloaded while Find it is still connecting is no longer rung afterwards.
- The debug log also covers what went well: which receiver, how long connecting took, ring or stop sent and acknowledged, connection kept, reused and closed.
- README and protocol notes: the stop command does not work on every tag. What was observed on two tags is written down.
- Checked on two real tags with a microphone, through a local adapter. On the tag that stops: a 5 second ring lasted 5 seconds, a 30 second ring 30, and Stop during a ring silenced it at once. On the other tag, with the setting off: one ring of about a minute and no stop sent. Not tried through a proxy. Lost connections were checked with the scripted tag of the test suite only.
- Find it: once the ring command has been sent, the tag gets its automatic stop after the ring duration even when its answer is lost or the caller stops waiting (Ring Duration 0 still means no automatic stop). Before, a tag that started ringing without its answer getting through was left to play its own cycle. Find it still reports that the tag did not answer, and the card still does not show it as ringing.
- Find it no longer reports "did not answer" when the tag answered the ring and only the battery read that follows ran out of time.
- The two points on Find it above were checked with the scripted tag of the test suite, not on a real tag.
- README: Find it usually starts the chime within a few seconds, and with a weak signal it can take about half a minute.

## 0.2.5, 2026-12-17

- Ignoring a tag on the Discovered card no longer adds the card to the dashboard resources. Home Assistant loads the integration for an ignored tag, so the card now waits until a tag is actually added.
- README: dropped a stale Home Assistant version note from the card limits.

## 0.2.4, 2026-12-17

Changed after review in the HACS store submission.

- The card is added to the dashboard resources only when you add a tag. Before, a tag shown in Discovered, or the Add integration dialog opening, already added it, so an ignored or unfinished setup left a resource behind. Removing the last tag still removes it.
- Reconfigure is removed. It only changed how long Find it rings, which is the tag's Ring Duration setting on its device page. Nothing else changes: existing tags keep their ring length.
- The README leads with finding the integration in HACS; adding it as a custom repository is the fallback.
- If an earlier version showed a tag in Discovered and you never added it, Settings > Dashboards > Resources may hold an entry for `/eufy_smarttrack_ble/frontend/eufy-tag-card.js` with no tag set up. It is safe to delete by hand; with no tag there is nothing the integration can run to clean it up.

## 0.2.3, 2026-12-17

Changed after review in the HACS store submission.

- Adding the card to a dashboard during setup now only ever appends it. If the dashboard already has this tag's card, nothing is added. Otherwise the card goes at the end of the dashboard's first view that can hold cards, and every card already there is left exactly as it was. Before, a card left behind by a removed tag was pointed at the new one, which changed a card the setup screen had not mentioned. The setup screen now says what happens.

## 0.2.2, 2026-12-17

- The button now works on a tag that was never in the eufy app. Such a tag sends its double press with a different ID, and it was ignored before.

## 0.2.1, 2026-12-17

- A new tag is now named with its short id (for example "SmartTrack Link 12AB") as soon as it shows up, so two tags can be told apart.
- Checked on a brand new tag that was never in the eufy app: pull the battery tab and it shows up by itself. Battery, room and Find it work with no pairing.

## 0.2.0, 2026-12-17

Setup is one click, a dashboard card comes with it, and the tag shows which room it is in.

### Setup
- One click from the Discovered card: **Add**, then **Submit**. No name field and no address.
- Add integration checks for Bluetooth first, explains proxies that only listen, goes straight to the one tag it hears, lists several closest first, or listens for up to a minute while you press the tag's button twice. Nothing heard offers listening again or typing the address.
- A listen-only proxy can find a paired tag by its double press (built from the protocol notes, not yet tried on the real tag).
- Optional "Add the card to a dashboard?" step, shared word for word with the Amazfit, DEWALT and ONE-KEY integrations. A dashboard hidden from the sidebar is offered only when no other one fits, and a card left behind by a removed tag is pointed at the new one instead of adding a second card.
- With only listen-only adapters and proxies, the done screen says Find it and the battery need one that can connect, instead of "Find it is ready".
- Reconfigure changes how long Find it rings.
- Find it keeps trying for up to a minute, so it can fall back to another receiver when the nearest one hears the tag but cannot connect. Before, it gave up after 25 seconds.
- Plain words on every screen and in every error; the protocol detail of a failed command goes to the debug log.

### Card
- New bundled card, **eufy tag** (`custom:eufy-tag-card`), in the same family as the DEWALT and ONE-KEY tag cards: room line, battery word, last double press, Find it that turns into Stop while the tag rings, honest away and error states, compact layout, a name that wraps instead of being cut on narrow cards, visual editor and a suggestion for any of the tag's entities.
- Loaded as a dashboard resource (YAML resource mode falls back to the extra module hook).

### Entities
- **Nearest Scanner** gains a `room` attribute: the area of the adapter or proxy that heard the tag last, updated when a proxy moves or a room is renamed.
- New diagnostic **Last Seen** sensor, kept to the minute.
- **Ring Tag** carries `ringing`, `ring_started`, `ring_ends` and `stop_failed`: Home Assistant's record of the last ring. The tag itself does not report whether it is ringing.
- Existing entity ids, unique ids, names and config entries are unchanged.

### Requirements
- The manifest now depends on `frontend`, `http` and `lovelace` to serve the card.

### What was checked
- On one real tag after the update: battery, room, the card, and Find it. With the old 25 second limit it was answered in 3 of 5 tries. With the new limit it was answered in 3 of 3, after 23 to 36 seconds, on a tag about -70 dBm from the nearest receivers.
- The setup screens were tested with a pretend tag in a private Home Assistant.
