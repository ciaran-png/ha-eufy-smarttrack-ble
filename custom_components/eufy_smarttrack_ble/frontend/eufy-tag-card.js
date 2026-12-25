// eufy tag card for Home Assistant. Plain ES module, no build step.
// Served by the eufy_smarttrack_ble integration; nothing to add by hand.

const DOMAIN = "eufy_smarttrack_ble";
const CARD = "eufy-tag-card";
// The tracker counts the tag as away after 15 minutes without hearing it.
const AWAY_SECONDS = 15 * 60;
const NOTE_SECONDS = 30;

// The tag reports one of four battery words, never a percent.
const BATTERY_WORDS = { full: "Full", medium: "Medium", low: "Low", critical: "Critical" };
const BATTERY_ICONS = {
  full: "mdi:battery-high",
  medium: "mdi:battery-50",
  low: "mdi:battery-low",
  critical: "mdi:battery-alert-variant-outline",
};

function deviceEntities(hass, deviceId) {
  const out = {};
  if (!hass || !deviceId) return out;
  for (const entry of Object.values(hass.entities || {})) {
    if (entry.device_id !== deviceId || entry.platform !== DOMAIN) continue;
    const id = entry.entity_id;
    const key = entry.translation_key || (id.startsWith("device_tracker.") ? "tracker" : null);
    if (key) out[key] = id;
  }
  return out;
}

function firstDevice(hass) {
  for (const entry of Object.values((hass && hass.entities) || {})) {
    if (entry.platform === DOMAIN && entry.device_id) return entry.device_id;
  }
  return "";
}

function ago(date, now) {
  const s = Math.max(0, Math.round((now - date) / 1000));
  // Last seen is kept to the minute, so under 90 s reads as just now.
  if (s < 90) return "just now";
  const m = Math.round(s / 60);
  if (m < 60) return `${m} min ago`;
  const h = Math.round(m / 60);
  if (h < 24) return `${h} h ago`;
  return `${Math.round(h / 24)} d ago`;
}

// Clock time, with the date when it was not today.
function when(date, hass) {
  const lang = (hass.locale && hass.locale.language) || undefined;
  const today = date.toDateString() === new Date().toDateString();
  try {
    return today
      ? date.toLocaleTimeString(lang, { hour: "numeric", minute: "2-digit" })
      : date.toLocaleString(lang, { month: "short", day: "numeric", hour: "numeric", minute: "2-digit" });
  } catch (_e) {
    return today ? date.toLocaleTimeString() : date.toLocaleString();
  }
}

function esc(text) {
  return String(text).replace(/[&<>"']/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" })[c]);
}

