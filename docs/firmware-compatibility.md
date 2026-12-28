# Firmware 2.8 and beyond

Part of the meshprovision docs — see the [README](../README.md).

Firmware 2.8 ([release notes](https://github.com/meshtastic/firmware/releases/tag/v2.8.0.47db0e3))
makes several changes worth tracking here. This is a living record of
what's known, what's already fixed, and what's deliberately not guessed
at. It also records what differs between the 2.6, 2.7 and 2.8 versions a
node may run: the modem presets, frequency plans and power limits by
version, when a `lora` write reboots the node, and the late rebroadcasts
of 64-bit Linux nodes before 2.7.13.

**The `meshtastic` library is pinned to a commit, not a release.** The
newest PyPI release when this was checked (2026-12-13), 2.7.11, has no
firmware 2.8 protobuf fields, so `pyproject.toml` pins `meshtastic` to
commit `c02cc55` (2026-12-10) of `meshtastic/python`'s unreleased
`master` branch (protobufs v2.8.3). That commit carries the 2.8 schema:
`security.packet_signature_policy` (XEdDSA packet signing, a template
field), the `TINY_FAST`/`TINY_SLOW`/`MEDIUM_TURBO` modem presets and the
new amateur-band regions. The v2.8.1 schema added four hardware models
(`T_CONNECT_PRO`, `AXIOMETA_GENESIS_MINI`, `MAKERFABS_NOMAD_TERMINAL`,
`THINKNODE_MX`); v2.8.3 adds `NODARA` (151), `HELTEC_MESH_POCKET_V2`
(152) and `VIRTUAL_NODE` (254), serial mode `MODBUS` and
`lora.transparent_mode` (not a template field; a provisioning write keeps
the device's value). meshprovision names the new models like any other;
their chipset shows as unknown. Firmware 2.8.3 also knows
`MESHNOLOGY_W15` (153) and `M5STACK_SOLAR_NODE` (154), which no library
commit carries yet: such a board shows an empty model name with its raw
number. No enum value was renamed or removed
between the previous pin (`0a18357`, protobufs v2.8.1) and this one. The
v2.8.3 field metadata raises `lora.tx_power`'s maximum from 30 to 36 dBm
(`NZ_865`'s limit at every firmware since 2.7), so the template accepts
up to 36. meshprovision reads its region/role/hardware tables from the
*installed* library's enums (`enums.py`), so these need no code of their
own. Once a 2.8-compatible release lands on PyPI, the pin goes back to a
normal version constraint (after the full test suite, which catches
silent enum renames such as
`SENSELORA_RP2040` -> `MAKERFABS_TRACKER`).

**`long_name` is at most 24 UTF-8 bytes.** Verified in the firmware
source: `MAX_LONG_NAME_BYTES` is 24 (`src/meshUtils.h`) at every tag
from v2.8.0 to v2.8.3 and on `develop` 1620563, and
`AdminModule::handleSetOwner` cuts a longer name to it
(`clampLongName`); 2.7.x allowed 39. meshprovision enforced 25 until
this was checked (one byte too many: a 25-byte name was cut and its
verify reported it unconfirmed). `LONG_NAME_MAX_BYTES` is now 24
regardless of which firmware a device runs, a pure tightening for 2.7.x.
A template whose widest long name renders at 25 bytes no longer loads;
shorten its prefix. A database row written with a 25-byte name still
loads: provisioning it warns `name_truncation_risk`, the verify accepts
the firmware's cut and the database records the name the device holds.
How the cut looks depends on the firmware: 2.8.0 to 2.8.3 cut at byte 24
and replace each byte of a split multi-byte character with `?`;
`develop` (67d5b2c9e) cuts before that character. The verify accepts
either.

**A fixed BLE PIN below 100000 does not pair with nRF52 firmware before
2.8.3.** Verified in the firmware source (`NRF52Bluetooth.cpp`, every
tag from v2.6.0 to v2.8.2): the PIN goes to Bluefruit's `setPIN()`
through `std::to_string`, which drops a leading zero; per the fix
(0754d4eef, v2.8.3, which zero-pads it) `setPIN()` needs exactly 6
digits, so the node pairs with a random passkey instead (that last step
not read in the Bluefruit source, not tried on a device). ESP32 builds
are not affected. meshprovision now draws PINs from 100000 to 999999 and
warns `ble_pin_unusable` when a row's PIN starts with 0 on a known
nRF52840 board before 2.8.3 (see
[Troubleshooting](troubleshooting.md#ble)).

**Informational, no code change needed: `lora.fem_lna_mode`.** From
2.8.3 a factory-fresh board with a LoRa front-end module defaults to the
new `AUTO` mode (3) instead of `ENABLED` (`NodeDB.cpp`
`installDefaultConfig`, verified at v2.8.3). It is not a template field,
so a provisioning write keeps the device's value, and the pinned library
names it.

**Informational, no code change needed:** a new node whose region is first
set to US **from the device's own on-screen menu** now starts on the
`LongTurbo` modem preset instead of `LongFast`, and the two presets cannot
hear each other. Verified in the firmware source at v2.8.3
(`MenuHandler.cpp`, `presetForRegionSelection`): it is menu-only. The US
region's default and the factory default stay `LongFast`
(`RadioInterface.cpp`, `NodeDB.cpp`), so a region set from the app, the
CLI or `mesh provision` keeps `LongFast`. meshprovision has no opinion on
modem preset defaults — it applies whatever `lora.modem_preset` your
template specifies — but if a new US node's region was set on its screen
before it reached you, check that your template names the preset your mesh
actually uses rather than relying on the device's own default.

**Informational: `lora.coding_rate` with a preset.** Verified in the
firmware source at v2.8.2 (`RadioInterface.cpp`): a `coding_rate` of 5-8
that is higher than the preset's raises the preset's coding rate even
with `use_preset` on (nodes on the same preset still hear each other, at
more airtime per packet). The 2.8.1 protobuf documentation says this holds
since firmware 2.7.18 (unverified). Firmware 2.7.26 (verified in its
source, `RadioInterface::applyModemConfig`) goes further: any `coding_rate`
of 5-8 that differs from the preset's replaces it, so a **lower** one also
lowers the node's coding rate (less airtime, less error correction); 2.8.3
only ever raises it. meshprovision does not
set `coding_rate` (it reads it only to refuse `lora.use_preset: false`
on a node without its own radio parameters), so a value set earlier in
the app survives `mesh provision`; reset it to 0 in the app if a node
should use the preset's own rate.

**Informational: meshtasticd admin keys.** On a Linux node running
`meshtasticd` 2.8.2 or later whose host `config.yaml` lists admin keys,
the daemon re-applies those keys after every security write, so the
admin keys meshprovision writes read back as the host's and fail
verification. Keep a node's admin keys in one place. Not verified on a
device.

## Modem presets and regions by firmware version

Read in the firmware source (`RadioInterface.cpp`, `MeshRadio.h`,
`config.pb.h`) at every release tag from 2.6.0 to 2.7.26 and at 2.8.0 and
2.8.3; not tried on a device.

| Preset | Radio parameters from | Before that |
|---|---|---|
| `LONG_FAST`, `LONG_SLOW`, `LONG_MODERATE`, `MEDIUM_FAST`, `MEDIUM_SLOW`, `SHORT_FAST`, `SHORT_SLOW`, `SHORT_TURBO` | 2.6.0 or earlier | |
| `LONG_TURBO` | 2.7.17 | unknown preset |
| `LITE_*`, `NARROW_*` | 2.8.0 | names only at 2.7.23 to 2.7.26 |
| `TINY_*`, `MEDIUM_TURBO` | 2.8.0 | unknown preset |
| `VERY_LONG_SLOW` | none from 2.6.0 on (deprecated in 2.5) | |

A firmware with no radio parameters for a preset runs `LONG_FAST`'s and
calls a primary channel without a name of its own "Invalid", so the node
no longer hears the default LongFast channel. Firmware 2.8 also runs only
a region's own presets (`EU_868`: `LONG_FAST`, `LONG_MODERATE`,
`LONG_SLOW`, `MEDIUM_SLOW`, `MEDIUM_FAST`, `SHORT_SLOW`, `SHORT_FAST`):
for another it runs the region's default, or, between `EU_868`, `EU_866`
and `EU_N_868`, switches to the sibling region that has the preset
(a write that also changes the region is dropped whole). 2.6
and 2.7 fall back to `LONG_FAST` when the preset is wider than the band
(the turbo presets in `EU_868`). `LONG_SLOW` is marked deprecated since
2.7, and still run by 2.8.

| Region | Frequency plan from |
|---|---|
| `ANZ_433` | 2.7.0 |
| `KZ_433`, `KZ_863` | 2.7.1 |
| `NP_865`, `BR_902` | 2.7.4 |
| `EU_866`, `EU_N_868`, `ITU1_2M`, `ITU2_2M`, `ITU3_2M`, `ITU1_70CM`, `ITU2_70CM`, `ITU3_70CM`, `ITU2_125CM` | 2.8.0 (2.7.26 has the region codes of `EU_866`, `EU_N_868` and the three 2 m ITU regions only) |
| `UA_868` | 2.6.0 or earlier, up to 2.7.26; 2.8 moves it to `EU_868` |
| `EU_874`, `EU_917` | none from 2.6.0 to 2.8.3 (region codes only) |
| every other region | 2.6.0 or earlier |

Firmware with a region code but no frequency plan for it uses `UNSET`'s
(902-928 MHz) and, as the region is set, transmits there. `mesh
provision` refuses a region or preset the device's firmware cannot run
(and the template one its region does not run, or, on 2.8, the device
one a template without a preset keeps): see
[`mesh provision`](commands.md#mesh-provision) and
[the `lora` fields](configuration.md#lora).

The ITU regions are amateur bands: firmware 2.8 lets only a licensed
owner (`User.is_licensed`) set one, refusing the region change and
dropping the whole `lora` write otherwise (`checkConfigRegion`,
`RegionProfile::licensedOnly`, read in the source at 2.8.0 and 2.8.3), so
`mesh provision` refuses such a change for an unlicensed owner.
meshprovision never turns licensed mode on: do that outside it (the
Meshtastic app's or CLI's ham mode, or the owner's `is_licensed`), and
only if the operator holds an amateur licence. Each `mesh provision`
then writes the owner's `is_licensed` back unchanged. Enabling it on a
node whose region is set re-derives or regenerates the node key
(`generateCryptoKeyPair`): a node whose id is not yet derived from its
key changes id (the firmware warns `LICENSED_IDENTITY_WILL_CHANGE`), so
run [`mesh db renumber`](commands.md#mesh-db) as after any renumber.
A licensed node keeps no channel keys: every channel write
(`handleSetChannel`, also the `default_channel` write `mesh provision`
makes) runs `ensureLicensedOperation()`, which clears every channel's key
and disables an admin channel (read at 2.8.0, 2.8.2 and 2.8.3), so its
traffic is unencrypted. Ham mode also sets `long_name` to the call sign
(`handleSetHamMode`); `mesh provision` writes the database's long name
over it unless the row holds the call-sign name, so record that name in
the row first if the node must keep identifying itself by its call sign.
Ham mode's other settings (`lora.override_frequency`, `tx_power`,
`override_duty_cycle`, `device.rebroadcast_mode` `LOCAL_ONLY`,
`node_info_broadcast_secs` 600) are template fields only in part: what
`mesh provision` does with each depends on the template, and none of this
was tried on a device.

Two regions had a different power limit in older firmware: `EU_433`
12 dBm before 2.7.11 (10 dBm since), and `TH` 16 dBm with no duty-cycle
limit before 2.7.21 (27 dBm and 10 % since). `EU_868`'s, 27 dBm and 10 %,
is the same in every version from 2.6.8 to 2.8.3. `mesh provision`
predicts the limit of the device's firmware for `lora.tx_power`
(`tx_power_limited_by_region`).

A `lora` write alone (outside a settings transaction, which
meshprovision always uses) reboots firmware 2.6 and 2.7 when a radio
parameter changes; 2.8 applies every `lora` change live. In the firmware
simulator 2.7.26 does not reboot, but only because of a simulator-only
branch in `AdminModule.cpp`.

## Linux nodes (meshtasticd) before 2.7.13

Firmware 2.6.8 to 2.7.12 (every release tag read; 2.7.13 changed it)
holds the lower SNR bound of the rebroadcast delay in an unsigned 32-bit
constant (`RadioInterface::getCWsize`, `SNR_MIN = -20`), which
Arduino's `map()` takes as a `long`. Where `long` has 32 bits (ESP32 and
nRF52 boards, a 32-bit Raspberry Pi OS) the value wraps back to -20 and
the delay window grows with the SNR as designed. On a 64-bit build
(`meshtasticd` on x86-64 or on a 64-bit Raspberry Pi OS) it stays
4294967276, and every packet heard below 11 dB SNR gets the largest
window, from which the delay is drawn at random, so such a relay or
gateway rebroadcasts it later on average. Run 2.7.13 or later on 64-bit
Linux nodes. This was read in the source; the firmware simulator is such
a 64-bit 2.6.13 build, and its measured round trips match a model with
the largest window, which gives about 1.4 to 1.8 times the round trip of
the intended window over two or more hops. It was not measured on a
Raspberry Pi.

## Device facts

What a device says about itself during the connection, and how
meshprovision uses it (see [Device facts](commands.md#device-facts) for
the command behaviour). Nothing here was tried on a device.

- **`MyNodeInfo.pio_env` and `DeviceMetadata.bootloader_version`.** The
  build's PlatformIO environment, and the bootloader version packed as
  `major << 16 | minor << 8 | patch` (nRF52 only; 0: not reported). Read from the
  pinned protobufs' field comments; which firmware fills them is
  UNVERIFIED, and an empty one is recorded as unknown.
- **`MyNodeInfo.device_id`, the hardware id.** Re-read at every boot
  through each platform's `getDeviceId` (`NodeDB.cpp`), 16 bytes, zero-padded
  where the source is shorter. VERIFIED at v2.8.3 by reading each
  implementation (every platform defines one at v2.8.0 and develop 1620563
  too; their bodies there are UNVERIFIED):
  - Stable: the efuse unique id on ESP32-S2/S3/C3/C6 (`main-esp32.cpp`),
    the factory MAC on a classic ESP32 (same file), the FICR device id and
    address on nRF52 (`main-nrf52.cpp`) and nRF54 (`main-nrf54.cpp:166`),
    the 64-bit unique board id on RP2040/RP2350 (`main-rp2xx0.cpp:135`),
    the 96-bit UID on STM32WL (`main-stm32wl.cpp:134`).
  - Unreliable: native (Linux/Portduino) reports the id its configuration
    sets, else a host network MAC (`PortduinoGlue.cpp:449`). Containers
    can share a MAC, on one host or on different hosts (a MAC fixed in a
    container or VM configuration), so mesh records it but never compares
    it: no hardware-id refusal, `device_id_changed` or
    `duplicate_device_id` for a `PORTDUINO` node.
  - None (empty): native with no MAC source (all-zero MAC,
    `getMacAddrDeviceId`), or an ESP32-S/C efuse read that fails. A build with
  PhoneAPI access control zeroes it for a client that is not
  admin-authorized (`PhoneAPI::fillMyInfo`), so empty or all-zero is
  read as unknown, never as other hardware. Firmware 2.7 (VERIFIED at
  v2.7.9) had only the ESP32-C3/S3, nRF52 and native sources and
  otherwise reported what its state file held, so an id first recorded
  on 2.7 can change at the upgrade: a changed id under the same node id
  is a warning, not a refusal. Android uses the same field to follow a
  node across a renumber (per the Android analysis; UNVERIFIED here).
- **`FromRadio.clientNotification`.** VERIFIED (firmware 51ac6ea7b,
  v2.8.3, re-read at v2.8.3 and develop 1620563): 2.8.3 adds the `type`
  field and sets it on every notification but one, the "Unsigned update
  from ... ignored" notice of `packet_signature_policy`
  (`NodeDB.cpp`), which stays untyped; 2.8.0 to 2.8.2 have no `type`
  field, so every notification is untyped. The pinned library publishes it on pubsub from its publishing
  thread, so meshprovision reads it in the reader thread instead (below).
- **`FromRadio.region_presets`.** VERIFIED (`PhoneAPI.cpp`
  `STATE_SEND_REGION_PRESETS` and `getRegionPresetMap` in
  `RadioInterface.cpp`, v2.8.0 to v2.8.3): sent once per connection,
  even to a client that is not authorized, as groups of presets with a
  default preset and a licensed-only flag, and the regions mapped to
  them; `EU_868`, `EU_866` and `EU_N_868` advertise their three preset
  lists together (the firmware switches region for a sibling's preset);
  a build pinning a preset adds an `UNSET` entry, which is ignored. The
  pinned library (c02cc55) drops it ("Unexpected FromRadio payload").
- **Radio and region.** VERIFIED (`checkConfigRegion`,
  `RadioInterface.cpp` v2.8.0 to v2.8.3): a 2.4 GHz region needs a radio
  with `wideLora()` (SX128x, LR1120, LR1121, LR2021), a sub-GHz region a
  radio with `supportsSubGhz()` (all but SX128x); the refused region
  change drops the whole `lora` write (`AdminModule.cpp`) and sends a
  notification, typed `LORA_REGION_UNSUPPORTED_BY_RADIO` from 2.8.3 and
  untyped before. 2.7.9 reverts `LORA_24` to `UNSET`
  at boot on a radio that is not wide (`main.cpp`). The device reports no
  radio chip, so meshprovision refuses only for the hardware models every
  v2.8.3 variant of which has one kind of radio (`lora_radio.py`).

How the two `FromRadio` messages are read: meshprovision wraps the
pinned library's `MeshInterface._handleFromRadio` once (class-wide, so
every transport): each frame is parsed in the reader thread before the
library's own handling, which is unchanged; the region table is kept on
the interface, and notifications go to the open run's log. A unit test
pins that method in the pinned library, so a pin bump that renames it
fails the suite.

## Node identity: the node id follows the key

### My node changed id after upgrading to 2.8

A node upgraded from 2.7 (or given a new key on 2.8) comes back under the
CRC-32 of its public key, so `mesh status` shows the old row unheard and
the new id nowhere. When the database holds the node's public key (any
node `mesh provision` or `mesh adopt` recorded), three steps put it right:

1. **See it.** `mesh db renumber`, with no argument, lists every node of
   ours whose recorded key the stored `mesh network` key data heard on its
   new id, with the command to run; `mesh status` and `mesh health` add the
   same line below their table. A line saying `may now be` means the old
   id was not heard in the week before the new one was: a clone of the key
   looks the same, so check the device before moving it. Both only read
   what `mesh network keys` stored: run that first if it says there is no
   key data, or the data is old. A node not heard on the default channel is not listed; step 2
   works for it all the same.
2. **Move it.** `mesh db renumber OLD` (the new id is the one derived from
   `OLD`'s recorded key; the prompt says so). It moves the row, its keys,
   every reference to them, its pending keypair, its region memo entry and
   its `mesh health` history, so metrics and uptime carry on.
3. **Fix the template.** If the command says `Template PATH names OLD in
   admin_nodes: change it to NEW.`, edit that entry; it says nothing when
   the template does not name the node.

Without a recorded key, name the id the device reports instead: `mesh db
renumber OLD NEW --force`, after checking it is the same hardware. See
[`mesh db`](commands.md#mesh-db) for every guard.

Firmware 2.8 derives a node's id from its public key. This changes what
"the same node" means for anything keyed by node id, the database
included. What is known, and how sure:

**Verified** means read in the firmware source at tags `v2.8.0.47db0e3`,
`v2.8.1.8e6a88d`, `v2.8.2.4c89b69` and `v2.8.3.65961e2` (the last
release, checked 2026-12-13) and on `develop` at `1620563`; a point marked
with one version was read there only. **Unverified** means inferred, not
read end to end. **Nothing here was tried on a device.** Rechecked at
v2.8.3 and develop 1620563 (*verified*): `createNewIdentity()`, the
bare key-rotation rule, the key clamping and the own-number drop below
are unchanged; what 2.8.3 and develop change is noted in place.

- *Verified:* `NodeDB::createNewIdentity()` sets the node number to the
  CRC-32 of the public key whenever that differs from the current
  number, and deletes the old self entry. Up to 2.8.2 it does not check
  the result against reserved numbers (below 4 there) or the broadcast
  address, which the firmware's own random pick avoids. From 2.8.3
  (7ad1222ce) reserved means below 10 or the broadcast address, and a key
  whose CRC-32 is reserved is never used: key generation draws another,
  and a stored private key that derives one is replaced by a new keypair
  at boot (`derivePublicKeyFromPrivate`), which renumbers the node.
  meshprovision treats the 2.8.3 set as reserved for every version (fresh
  keys, `mesh db renumber`); a backup file's node list still takes 4 to 9,
  which older firmware can hold. Firmware 2.7.26 has no such code.
- *Verified:* it runs after every successful key generation or
  derivation, and the key is derived from the stored private key at
  every boot. So a node that already has a key and is upgraded from 2.7
  comes back under a new id on its first 2.8 boot, without any
  provisioning.
- *Verified:* an admin `set_config.security` carrying both keys (what
  `mesh provision` sends) stores them and reboots the node; the new id
  appears at that reboot. A FACTORY node always gets a new key, and
  `--force-regenerate-key` writes one, so both end under a new id.
- *Verified:* key generation waits while the LoRa region is `UNSET`.
  The moment a region is first set, an unlicensed node mints its key and
  takes the derived id at once, without a reboot. One that already holds
  a private key only re-derives its public key from it then, so its id
  changes only if it is not already that key's derived id.
- *Verified:* `set_owner` regenerates the key only when `is_licensed`
  toggles; `mesh provision` always writes back the device's own value, so
  its name writes never renumber a node.
- *Unverified:* the CRC is zlib's CRC-32 (`zlib.crc32` of the 32 raw key
  bytes). The firmware's CRC function itself was not read; zlib's matches
  the id of 27 of 307 keyed nodes of one real region, which chance would
  not produce.
- *Verified:* after a renumber without a reboot (the first region set),
  firmware 2.8.1 and later re-send `my_info` with the new number to every
  connected client, and the `meshtastic` library adopts it. 2.8.0 does
  not. Until that arrives, a message the client addresses to the old
  number is no longer for this node and goes out over the radio.
  *Unverified:* how long that window is in practice. This is why the
  first region set stays refused.
- *Verified:* since 2.8.0, a security write carrying a new private key
  with no admin keys, serial console, debug log, lockdown or admin
  channel and the `COMPATIBLE` signing policy counts as a bare key
  rotation: the firmware applies the keys and keeps the other security
  settings it had. `mesh provision` writes the whole security config, so
  when such a write also changes one of those settings (for example
  `serial_enabled: false` on a factory device, or removing admin keys), it
  sends the write a second time on firmware 2.8 or a version it cannot
  read; the second one carries the key the device now holds and is applied
  in full. This assumes the node keeps its number between the two writes:
  a security write that carries both keys derives no key when it is
  handled, so the new id appears only at the reboot the write schedules
  (firmware 2.8.0 `AdminModule.cpp`, the `set_config` security case, lines
  1162-1213), and the second write is sent straight after the first.
  *Unverified:* not tried on a device; read from the firmware code only.
- *Verified (develop 1fb4262df, not in 2.8.3):* `createNewIdentity()`
  also forgets when the last NodeInfo went out, so a renumbered node
  announces its new id at once instead of after the 30-minute NodeInfo
  floor (which a NodeInfo sent under the old id held back on 2.8.0 to
  2.8.3). Nothing changes in meshprovision; peers just learn the new id
  sooner.
- *Verified (2.8.2):* the firmware clamps a stored private key (RFC 7748)
  before deriving its public key. A key that was not clamped (set by hand
  in an app or restored from a backup) therefore gets a new public key,
  and a new node id, on the first 2.8.2 boot with a region set. Keys
  `mesh provision` generates are always clamped and unaffected.
  meshprovision cannot recognise such a move from the database alone: it
  never records a private key whose public key it could not derive.
- *Verified (2.8.2):* a packet heard over the radio that carries this
  node's own number is dropped. Local admin messages from a connected
  client are not affected; two devices holding the same key (a clone, same
  derived id) now drop each other's traffic.

What meshprovision does about it:

- **A key write follows the node.** After `mesh provision` writes a new
  node key, its final verify accepts a new id only when it is exactly the
  one derived from the key it wrote and the device holds that run's
  private key; it then moves the database row (or records a first
  provisioning) under the new id. Any other id is still refused as a
  possible device swap. The plan warns beforehand
  ([`mesh provision`](commands.md#mesh-provision)).
- **A fresh key never derives a used id.** A key whose derived id is
  reserved, the broadcast address, or another database row's is drawn
  again.
- **A renumbered node is recognised, not adopted as a stranger.** A node
  met under an id with no row, whose key is one row's (or whose pending
  keypair from an interrupted run it holds), is refused with the exact
  [`mesh db renumber OLD`](commands.md#mesh-db) command to run first
  (`OLD NEW` for a pending keypair).
  [`mesh network keys`](commands.md#mesh-network-keys) reports such a move
  as a `migration` when the old id was heard (in the 30 days stored)
  before the new one, at most a week before, both before and after the
  database followed the move; when it was not heard at all, or only
  longer before, the move looks exactly like a clone and stays critical,
  naming that command.
- **A first region set is refused.** `mesh provision` refuses a plan
  that would set the LoRa region of a 2.8 device whose region is still
  `UNSET`, before writing anything: set the region first (Meshtastic app,
  or `meshtastic --set lora.region <R>`), reconnect, and run it again.
  Not refused: an unlicensed device already on the id derived from the
  key pair it holds, when the plan writes no new key (it keeps that id).
  Licensed nodes take another path in the firmware at that moment, not
  traced; they are refused too. Older or unparseable firmware versions
  are not refused.
- The `mesh health` history follows the node to its new id (one the new
  id already has is kept), so its metrics and uptime survive.

**Resolved — the anti-spoofing check does not block a key rotation.**
Firmware 2.8 refuses to update a NodeDB entry when a received `NodeInfo`
reports a public key that doesn't match the one on file for that node
number (see
[`meshtastic/firmware` discussion #5007](https://github.com/meshtastic/firmware/discussions/5007)).
That check lives in `NodeDB::updateUser()` (read in the firmware source,
2026-10-02) and only fires on packets received over the mesh, not on the
admin `set_config` path `--force-regenerate-key` uses, so the local write
is unaffected. On 2.8 the rotated key also brings a new node id, so peers
meet it under a number they have no key for. How peers treat the entry
they cached for the old number was not verified; it is a mesh-wide
effect meshprovision cannot see or control from one connection.

**The same node-identity-trust concern, in a different shape:**
`mesh adopt --from-backup` (see [`mesh adopt`](commands.md#mesh-adopt))
records a node from an exported Meshtastic app config backup instead of
a live connection, and a backup file never asserts its own node id with
any authority a live device's handshake would. That command refuses to
guess: it requires an explicit `--node-id`, a `Keys` sheet public-key
match, or a paired node-db export's `myNodeNum` before writing anything,
and a bare long-name match is offered only as a hint, never used to
adopt. This is the same class of spoofing concern as the anti-spoofing
check above — an attacker-crafted backup naming someone else's node id
is exactly what that resolution order exists to make hard to do by
accident.
