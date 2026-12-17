# Changelog

## Unreleased

### Setup
- One click from the Discovered card: **Add**, then **Submit**. No name field and no address.
- Add integration checks for Bluetooth first, explains proxies that only listen, goes straight to the one tag it hears, lists several closest first, or listens for up to a minute while you press the tag's button twice. Nothing heard offers listening again or typing the address.
- A listen-only proxy can find a paired tag by its double press (built from the protocol notes, not yet tried on the real tag).
- Optional "Add the card to a dashboard?" step, shared word for word with the DEWALT and Amazfit integrations.
- Reconfigure changes how long Find it rings.
- Plain words on every screen and in every error; the protocol detail of a failed command goes to the debug log.

### Card
- New bundled card, **eufy tag** (`custom:eufy-tag-card`), in the same family as the DEWALT and ONE-KEY tag cards: room line, battery word, last double press, Find it that turns into Stop while the tag rings, honest away and error states, compact layout, visual editor and a suggestion for any of the tag's entities.
- Loaded as a dashboard resource (YAML resource mode falls back to the extra module hook).

### Entities
- **Nearest Scanner** gains a `room` attribute: the area of the adapter or proxy that heard the tag last, updated when a proxy moves or a room is renamed.
- New diagnostic **Last Seen** sensor, kept to the minute.
- **Ring Tag** carries `ringing`, `ring_started`, `ring_ends` and `stop_failed`: Home Assistant's record of the last ring. The tag itself does not report whether it is ringing.
- Existing entity ids, unique ids, names and config entries are unchanged.

### Requirements
- The manifest now depends on `frontend`, `http` and `lovelace` to serve the card.