// Shared look with the DEWALT and ONE-KEY tag cards: same skeleton, spacing,
// type and chips. Only the accent and the data differ.
const STYLE = `
:host { display: block; }
ha-card {
  container-type: inline-size; box-sizing: border-box; height: 100%;
  padding: var(--ha-space-4, 16px);
  display: flex; flex-direction: column; gap: var(--ha-space-3, 12px);
  font-family: var(--ha-font-family-body, inherit);
  color: var(--primary-text-color);
}
.head { display: flex; align-items: center; gap: var(--ha-space-3, 12px); min-width: 0; }
.icon {
  flex: none; width: 40px; height: 40px; border-radius: 50%;
  display: grid; place-items: center;
  color: var(--tag-accent);
  background: color-mix(in srgb, var(--tag-accent) 16%, transparent);
  transition: color var(--ha-animation-duration-normal, 250ms), background var(--ha-animation-duration-normal, 250ms);
}
.away .icon { --tag-accent: var(--disabled-text-color, #9e9e9e); }
.titles { flex: 1; min-width: 0; display: flex; flex-direction: column; gap: 2px; }
.name {
  font-size: var(--ha-font-size-l, 16px); font-weight: var(--ha-font-weight-medium, 500); line-height: 1.3;
  white-space: nowrap; overflow: hidden; text-overflow: ellipsis;
}
.status {
  font-size: var(--ha-font-size-s, 12px); color: var(--secondary-text-color); line-height: 1.4;
  display: -webkit-box; -webkit-line-clamp: 2; -webkit-box-orient: vertical; overflow: hidden;
}
.status .room { color: var(--primary-text-color); font-weight: var(--ha-font-weight-medium, 500); }
.compact .status { -webkit-line-clamp: 1; }
.foot { display: flex; align-items: center; gap: var(--ha-space-2, 8px); min-width: 0; padding-left: 52px; }
.head > .chip { flex: none; }
.chips { flex: 1; min-width: 0; display: flex; flex-wrap: wrap; gap: 6px; }
.chip {
  display: inline-flex; align-items: center; gap: 4px; height: 28px; box-sizing: border-box;
  padding: 0 10px 0 8px; border-radius: 14px; border: 0; cursor: pointer; white-space: nowrap;
  font-family: inherit; font-size: var(--ha-font-size-s, 12px); font-weight: var(--ha-font-weight-medium, 500);
  font-variant-numeric: tabular-nums;
  color: var(--primary-text-color);
  background: color-mix(in srgb, var(--primary-text-color) 6%, transparent);
}
.chip ha-icon { --mdc-icon-size: 16px; color: var(--secondary-text-color); }
.chip.warn { background: color-mix(in srgb, var(--warning-color, #ffa600) 18%, transparent); }
.chip.warn ha-icon { color: var(--warning-color, #ffa600); }
.chip.bad { color: var(--error-color, #db4437); background: color-mix(in srgb, var(--error-color, #db4437) 14%, transparent); }
.chip.bad ha-icon { color: inherit; }
.chip.live { background: color-mix(in srgb, var(--tag-accent) 16%, transparent); }
.chip.live ha-icon { color: var(--tag-accent); }
.find {
  flex: none; display: inline-flex; align-items: center; justify-content: center; gap: 6px;
  height: 44px; width: 44px; box-sizing: border-box; padding: 0;
  border-radius: 22px; border: 0; cursor: pointer; font-family: inherit;
  font-size: var(--ha-font-size-m, 14px); font-weight: var(--ha-font-weight-medium, 500);
  color: var(--tag-accent); background: color-mix(in srgb, var(--tag-accent) 16%, transparent);
  transition: background var(--ha-animation-duration-fast, 150ms);
}
.find.stop { color: var(--text-primary-color, #fff); background: var(--tag-accent); }
.find .label { display: none; }
.find:hover:not([disabled]) { background: color-mix(in srgb, var(--tag-accent) 24%, transparent); }
.find.stop:hover:not([disabled]) { background: color-mix(in srgb, var(--tag-accent) 85%, var(--primary-text-color)); }
.find[disabled] { cursor: default; opacity: .55; }
.find ha-icon { --mdc-icon-size: 20px; }
button:focus-visible { outline: 2px solid var(--primary-color); outline-offset: 2px; }
.note {
  display: flex; align-items: flex-start; gap: 8px;
  font-size: var(--ha-font-size-s, 12px); line-height: 1.45; color: var(--secondary-text-color);
  padding: 8px 12px; border-radius: 8px;
  background: color-mix(in srgb, var(--primary-text-color) 5%, transparent);
}
.note ha-icon { --mdc-icon-size: 16px; flex: none; margin-top: 1px; }
.note.ring { color: var(--primary-text-color); background: color-mix(in srgb, var(--tag-accent) 12%, transparent); }
.note.ring ha-icon { color: var(--tag-accent); }
.note.error { color: var(--primary-text-color); background: color-mix(in srgb, var(--error-color, #db4437) 12%, transparent); }
.note.error ha-icon { color: var(--error-color, #db4437); }
.empty { font-size: var(--ha-font-size-m, 14px); color: var(--secondary-text-color); }
@media (prefers-reduced-motion: no-preference) {
  .chip.live ha-icon, .ringing .icon ha-icon { animation: tag-pulse 1.2s ease-in-out infinite; }
}
@keyframes tag-pulse { 50% { opacity: .35; } }
@container (min-width: 420px) {
  .head .find { width: auto; padding: 0 16px 0 12px; }
  .head .find .label { display: inline; }
}
@container (max-width: 300px) {
  .head > .chip { display: none; }
}
@container (max-width: 260px) {
  .icon { display: none; }
  .foot { padding-left: 0; }
  /* "SmartTrack Link 0004": the short id at the end is what tells tags apart,
     so a narrow card wraps the name onto two lines instead of cutting it. */
  .name { white-space: normal; overflow-wrap: anywhere; display: -webkit-box; -webkit-line-clamp: 2; -webkit-box-orient: vertical; }
}
`;

