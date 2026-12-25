# eufy Security SmartTrack Link (`T87B0`) — BLE Wire Protocol Specification

## 1. Hardware & Radio Overview
- **Model:** eufy Security SmartTrack Link (`T87B0` / 2-Pack SKU `E87B0011-4`, FCC ID `2AOKB-T87B0`)
- **SoC:** Nordic Semiconductor `nRF52833-QIAA` (ARM Cortex-M4F, 512 KB Flash, 128 KB RAM, Bluetooth 5.3 LE) on PCB `T87B0A-MAIN-V0.3`
- **Power:** Replaceable `CR2032` 3 V lithium coin cell
- **Transducers & I/O:** Rear piezo alarm disc, front mechanical dome push-button (`S1`), internal PCB trace antenna (`2402–2480 MHz`, `+4 dBm` TX power)

---

## 2. BLE Advertising Behavior & Addressing

### 2.1 Primary BLE Address (`ADDR_BASE`)
The tag advertises as a connectable BLE peripheral using a Random Static MAC. The first three bytes differ from tag to tag, so do not match on them. Below it is written `AA:BB:CC:XX:YY:ZZ`:
- **Unpaired / Fast Pairing Window (3 minutes after 2-second button press):**
  - `ADV_IND` carries Apple Find My Service Data (`0xFD44`, `0000fd44-0000-1000-8000-00805f9b34fb`), 21 bytes (`38 15 cc 15 13 3b ed b7 01 00 ...`).
  - `SCAN_RSP` carries Complete Local Name (`0x09`): `T87B0_<XXXX>` (last 4 hex digits of the internal Anker MAC `90:BF:D9:..:..:..`) and TX Power Level (`0x0A`): `0x04` (`+4 dBm`).
- **Out of the box (measured Thu 12/17/2026 on a never-paired tag, software radio on channel 37):**
  - Pulling the battery tab is enough. The tag starts sending the same pairing-window `ADV_IND` at once, about every `35 ms`, with no button press and no vendor app.
  - The first `ADV_IND` has no name. Its `SCAN_RSP` (`T87B0_<XXXX>`, TX Power `+4 dBm`) follows within milliseconds when a scanner asks.
  - Battery, TX power and ring (`0x00E4`) work without any pairing or bind: two rings were answered in `4.0 s` and `2.5 s`. The stop frame does not silence every tag (see section 5).
- **Paired Idle Mode (ultra-low-power coin-cell duty cycle):**
  - `ADV_IND` every `~2.0–6.0 s` (`connectable = True`, empty primary AD payload to conserve `CR2032` power); `SCAN_RSP` responds to active scans with `T87B0_<XXXX>`.

### 2.2 Passive Physical Button Double-Tap ("Find Phone" Burst — Zero GATT Connection Needed!)
When the user **double-taps** the front physical button (seen on a paired tag and on a never-paired one):
1. The `nRF52833` spins up a **15.0-second high-rate (`~150 ms`, ~96 packets) secondary BLE advertising set** on a derived Random Static MAC where each of the lower 3 address bytes is incremented by `+1`:
   - `ADDR_BUTTON = AA:BB:CC:((XX + 1) & 0xFF):((YY + 1) & 0xFF):((ZZ + 1) & 0xFF)`
2. The advertisement payload is an **Apple iBeacon (`Company ID 0x004C`, Type `0x02`, Length `0x15`)**:
   ```text
   02 01 06 1a ff 4c 00 02 15
   5f 84 81 36 ed 6f 12 e1 91 d8 0b 73 d5 de 65 70   # UUID: 5f848136-ed6f-12e1-91d8-0b73d5de6570
   01 02                                              # Major: 0x0102 (258)
   03 04                                              # Minor: 0x0304 (772)
   c4                                                 # Measured Power @ 1m: -60 dBm (int8)
   ```
   The UUID is not the same on every tag. The one above was read on a tag set up in the vendor app; a never-paired tag sent another UUID with the same major, minor and power (Thu 12/17/2026). Match on the button address and the rest of the payload, not on the UUID. Whether the UUID is per tag or changes with pairing is unknown.
3. **For Home Assistant:** Linux `BlueZ` and ESPHome BLE proxies pass `0x004C` iBeacons through, so a passive scanner can detect the double-tap without a GATT connection.

---

## 3. GATT Service & Characteristic Table (`MTU = 247`)

