# The node database (.ods)

Part of the meshprovision docs — see the [README](../README.md).

The database is a real spreadsheet meant to be opened and edited in
LibreOffice, not a CSV dump.

## Nodes sheet

| Column | Kind | Notes |
|---|---|---|
| `node_id` | NODE_ID, primary key, required | 8 lowercase hex digits, no leading `!`; the same form lorastats.pl's `NodeId` field uses |
| `short_name` | TEXT | Device short name (<=4 bytes UTF-8), as sent to the node |
| `long_name` | TEXT | Device long name (<=24 bytes UTF-8, per firmware 2.8's tightened limit; a row written before this limit may hold more, up to 39), as sent to the node |
| `hw_model` | ENUM (dropdown `mp_hw_model`) | Hardware model, from the installed `HardwareModel` protobuf enum |
| `main_chipset` | DERIVED, code-only | Main MCU/SoC for `hw_model`, derived by code (`meshprovision.chipsets.main_chipset`); not expressible as an ODF formula, so this column has no OpenFormula template |
| `firmware_type` | ENUM (dropdown `mp_firmware_type`) | Firmware flavor running on this node: `vanilla`, `loranet`, or `other` |
| `firmware_version` | TEXT | Firmware version string as reported by the device. [`mesh dm`](#cells-mesh-changes-by-itself) also updates it, from a `ver` reply or an `ota` reply about an installed image |
| `gps_lat` | FLOAT, `[-90, 90]` | Latitude in decimal degrees |
| `gps_lon` | FLOAT, `[-180, 180]` | Longitude in decimal degrees |
| `gps_alt` | INT | Altitude in meters (int32 range) |
| `first_added_ts` | TIMESTAMP (ISO-8601 UTC, e.g. `2026-08-25T03:14:10Z`) | UTC timestamp this node was first added to the database |
| `last_updated_ts` | TIMESTAMP | UTC timestamp this node's record was last updated |
| `authorized_admin_keys` | KEY_REF_LIST (`;`-separated) | Semicolon-separated `key_ref` list of admin public keys authorized on this node's `security.adminKey`. Deliberately **not** a formula: it records what was actually written to the device — `mesh provision` narrows it when a run revokes a live admin key it names, but never rebuilds it from the device, so a live key that was never recorded stays unrecorded; `mesh adopt` instead replaces it with exactly the admin keys live on the device, since an adopted row mirrors the device — which is not a function of any other cell on the row |
| `notes` | TEXT | Free-form operator notes — yours alone, except that a node id change (`mesh db renumber`, or `mesh provision` following a firmware 2.8 renumber) appends a `; node id was !OLD until <date> ...` entry (the UTC date, then `(firmware 2.8 key-derived id)` or, for a `--force` move to any other id, `(moved by hand with --force)`), and `mesh db list --json` prints the column. It exists so you have somewhere in the database itself to record whatever context matters to you (a node's physical location, why it's on a particular firmware, a reminder to revisit its key) |
| `private_key_ref` | DERIVED, formula `=[.A{row}]&"_priv"` | Reference to this node's private key row in the `Keys` sheet |
| `public_key_ref` | DERIVED, formula `=[.A{row}]&"_pub"` | Reference to this node's public key row in the `Keys` sheet |
| `role` | ENUM (dropdown `mp_role`) | Device role, from the installed `Config.DeviceConfig.Role` protobuf enum |
| `region` | ENUM (dropdown `mp_region`) | LoRa region, from the installed `Config.LoRaConfig.RegionCode` protobuf enum |
| `channel_psk_ref` | DERIVED, formula `=[.A{row}]&"_psk"` | Reference to this node's channel PSK row in the `Keys` sheet |
| `ble_pin` | PIN, SECRET | 6-digit `bluetooth.fixed_pin`, stored as text so leading zeros survive; never logged or displayed |
| `management` | ENUM (dropdown `mp_management`) | `template` (`mesh provision` enforces the template on this node) or `observed` (`mesh adopt` recorded this node's live state as-is, or a human typed the row in by hand; `mesh provision` refuses to touch it until `--enroll`). Empty reads back as `observed` — meshprovision itself never writes a blank cell here, so a blank one always means a hand-added row |
| `unregistered_admin_keys` | BASE64_KEY_LIST (`;`-separated), SECRET | Legacy/hand-edit-only column: raw base64-encoded admin public keys (32 bytes each) observed live on this node's `security.adminKey` that couldn't be resolved to any `Keys` sheet ref. `mesh adopt` never writes into this column — every admin key it observes gets a real `Keys` sheet row instead (see [`observed-*` rows](#observed--rows) below) — and drains it on any node it re-adopts. A value here was typed in by hand or left by an older version of meshprovision, and the node has not been re-adopted since; `mesh db verify` and `mesh adopt` still check it against other nodes, warning (not the CVE-2025-52464 signature -- see [`observed-*` rows](#observed--rows)) when the same key is shared but has never been imported. Marked SECRET to match `key_value`'s treatment, even though an admin key is itself a public, not secret, value |
| `archived_at` | TIMESTAMP | UTC timestamp this node was archived (soft-deleted) via `mesh db forget`, or empty if active. Excludes the node from `mesh status` and refuses `mesh provision`/`mesh admin bootstrap`/`mesh adopt`, but every other cell on the row is preserved |
| `device_id` | DEVICE_ID (lowercase hex, 1-16 bytes), legacy-optional | The node's hardware id (`MyNodeInfo.device_id`) as `mesh provision`/`mesh adopt` last read it; empty when the device reported none (locked down for the client, a native node with no MAC, a failed efuse read), and never cleared by a run that reads none. A native (`PORTDUINO`) node's id is recorded but never compared: it is configured or a host MAC, which containers on one host or on different hosts can share. Survives the node id change firmware >= 2.8 makes when the key changes, and moves with the row on `mesh db renumber`, so a renumbered node is recognised by it (see [Device facts](commands.md#device-facts)). A database written before this column existed loads with it empty; the next save adds it. In such a database a column of your own in this slot (titled or not) stays yours: it is extra content, never read as `device_id`, and saves are refused until you move it or run with `--discard-extra-content`. A hardware fingerprint, not a secret |
| `build_env` | TEXT, legacy-optional | Name of the firmware build (its PlatformIO environment, for example `rak4631` or `seeed_solar-tiny-router`), as `mesh provision`/`mesh adopt` last read it from the device (`MyNodeInfo.pio_env`); never cleared by a run that reads none. Type it in for a node you cannot connect to. This and the next two columns load empty from a database written before they existed, and the next save adds them; a column of your own in their place stays extra content, as for `device_id`. [`mesh dm`](#cells-mesh-changes-by-itself) also updates it, from a `ver` reply. `mesh dm ask` reads it: `ota` needs a build with LoRaOTA. So does [`mesh dm seed`](commands.md#sending-a-firmware-image-to-a-neighbour), which needs the same build on both nodes, and [`mesh dm install`](commands.md#installing-a-received-image) |
| `bootloader_version` | TEXT, legacy-optional | Bootloader version as `X.Y.Z`, as `mesh provision`/`mesh adopt` last read it from the device (`DeviceMetadata.bootloader_version`); empty when the device reported none, and never cleared by a run that reads none. May be typed in. [`mesh dm`](#cells-mesh-changes-by-itself) also updates it, from a `ver` reply |
| `lora_ota` | DERIVED, code-only, legacy-optional | What the build can do with firmware updates over LoRa (LoRaOTA), derived by code from `build_env` (`meshprovision.lora_ota.lora_ota_support`): `node` for a `*-tiny-router*` build, `hub` for a `*-ota-hub` build, `none` for any other, empty when `build_env` is. A value typed here is replaced, with a warning. [`mesh fleet firmware`](commands.md#firmware-report) shows it with the build, the bootloader and the firmware version |
| `fleet` | TEXT, legacy-optional | Name of the fleet this node belongs to, empty for none: a name of your own, letters a-z, digits and dashes, at most 32 characters, not starting with a dash (`hilltops`); capitals are read as lower case. Typed here or set with [`mesh fleet`](commands.md#mesh-fleet); what the fleet is goes in an optional [`fleets.yaml`](configuration.md#fleets-fleetsyaml), and `mesh db verify` warns of a name that file does not define, and of filled cells when there is no such file. `mesh provision` writes that fleet's settings, and sets this cell when run with `--fleet` and successful; `mesh status`, `mesh health`, `mesh db list` and `mesh fleet firmware` show it and filter by it (`--fleet`); `mesh adopt` and `mesh db renumber` keep it. Loads empty from a database written before it existed, as `build_env` does |
| `watch` | TEXT (dropdown `mp_watch`), legacy-optional | How closely this node is watched: `critical`, `normal` or `quiet`, empty for its fleet's default. It decides which of the node's states make `mesh status` and `mesh health` exit `7` (see [Watch levels](commands.md#watch-levels)). Typed here or set with [`mesh fleet`](commands.md#mesh-fleet), kept and loaded like `fleet` |

`fleet` and `watch` are TEXT, not ENUM: a cell holding anything else (a
typo, or a value a later mesh writes) never stops the database from
loading. It is reported as a warning at every load, by `mesh db verify` as
`unrecognized_value`, is kept as typed by every save, and counts as empty
for `watch`.

### What updates the database, and from where

Everything that changes a node's facts in the sheet, and the commands that do it. The nearer to the
node a source is, the more it counts: the node itself, then a device of yours that heard it, then a
website.

| Source | Commands | Facts it may write | Trust | How to switch it off |
|---|---|---|---|---|
| The device itself, read over USB, Bluetooth or the network, or a backup file (`mesh adopt --from-backup`) | `mesh provision`, `mesh adopt` | The whole row: what they read from the device or wrote to it, with `last_updated_ts` | The node itself | `--dry-run`; they ask first |
| The connected device, about itself | `mesh db scan` | `firmware_version`, `build_env`, `bootloader_version`, `hw_model` | The node itself | `--no-record`, `--dry-run`, or the setting |
| The connected device, about the nodes it heard | `mesh db scan` | `hw_model`, only into an empty cell. A node list has no firmware versions | Heard by your device: below the node, above a website | `--no-record`, `--dry-run`, or the setting |
| The node's answers to a probe | `mesh probe` | `short_name`, `long_name`, `hw_model`, `role`, `gps_lat`, `gps_lon`, `gps_alt`; from `!ver` `firmware_version`, `build_env`, `bootloader_version` and with them `last_updated_ts`; the node's public key where none is recorded and the gateway has the same one | The node itself, as you asked it: it replaces what you typed too. The proof is noted with each change; most answers are only proven by the channel's key | `--no-record`; not the setting |
| The node's answer to `ver` | `mesh dm ask`, `mesh dm listen`, `mesh dm import`, `mesh dm record` | `firmware_version`, `build_env`, `bootloader_version`, each only when the answer states it | The node itself | `--no-record` or the setting; `mesh dm record` is how you write it later |
| The node's answer to `ota` | `mesh dm ask`, `mesh dm listen`, `mesh dm import`, `mesh dm record` | `firmware_version`, only when the answer calls a whole image `installed` that is newer than the recorded version, and that was built after that version was seen or was on its way (`rx`, `verify`, `ready`) since. Never for a hub | The node itself | as for `ver` |
| loranet.pl | `mesh status`, `mesh health`, `mesh network relays`, `mesh network graph` | `firmware_version`; `hw_model` only into an empty cell | A website | `--no-record` or the setting |
| lorastats.pl | `mesh status`, `mesh health`, `mesh network keys`, `mesh network relays`, `mesh network impact`, `mesh network graph` | `hw_model`, only into an empty cell, as it gives no time | A website | `--no-record` or the setting |

The setting is `MESHPROVISION_NO_AUTO_RECORD=1`, in the environment or in `.env`. It does not stop
`mesh probe`, which you run to update nodes, one or a few. `main_chipset`
follows from `hw_model`, and `lora_ota` from `build_env`. What you type, and what `mesh fleet set`,
`mesh db forget` and `mesh db renumber` do, is your decision and not in the table.

These commands get facts about nodes too and leave the rows alone:

| Command | What it sees | Why it is not recorded |
|---|---|---|
| `mesh adopt` with `--from-backup` | loranet.pl's node list, when the file has no node id | It only suggests the id of a node with that name; the row comes from the file |
| `mesh peers` | the device's node list | It compares keys and favorites only. `mesh db scan` reads the same list for the database |
| `mesh admin bootstrap` | the settings of the admin node | It records that node's keys, not its row; `mesh adopt` does that |
| `mesh dm seed`, `mesh dm seed-stop`, `mesh dm install` | the node's answer | It says what was begun or refused, not what runs |
| the same, `mesh dm ask` and `mesh dm listen` | the gateway's own version and node list | They check at most who the gateway is and which key it has for the node. `mesh db scan` records it |
| `mesh dm show`, `mesh dm progress`, `mesh dm seed-status`, `mesh next` | stored answers | They only read; `mesh next` and `mesh dm show` name what is not recorded yet |
| `mesh ota inspect` | a firmware file | It is about an image, not a node |
| `mesh remote diff`, `mesh db renumber` | what is stored already | They ask nobody |

Only five commands send anything over the radio, and only with `--transmit`: `mesh probe`, `mesh dm ask`,
`mesh dm seed`, `mesh dm seed-stop` and `mesh dm install`. `mesh next` and the `Next:` lines may name
them; you decide whether to run them.

### Cells mesh changes by itself

The columns in the table above change without a question when mesh learns something newer, except for
`mesh provision` and `mesh adopt`, which ask. `mesh probe` does not ask either, and changes names, role
and position too: see [what it writes](commands.md#mesh-probe). By any other command, other columns stay as they are, `last_updated_ts`, `notes`, names, role, region and keys
included. A node's newer answer replaces a value you typed. What a node said itself counts more than
a website: a website never replaces it with something older. A device that heard the node counts in
between. The rules are in [What the websites
change in the database](commands.md#what-the-websites-change-in-the-database). `mesh db learned`
lists every change, and with `--differs` where a website or a connected device says something else, where a node
answered as only a build with LoRaOTA does and the recorded build has none, or where a node holds an
image as `installed` and nothing shows that it runs it.

**Your corrections stay.** mesh remembers at which value a website and a cell agreed. When you change
the cell afterwards, the website does not undo that, however new its report, until it says something
else than before. mesh cannot tell a correction you typed before any website and the cell agreed: a
newer report replaces that version once. Correct it again and it stays.

**A connected device's list is hearsay too.** The device keeps what other nodes sent about themselves.
mesh compares the key in the list with the recorded one. With another key nothing else of that node
counts, and when a key is recorded but the list has none nothing is written. Without a recorded key
there is no check. A matching key is no proof either: a public key is public, so somebody can send a
wrong model with your node's id and key. That fills an empty cell at most; `mesh db learned` shows it.
The list says when a node was last heard, not
when it sent its names or model, so names can be from before you changed them. See [What a device
has heard](commands.md#what-a-device-has-heard).

**A website's value is unproven.** loranet.pl passes on map reports that anybody can send under any node
id. The one check is against the keys that `mesh network` stored: when the node was last heard with
another key than the recorded one, nothing is taken (`wrong_key`). Without that data there is no
check. A version by itself permits nothing: a person confirms each firmware command.

The save is a usual one: under the write lock, with a backup, and refused
when the file changed meanwhile or holds content mesh does not keep; the command that learned it goes
on all the same. Each change is a line `recorded:
...` on STDERR; which replies are left out is in [What a reply changes in the
database](commands.md#what-a-reply-changes-in-the-database).

To keep mesh from doing it, use `--no-record` or `MESHPROVISION_NO_AUTO_RECORD=1`. `mesh dm record
NODE --dry-run` then shows what the newest replies would change, and without `--dry-run` writes it.
A website's value is written by the next `mesh status` with `--record`, a device's by the next
`mesh db scan`.

While LibreOffice has the file open, a value from a website or from `mesh db scan` is not written (`not recorded (open in
LibreOffice)`), and the next run learns it again. A node's answer is written all the same: reload
the file (*File > Reload*) before you save there: LibreOffice would write its older copy over the
recorded cells.

## Keys sheet

| Column | Kind | Notes |
|---|---|---|
| `key_ref` | primary key, DERIVED | `owner_node_id` plus a suffix determined by `key_type` (`_pub`/`_priv`/`_psk`) |
| `owner_node_id` | KEY_REF, required | A node_id hex value, a template `admin_nodes` label, or an `observed-<fingerprint>` synthetic owner `mesh adopt` mints for a key it can't otherwise name (see below). Node ids are lower-case hex; `mesh db verify` reports an existing node's id written in another case |
| `key_type` | ENUM (dropdown `mp_key_type`) | `admin_public`, `admin_private`, or `channel_psk`. [`mesh ota inspect`](commands.md#mesh-ota) looks for a package's signer among the `admin_public` rows only |
| `key_value` | BASE64_KEY, required, SECRET | Base64 of exactly 32 raw bytes: an X25519 key for `admin_public`/`admin_private`, or an AES256 channel PSK for `channel_psk`. Never logged or displayed |
| `created_ts` | TIMESTAMP | UTC timestamp this key was recorded |
| `origin` | ENUM (dropdown `mp_key_origin`), legacy-optional | How this key's material came to be recorded: `generated` (this host minted it, e.g. `mesh provision --force-regenerate-key`), `captured` (read from an already-provisioned device, e.g. `mesh adopt`, or an adopted device keypair), or `imported` (registered from material already held elsewhere, e.g. `mesh admin import`). Blank on a row written before this column existed, or any other row whose provenance was never recorded — read back as unknown, never guessed. Load-bearing for the CVE-2025-52464 firmware-window check: only a node's own key with `origin=generated`, whose recorded material still matches the live device, is treated as confirmed host-generated and exempted from the window's regenerate-on-every-run behavior (see [Security](security.md#the-firmware-window-check-converges-once-meshprovision-generates-the-key)) |

A `channel_psk` row is only ever written by `mesh adopt --from-backup`
(see [`mesh adopt`](commands.md#mesh-adopt)), decoded from a `.cfg`
profile's `channel_url`, and only when the primary channel's PSK is the
full 32-byte AES256 form — the 0-byte (no encryption), 1-byte ("default"
preset, a firmware-side table index rather than real key material), and
16-byte (AES128) forms cannot round-trip through this column and are
reported as a warning instead. No live-device path writes this row
today: `mesh provision`/`mesh adopt` against a connected device never
read channel configuration at all.

### `observed-*` rows

Every admin key `mesh adopt` observes on a device's `security.adminKey`
gets a `Keys` sheet row, even when nobody has told meshprovision who it
belongs to yet:

- A key that already resolves to a real ref (registered via `mesh admin
  import`/`mesh admin bootstrap`, or belonging to one of the fleet's own
  already-adopted nodes) uses that ref.
- One that doesn't is filed under
  `owner_node_id = observed-<8 hex chars of its own sha256 fingerprint>`
  — content-addressed, so the *same* key observed on several devices
  resolves to one shared row every one of them references. That shared
  `observed-*` ref across two nodes' `authorized_admin_keys` is the
  normal, intended shape for one admin key authorized on many nodes --
  not the CVE-2025-52464 cross-device duplicate signature, which is two
  *devices* sharing their own node-identity keypair (`mesh db verify`
  reports that CRITICAL). `mesh db verify` reports the shared,
  not-yet-imported admin key as a WARNING instead, pointing at `mesh
  admin import`.
- `observed-` is a reserved owner prefix — a human-assigned ref can never
  collide with one.

An `observed-*` row is meant to be temporary: as soon as its key's real
owner becomes known — that node itself gets adopted, or an operator runs
`mesh admin import`/`mesh admin bootstrap` for it — every node
authorizing the `observed-*` ref is rewritten to the real one and the
`observed-*` row is deleted. `mesh adopt --show-admin-keys` prints the
`observed-*` ref an unrecognized key was (or will be) filed under,
alongside the `mesh admin import` command that renames it. (An admin key
already on the device but not yet given a human-chosen ref — for example
a trusted friend's, whose private half you never hold or need — is
otherwise reported by fingerprint only, never its raw material;
`--show-admin-keys` is the one deliberate exception, see
[Secret hygiene](security.md#secret-hygiene).)

## How the spreadsheet behaves

- **Formulas for everything derivable**, written with a cached display
  value so the file reads correctly before LibreOffice ever recalculates.
- **Derived columns are never authoritative.** On load, meshprovision
  recomputes each derived value from its sources and uses that, ignoring
  a stale cache. A disagreement logs a warning naming the cell — which
  catches both a stale cache and a hand-edit that broke a formula.
- **Frozen header row** (split at row 1), sensible column widths, a bold
  header, and a long human description attached to each header cell as a
  comment.
- **Dropdowns** (`table:content-validation`) on every fixed-value column.
  LibreOffice treats validation as advisory, so the loader re-validates
  every value anyway and reports the offending sheet/row/column (`watch`
  only warns, see above).
- **Rows are always sorted.** The `Nodes` sheet is ordered by `long_name`
  (falling back to `short_name` when empty), case-insensitively and in
  natural/human order — `MT2` before `MT11`, not the reverse — tie-broken
  by `node_id`. Archived nodes sort inline with everything else, not to
  the bottom. The `Keys` sheet sorts the same way on its own `key_ref`.
  This applies on every load and every save, so both sheets always come
  back in this order regardless of how rows were inserted.

## Hand-editing tips

- Row order is not preserved. Reordering rows by hand is harmless but
  pointless — the next `mesh` command that saves the file puts both
  sheets back into their sorted order (see above); one that only reads
  it shows the rows sorted but leaves the file as it is.

- Format `node_id` as Text (Format > Cells > Text) before typing. This is
  why the project uses `odfpy` directly and not `pandas`: a hex node id
  like `1234567e8` is otherwise parsed as a float in scientific notation,
  silently corrupting the primary key.
- Run `mesh db verify` after every hand-edit. If it fails, see
  **Recovering from a bad hand-edit** below before doing anything else.
- `mesh db backup` before a risky edit; every save also writes a
  timestamped backup into a `backups/` directory next to the database
  (`data/backups/` for the default `data/nodes_db.ods` path) with a
  retention limit. Retention keeps the most recently created backups and
  never deletes the one just made: if the system clock is behind the
  newest backup's name (a Raspberry Pi without a real-time clock after a
  power cut), new backup names continue just after it, and a warning
  says so. Every write -- the database, each backup, the known-good copy
  and the pending-key file -- is flushed to disk before it takes its
  final name, so a power cut cannot leave any of them empty or torn.
  Before writing, `mesh` loads the new content back in memory and refuses
  to replace the database (taking no backup either) if it would not load.
  `mesh db backup` copies a database that does not load as it is, warns,
  and prunes nothing then.
  In a text cell, a carriage return (`\r\n` or `\r`) is stored as a line
  feed, and a control character or other code point a spreadsheet cannot
  hold (a lone surrogate, a non-character) as `�` (U+FFFD), on save and on
  load alike.
  When the database path is a symlink, the `backups/` directory sits
  beside the file the link points to, and everything in it (backups, the
  known-good copy, pending-key files) is named after that file, not the
  link: through a link `fleet.ods` -> `data/nodes_db.ods`, `mesh db
  backup --list` shows `data/backups/nodes_db-....ods`, the same list as
  through `data/nodes_db.ods` itself. Files an earlier version named after
  the link are still found through that same link, and age out or are
  replaced from there.
- Opening the database in LibreOffice Calc, resizing columns, and saving
  is safe. Every header cell carries its column's description as a
  built-in Calc comment (visible on hover); that comment is documentation
  only, and mesh writes it afresh on every save. A comment you add to a
  cell does not corrupt that cell's value, but it is not kept either:
  write anything you want to keep into the `notes` column instead — that
  value round-trips normally, like any other cell.
- The `notes` column is the only place in the file for your own content.
  Every save rebuilds the file from the `Nodes` and `Keys` columns alone,
  so mesh will not save over anything else: a sheet you added; a value in
  a cell right of a sheet's last column, however far down, including a
  column you gave a title in row 1; a comment you added (anywhere); a
  drawing, image, text box or chart; or a value a merge hid (inside or
  right of mesh's columns: mesh reads the merged cell and nothing it
  covers). A command that only reads the database loads it and warns,
  naming the sheet or cell (for example `Inventory.A1`, or just `Nodes`
  for a drawing), and `mesh db verify` reports it as an `extra_content`
  error. Every command that writes the database refuses it with exit code
  4 when it opens the file, before it changes anything or talks to a
  device: move what you want to keep into `notes` or another file, delete
  the rest, save, and run the command again. Or run the command with
  `--discard-extra-content`: it first copies the file as it is into the
  backup directory (pruning nothing), says what its save will delete and
  where the copy is, and its save then deletes that content (see
  [Content mesh does not keep](commands.md#content-mesh-does-not-keep)).
  An empty sheet, blank cells (formatted or not) and an empty merge do
  not count. `mesh db restore` still works, since it keeps the file it
  replaces as a backup. A column inserted between mesh's own columns, or
  one of them renamed or moved, is still a header error that every
  command refuses.

### Recovering from a bad hand-edit

Beyond the timestamped backups `mesh db backup`/`--retention` manage,
meshprovision keeps a single **known-good safety copy** — refreshed
automatically every time *any* `mesh` command successfully loads *or
saves* the database, read or write alike (only `mesh next`, which writes no
file, leaves it), not just when you remember to run `mesh db backup` yourself. It always lives next to the database itself,
in that database's own `backups/` directory (`data/backups/
nodes_db.known-good.ods` for the default `data/nodes_db.ods` path),
regardless of any `--backup-dir` a specific `db backup`/`db restore`
invocation used — two different databases that merely happen to share a
file name (for example two fleets each provisioned from a `nodes_db.ods`
in their own directory) never share this slot. It is a best-effort,
silent side effect: if it can't be written (a full disk, a
read-only-mounted backup directory), the command that triggered it still
succeeds normally.

Alongside the copy, a small `nodes_db.known-good.json` sidecar records
which database it was refreshed from and a content checksum. `mesh db
restore --known-good` checks this before touching anything: if the
sidecar is missing, names a different database, or its checksum no
longer matches (for example after a whole database directory was copied
or renamed), the restore is refused with an explanation, before the
confirmation prompt and without touching the live database. The escape
hatch is to restore by explicit path instead — naming a file directly is
itself your own verification, so it is never provenance-checked:
`mesh db restore <path to the copy> --yes`.

If a hand-edit breaks the file badly enough that it no longer loads at
all, the resulting error names the known-good copy's timestamp and the
exact command to undo the damage:

```
error: nodes_db.ods is not a readable ODF spreadsheet: File is not a zip file
Hint: A known-good copy from 2026-09-18T14:02:11Z is available. Run: mesh db restore --known-good
```

```bash
mesh db restore --known-good      # restores it, after the usual confirmation
mesh db verify                    # confirms you're back to a good state
```

A file damaged rather than hand-edited -- an interrupted copy, a sync
tool, one bad byte -- is refused the same way, naming the damaged part
(for example `content.xml is not well-formed XML at line 2, column
19383`). mesh refuses the whole file rather than loading the rows before
the damage and dropping the rest, so such a load never overwrites the
known-good copy.
A password-protected file (LibreOffice's "Save with password") cannot be
read at all: save it again without the password, and protect it with
file permissions or disk encryption instead.

`mesh db backup --list` also reports the known-good copy's timestamp and
provenance directly, so you can check how fresh and trustworthy it is
before relying on it. Because it is refreshed on every load, it is
normally very recent — but it is still only as good as the last database
state some `mesh` command actually saw, so a hand-edit that both breaks
the schema *and* happens between two edits with no `mesh` command run in
between will lose whatever changed since that last successful load, not
just the bad edit itself.

If you run with a non-default `--db-path`/`MESHPROVISION_DB_PATH`, `mesh
db backup --list` also notes when older backups are still sitting under
the pre-per-database `data/backups` (relative to wherever you happened
to run the command from). Those are never migrated automatically and
never offered for `--known-good` — they may belong to an entirely
different database that happens to share the same file name — so treat
that notice as a pointer to go check by hand, and restore one only by
explicit path.

## The shipped example

`data/nodes_db.example.ods` is a **reference file**, not a starting
point — `mesh init` deliberately creates an empty database rather than
copying it (see [`mesh init`](commands.md#mesh-init)). It ships three
fake nodes:

- `deadbe01` / `MT01` / "Meshtastic MT01" / `HELTEC_V3` — authorizes the
  `example-admin` admin key.
- `deadbe02` / `MT02` / "Meshtastic MT02" / `TRACKER_T1000_E`.
- `deadbe03` / `MT03` / "Meshtastic MT03" / `RAK4631` — deliberately
  provisioned with **zero** admin keys, to show that is a valid outcome.

They are in three example fleets, `town`, `mobile` (`quiet`) and
`hilltops` (`critical`), which the bundled `fleets.example.yaml` defines.

Keys: `deadbe01_pub`, `deadbe01_psk` and `example-admin_pub`.

Every key value is a 32-byte ASCII placeholder that spells out what it is
(base64-decode any cell and you get `EXAMPLE-KEY-DO-NOT-USE-000000001`),
so nobody can mistake it for live material. There is no private key: no
readable placeholder derives another one's public key, which `mesh db
verify` checks for every stored pair. `mesh db verify` on the example
reports no errors (the weak-key audit included); a test holds both the
shipped file and a freshly generated one to that. On a copy you made with
`cp`, it warns that the file mode is `0644` and should be `0600`: a real
database holds private keys, the example does not, so that warning is
expected there.

Regenerate it with:

```bash
python scripts/generate_example_db.py
```

All timestamps are pinned to `2026-01-01T12:00:00Z`, so `Nodes`/`Keys`
content is byte-identical across runs; only the zip entries' own mtimes
vary.