// "near hci0" or a MAC means nothing to people: a local adapter is Home Assistant itself.
function receiverLabel(raw) {
  const text = String(raw || "").replace(/\s*\((?:[0-9A-F]{2}[:-]){5}[0-9A-F]{2}\)\s*$/i, "").trim();
  if (!text || /^hci\d+$/i.test(text) || /^(?:[0-9A-F]{2}[:-]){5}[0-9A-F]{2}$/i.test(text) || /^(core ?bluetooth|bluetooth (adapter|scanner))$/i.test(text)) {
    return "Home Assistant";
  }
  return text;
}

// One status line, same words on every tag card. Returns escaped HTML.
function whereHtml({ away, room, receiver, heard, since }) {
  const r = room ? `<span class="room">${esc(room)}</span>` : "";
  if (away) {
    if (room) return since ? `Last heard in ${r}, ${esc(since)}` : `Last heard in ${r}`;
    return since ? `Out of range since ${esc(since)}` : "Out of range";
  }
  if (room) return `${r}, heard ${esc(heard)}`;
  const h = `Heard ${esc(heard)}`;
  return receiver ? `${h}, near ${esc(receiverLabel(receiver))}` : h;
}

class EufyTagCard extends HTMLElement {
  static getConfigForm() {
    return {
      schema: [
        { name: "device", required: true, selector: { device: { filter: { integration: DOMAIN } } } },
        { name: "name", selector: { text: {} } },
        {
          name: "layout",
          selector: { select: { mode: "dropdown", options: [{ value: "full", label: "Full" }, { value: "compact", label: "Compact" }] } },
        },
      ],
      computeLabel: (s) => ({ device: "Tag", name: "Name", layout: "Layout" })[s.name],
      computeHelper: (s) =>
        s.name === "name"
          ? "Leave empty to use the tag's name."
          : s.name === "layout"
            ? "Compact shows the name, where it is and Find it."
            : undefined,
      assertConfig: (config) => {
        if (!config.device) throw new Error("Pick a tag.");
      },
    };
  }

  static getStubConfig(hass) {
    return { device: firstDevice(hass), layout: "full" };
  }

  setConfig(config) {
    if (!config || !config.device) throw new Error("Pick a tag in the card settings.");
    this._config = { layout: "full", ...config };
    this._note = "";
    this._render();
  }

  set hass(hass) {
    this._hass = hass;
    this._render();
  }

  connectedCallback() {
    // "heard 2 min ago" and the ring end move with the clock, not only with state.
    if (!this._tick) this._tick = setInterval(() => this._render(), 5000);
  }

  disconnectedCallback() {
    clearInterval(this._tick);
    this._tick = undefined;
  }

  getCardSize() {
    return this._config && this._config.layout === "compact" ? 1 : 2;
  }

  getGridOptions() {
    return { columns: 12, min_columns: 6 };
  }

  _state(id) {
    return id && this._hass ? this._hass.states[id] : undefined;
  }

  _moreInfo(entityId) {
    if (!entityId) return;
    this.dispatchEvent(new CustomEvent("hass-more-info", { detail: { entityId }, bubbles: true, composed: true }));
  }

  async _press(id, kind) {
    if (this._busy) return;
    this._busy = kind;
    this._note = "";
    this._error = false;
    this._render();
    try {
      // No toast: the result shows on the card. The call only returns once
      // the tag answered; no answer comes back as an error.
      await this._hass.callService("button", "press", { entity_id: id }, undefined, false);
      if (kind === "stop") {
        this._note = "The tag accepted the stop.";
        this._noteAt = Date.now();
      }
    } catch (err) {
      this._note = (err && err.message) || "The tag did not answer. Move it closer and try again.";
      this._error = true;
      this._noteAt = Date.now();
    }
    this._busy = undefined;
    this._render();
  }