| Service UUID | Characteristic UUID | Handle | Properties | Description |
|---|---|---|---|---|
| `6e400001-b5a3-f393-e0a9-e50e24dcca9e` | `6e400002-b5a3-f393-e0a9-e50e24dcca9e` | `0x0010` (`CCCD 0x0011`) | `read`, `write`, `write-without-response`, `indicate` | **eufy `FF09` Command & Indication Pipe** (bidirectional) |
| `87290102-3c51-43b1-a1a9-11b9dc38478b` | `6aa50001-6352-4d57-a7b4-003a416fbb0b` | `0x0013` | `read` | Product Data (`8 B`: `3815cc15133bedb7`) |
| `87290102-3c51-43b1-a1a9-11b9dc38478b` | `6aa50002-6352-4d57-a7b4-003a416fbb0b` | `0x0015` | `read` | Manufacturer (`64 B` NUL-padded ASCII): `"Anker Innovations Limited"` |
| `87290102-3c51-43b1-a1a9-11b9dc38478b` | `6aa50003-6352-4d57-a7b4-003a416fbb0b` | `0x0017` | `read` | Model Name (`64 B` NUL-padded ASCII): `"eufy Security Smart Finder"` |
| `87290102-3c51-43b1-a1a9-11b9dc38478b` | `6aa50007-6352-4d57-a7b4-003a416fbb0b` | `0x001d` | `read` | Firmware Version (`4 B`: `04 06 02 00` -> `2.6.4`) |
| `87290102-3c51-43b1-a1a9-11b9dc38478b` | `6aa5000a-6352-4d57-a7b4-003a416fbb0b` | `0x0021` | `read` | **Unauthenticated Battery State (`1 B`):** `0x00` = Full (`100%`), `0x01` = Medium (`60%`), `0x02` = Low (`25%`), `0x03` = Critical (`5%`) |
| `87290102-3c51-43b1-a1a9-11b9dc38478b` | `6aa50009-6352-4d57-a7b4-003a416fbb0b` | `0x0023` | `read` | Battery Type (`1 B`: `0x01` = Replaceable `CR2032`) |
| `00001804-0000-1000-8000-00805f9b34fb` | `00002a07-0000-1000-8000-00805f9b34fb` | `0x0030` | `read` | TX Power Level (`1 B`: `0x04` = `+4 dBm`) |

> **Watchdog Note:** Never issue a GATT `Read` on `6e400002-b5a3-f393-e0a9-e50e24dcca9e` (`0x0010`); it is an indication/write pipe and an idle unauthenticated peer is disconnected after ~5 seconds if `0x0001` (`CONNECT`) is not written. All `6aa50001..6aa5000a` reads succeed immediately without authentication.

---

## 4. `FF09` Frame Format (on `6e400002-b5a3-f393-e0a9-e50e24dcca9e`)

All commands (`Write Without Response`, ATT opcode `0x52`) and responses (`Handle Value Indication`, ATT opcode `0x1D`) use Anker/eufy's `FF09` packet envelope:

```text
Offset  Size  Field       Description
------  ----  ----------  ----------------------------------------------------------------
0       2 B   magic       0xFF 0x09
2       2 B   length      Total frame length in bytes, uint16 little-endian (including magic & checksum)
4       3 B   pattern     0x03 0x00 0x01 (family=0x03, composer=0x00, channel=0x01)
7       2 B   cmd         uint16 big-endian command ID (requests: 0x00XX; replies set 0x0800 -> 0x08XX)
9       N B   payload     Plaintext TLV (for 0x0001 / 0x0003) or 16B-aligned AES ciphertext
9 + N   1 B   xor_crc     XOR-8 over all preceding bytes (bytes[0 .. 8+N])
```

---

## 5. Verified Zero-Key Standalone Buzzer Ring & Stop Sequence

Hardware testing confirmed that **no account, no serial number, no cloud token, and no `0x0022` session key exchange are required** to ring the piezo alarm over BLE. The stop frame is accepted the same way, but it does not silence every tag (see step 4 and the observation below):

1. **Enable Indications** on `6e400002-b5a3-f393-e0a9-e50e24dcca9e` (`CCCD = 0x0200`).
2. **Send `0x0001` (`CONNECT` handshake with current Unix timestamp in TLV `A1 04 <u32_le> A2 00`):**
   - TX (`18 B`): `ff 09 12 00 03 00 01 00 01 a1 04 <ts_u32_le> a2 00 <xor8>`
   - RX (`14 B`, `0x0801`): `ff 09 0e 00 03 00 01 08 01 00 a1 01 00 53`
3. **Send `0x00E4` — Buzzer Ring START (`26 B` static frame):**
   - TX (`26 B`): `ff 09 1a 00 03 00 01 00 e4 5b 41 ec 05 7e d6 31 96 b7 cf ae be 3c 22 ec a2 ce`
   - RX (`26 B`, `0x08E4`): `ff 09 1a 00 03 00 01 08 e4 58 9c ad cd e8 26 62 23 e9 ea d5 ff 1f 26 ba 42 c1`
   - *Effect:* Tag piezo buzzer immediately plays its multi-tone chime melody.