  _render() {
    if (!this._config || !this._hass) return;
    if (!this.shadowRoot) {
      this.attachShadow({ mode: "open" });
      this.shadowRoot.addEventListener("click", (ev) => {
        const target = ev.target.closest("[data-more], [data-ring], [data-stop]");
        if (!target) return;
        if (target.dataset.ring) this._press(target.dataset.ring, "ring");
        else if (target.dataset.stop) this._press(target.dataset.stop, "stop");
        else this._moreInfo(target.dataset.more);
      });
    }
    const hass = this._hass;
    const ents = deviceEntities(hass, this._config.device);
    const device = (hass.devices || {})[this._config.device];
    const name = this._config.name || (device && (device.name_by_user || device.name)) || "eufy tag";
    const compact = this._config.layout === "compact";
    const now = Date.now();
    if (this._note && this._noteAt && now - this._noteAt > NOTE_SECONDS * 1000) {
      this._note = "";
      this._error = false;
    }

    const live = (s) => s && s.state !== "unavailable" && s.state !== "unknown";
    const seenState = this._state(ents.last_seen);
    const nearState = this._state(ents.nearest_scanner);
    const trackerState = this._state(ents.tracker);
    const levelState = this._state(ents.battery_level);
    const pressState = this._state(ents.last_button_press);
    const ringState = this._state(ents.ring);
    const stopId = ents.stop_ring;

    const seen = live(seenState) ? new Date(seenState.state) : null;
    const room = nearState && nearState.attributes ? nearState.attributes.room : undefined;
    let mode = "live";
    let status = "";
    if (!Object.keys(ents).length) {
      mode = "empty";
    } else {
      const away = trackerState
        ? trackerState.state === "not_home"
        : !seen || (now - seen) / 1000 > AWAY_SECONDS;
      if (away) {
        mode = "away";
        status = seen
          ? whereHtml({ away: true, room, since: when(seen, hass) })
          : "Not heard yet. Bring it close to a Bluetooth adapter or proxy.";
      } else {
        status = whereHtml({
          room,
          receiver: live(nearState) ? nearState.state : null,
          heard: seen ? ago(seen, now) : "just now",
        });
      }
    }
    const statusText = status.replace(/<[^>]*>/g, "");

    // Home Assistant's record of the last ring it sent. The tag itself never
    // says whether it is ringing. A ring with no automatic stop has no known
    // end; the record then lasts about a minute.
    const ra = (ringState && ringState.attributes) || {};
    const ends = ra.ring_ends ? new Date(ra.ring_ends) : null;
    let ring = null;
    if (ra.stop_failed) ring = "stop_failed";
    else if (ra.ringing && ends) ring = ends > now ? "timed" : "stopping";
    else if (ra.ringing) ring = "open";
    const canStop = ra.stops_on_command !== false;

    let body;
    if (mode === "empty") {
      body = `<div class="empty">This tag has no sensors yet. Keep it near a Bluetooth adapter or proxy for a minute.</div>`;
    } else {
      const level = live(levelState) ? levelState.state : null;
      let batteryChip = "";
      if (level && BATTERY_WORDS[level]) {
        const cls = level === "critical" ? "bad" : level === "low" ? "warn" : "";
        const checked = levelState.last_updated ? `, checked ${ago(new Date(levelState.last_updated), now)}` : "";
        batteryChip = `<button class="chip ${cls}" data-more="${esc(ents.battery_level)}" aria-label="Battery ${esc(BATTERY_WORDS[level].toLowerCase())}${esc(checked)}"><ha-icon icon="${BATTERY_ICONS[level]}"></ha-icon>${esc(BATTERY_WORDS[level])}</button>`;
      }

      const chips = [];
      if (live(pressState)) {
        const pressed = new Date(pressState.state);
        const fresh = now - pressed < 20000;
        const text = `Double press ${fresh ? "just now" : when(pressed, hass)}`;
        chips.push(`<button class="chip${fresh ? " live" : ""}" data-more="${esc(ents.last_button_press)}" aria-label="Button pressed twice ${esc(fresh ? "just now" : when(pressed, hass))}"><ha-icon icon="mdi:gesture-double-tap"></ha-icon>${esc(text)}</button>`);
      }

      let action = "";
      let ringNote = "";
      const showStop = ring && stopId && canStop;
      if (showStop) {
        const off = this._busy === "stop";
        action = `<button class="find stop" data-stop="${esc(stopId)}" ${off ? "disabled" : ""} aria-label="Stop the ring"><ha-icon icon="${off ? "mdi:loading" : "mdi:bell-off-outline"}"></ha-icon><span class="label">Stop</span></button>`;
        if (ring === "timed") {
          const left = Math.max(1, Math.ceil((ends - now) / 1000));
          ringNote = `Ringing. The stop is sent in ${left} s.`;
        } else if (ring === "stopping") ringNote = "Sending the stop.";
        else if (ring === "open") ringNote = "Ringing for about a minute, unless you press Stop.";
      } else if (ents.ring) {
        const off = !!this._busy || mode === "away";
        const label = this._busy === "ring" ? "Connecting" : "Find it";
        action = `<button class="find" data-ring="${esc(ents.ring)}" ${off ? "disabled" : ""} aria-label="${mode === "away" ? "Find it is off while the tag is out of range" : "Find it: make the tag ring"}"><ha-icon icon="${this._busy === "ring" ? "mdi:loading" : "mdi:bell-ring-outline"}"></ha-icon><span class="label">${label}</span></button>`;
        if (ring) ringNote = "Ringing. It should end by itself after about a minute. This tag cannot be stopped from here.";
      }
      if (this._busy === "ring") ringNote = "Connecting to the tag. This can take a few seconds.";

      let note = "";
      if (ring === "stop_failed") {
        note = `<div class="note error" role="status" aria-live="polite"><ha-icon icon="mdi:alert-circle-outline"></ha-icon><span>The ring could not be stopped. The tag may still be ringing. Press Stop to try again.</span></div>`;
      } else if (this._note && (this._error || !ring)) {
        note = `<div class="note${this._error ? " error" : ""}" role="status" aria-live="polite"><ha-icon icon="${this._error ? "mdi:alert-circle-outline" : "mdi:information-outline"}"></ha-icon><span>${esc(this._note)}</span></div>`;
      } else if (ringNote) {
        note = `<div class="note ring" role="status" aria-live="polite"><ha-icon icon="mdi:bell-ring-outline"></ha-icon><span>${esc(ringNote)}</span></div>`;
      }

      const foot = !compact && chips.length ? `<div class="foot"><div class="chips">${chips.join("")}</div></div>` : "";
      body = `
        <div class="head">
          <div class="icon" aria-hidden="true"><ha-icon icon="${mode === "away" ? "mdi:tag-off-outline" : ring && ring !== "stop_failed" ? "mdi:bell-ring" : "mdi:tag-outline"}"></ha-icon></div>
          <div class="titles">
            <div class="name" title="${esc(name)}">${esc(name)}</div>
            <div class="status" role="status" aria-label="${esc(name)}: ${esc(statusText)}">${status}</div>
          </div>
          ${compact ? "" : batteryChip}${action}
        </div>
        ${foot}
        ${note}`;
    }
    const cls = `${mode}${compact ? " compact" : ""}${ring && ring !== "stop_failed" ? " ringing" : ""}`;
    const html = `<style>${STYLE}</style><ha-card class="${cls}" style="--tag-accent: var(--info-color, #039be5)">${body}</ha-card>`;
    // Home Assistant sends hass on every state change in the house. Only
    // rebuild when this card's content changed, so focus and taps survive.
    if (html === this._html) return;
    const focused = this.shadowRoot.activeElement;
    const refocus = focused && (focused.dataset.ring || focused.dataset.stop) ? "find" : null;
    this._html = html;
    this.shadowRoot.innerHTML = html;
    if (refocus) {
      const next = this.shadowRoot.querySelector(".find");
      if (next) next.focus();
    }
  }
}

if (!customElements.get(CARD)) customElements.define(CARD, EufyTagCard);

window.customCards = window.customCards || [];
if (!window.customCards.some((c) => c.type === CARD)) {
  window.customCards.push({
    type: CARD,
    name: "eufy tag",
    description: "Where a eufy SmartTrack Link was last heard, its battery, its button, and Find it.",
    preview: true,
    documentationURL: "https://github.com/ciaran-png/ha-eufy-smarttrack-ble",
    getEntitySuggestion: (hass, entityId) => {
      const entry = hass && hass.entities ? hass.entities[entityId] : undefined;
      if (!entry || entry.platform !== DOMAIN || !entry.device_id) return null;
      return { config: { type: `custom:${CARD}`, device: entry.device_id } };
    },
  });
}