4. **Send `0x00E4` — Buzzer Ring STOP (`26 B` static frame):**
   - TX (`26 B`): `ff 09 1a 00 03 00 01 00 e4 7b 1f 4d 8b b6 44 6e 22 a2 3f 8e d0 fd 92 79 d6 15`
   - RX (`26 B`, `0x08E4`): `ff 09 1a 00 03 00 01 08 e4 58 9c ad cd e8 26 62 23 e9 ea d5 ff 1f 26 ba 42 c1`
   - *Effect:* depends on the tag. On one tag the buzzer stops; on another the same acknowledged frame starts the chime. The reply does not tell the two apart.
5. **Disconnect GATT cleanly** so the tag returns to ultra-low-power passive advertising.

### Ring Length and the Stop Frame on Two Tags (measured Fri 12/25/2026, firmware `2.6.4`, with a microphone)

| | Tag A | Tag B |
|---|---|---|
| History | Set up in the vendor app | Added to Home Assistant without the vendor app, per the owner's notes |
| Ring with no stop | About `60 s`, then ends by itself | About `60 s`, then ends by itself |
| Stop frame | Acknowledged, the buzzer goes silent | Acknowledged, the chime starts: after `46 s` of silence one stop frame made it ring for about a minute |

A user reports a third tag, never linked to the app, that also rings on after the stop (issue #1). Two tags and one report are a correlation. They do not show that the set-up in the vendor app is the cause.

What follows for a client:
- The acknowledgement (`0x08E4`) means that the tag accepted the frame, not that it is silent. The start and stop acknowledgements are byte for byte the same.
- Connecting for the stop alone took `13 s` to `61 s` in these tests, so a ring meant to last `5 s` sounded for about `21 s`. Keep the connection of the ring open and send the stop on it, without a second `CONNECT`. How long a tag keeps such an idle connection after `CONNECT` has not been measured.

### Why the Static `0x00E4` Payloads Are Model-Wide on Firmware `2.6.4`
In USB HCI packet captures of initial pairing vs. subsequent reconnections:
- Frame `0x0029` (`GET_DEVICE_INFO`), sent **before** the phone knows the tag's serial number or internal MAC and **before** `0x0022` (`GET_AES_KEY`), carries the exact same 16-byte ciphertext (`76 97 d5 aa bd ee 31 4e 72 a2 07 41 af 97 4e ee`) and receives the exact same 64-byte encrypted response both before `0x0022` (Connection #1) and after `0x0022` (Connection #2).
- `0x00EB` (enable Find Phone) and `0x00E4` (Ring Start) carry the exact same 16-byte ciphertext block (`5b 41 ec 05 7e d6 31 96 b7 cf ae be 3c 22 ec a2`), and the tag accepts `0x0001` + `0x00E4` standalone without `0x0022` ever being sent.
- These observations are consistent with `0x0022` not installing a per-connection or per-device cipher key on `T87B0` FW `2.6.4`: the same static frames are acknowledged on every connection and by the tags tested, as a model-wide static cipher key would allow. Limitation: on this firmware the ring start and stop frames are accepted from any Bluetooth central in radio range, without pairing.

### Additional Captured `FF09` Opcodes (for completeness)
| Request `cmd` | Reply `cmd` | Request Size | Reply Size | Role |
|---|---|---|---|---|
| `0x0001` | `0x0801` | `18 B` (clear TLV) | `14 B` (`00 a1 01 00`) | Open BLE link (`A1` = 4B LE Unix time, `A2` = empty client ID) |
| `0x0003` | `0x0803` | `22 B` (clear TLV) | `18 B` (`00 a1 01 02 a2 02 f7 00`) | Capability query (`A1=0x02` legacy AES, `A2=247` MTU) |
| `0x0029` | `0x0829` | `26 B` (`16 B` enc) | `74 B` (`64 B` enc) | `GET_DEVICE_INFO` (returns serial, internal `90:BF:D9` MAC, FW) |
| `0x0022` | `0x0822` | `26 B` (`16 B` enc) | `42 B` (`32 B` enc) | `GET_AES_KEY` (timestamped clock sync) |
| `0x0023` | `0x0823` | `42 B` (`32 B` enc) | `26 B` (`16 B` enc) | `BIND_USER` (initial pairing bind) |
| `0x00EA` | `0x08EA` | `26 B` (`16 B` enc) | `58 B` (`48 B` enc) | Read tracker settings / status block |
| `0x00EB` | `0x08EB` | `26 B` (`16 B` enc) | `10 B` (empty ACK) | Enable/sync `"Find Phone"` button state (`5b41ec...` = enabled) |
| `0x00E4` | `0x08E4` | `26 B` (`16 B` enc) | `26 B` (`16 B` enc) | **Ring Piezo Buzzer** (`5b41ec...` = Start, `7b1f4d...` = Stop) |
| `0x00E9` | `0x08E9` | `42 B` (`32 B` enc) | `26 B` (`16 B` enc) | `"Find Phone"` double-tap acknowledgment from phone |
