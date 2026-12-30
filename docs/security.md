# Security

Part of the meshprovision docs — see the [README](../README.md). See also
[Firmware 2.8 and beyond](firmware-compatibility.md): on firmware 2.8 the
node id follows the public key, so every key written to a node gives it a
new id.

## Key generation

`X25519PrivateKey.generate()` from `cryptography` — exactly what the CVE
advisory itself recommends (`openssl genpkey -algorithm x25519 -outform
DER | tail -c32`). 32 raw bytes private + 32 public, stored as bare
base64 in the `Keys` sheet; a key read in also accepts the `base64:`
prefix the Meshtastic CLI uses in its own export format. Factory keys are
treated as compromised and regenerated.

## Write verification

After the settings transaction commits and the device reboots, every config
write is re-read and compared to intent; key writes are verified by reading
the public key back off the device (firmware issue #7449). An unconfirmed
write leaves the ODS untouched and exits non-zero.

## The admin-key model

Inbound only. The template's `admin_nodes` public keys are resolved from
the `Keys` sheet and written into the target's `config.security.admin_key`
(Python API: `security.adminKey`) — a `repeated bytes` field, capacity 3.
A non-empty `admin_nodes` is the node's whole admin key set: any other
admin key on the device is removed, and a named key that fails the audit
is left out, so if none passes the device ends up with no admin key. An empty `admin_nodes` keeps every
admin key the device already holds (only one that fails the weak-key
audit, below, is removed), so emptying the list never retires an admin:
name the admins that stay instead.

`admin_channel_enabled` is forced to `false`; the legacy admin channel is
never used anywhere in this project.

`is_managed` stays `false` unless the template opts in, **and** the
safety gate passes. The gate refuses lockdown unless all three hold:

(a) at least one authorized admin key has its **private** counterpart in
    the `Keys` sheet,
(b) none of the admin keys fail the weak-key audit,
(c) `--allow-lockdown` was passed explicitly.

The weak-key check in (b) is **not** lockdown-only. On every run,
regardless of `is_managed`, an admin key from `admin_nodes` that fails
the weak-key audit is excluded from the desired `admin_key` set, so
ordinary provisioning never writes a compromised admin key to a device.
Lockdown adds a stricter reaction on top of that exclusion: under
`is_managed=true`, a failing admin key hard-refuses the **whole run**
rather than quietly dropping the key.

`--allow-weak-admin-key` is deliberately asymmetric about those two
behaviors. It overrides the plan-level exclusion, letting an operator
authorize a flagged key on an unlocked device; it never overrides the
lockdown refusal. A device can never be sealed with `is_managed=true`
while a compromised admin key is authorized, flag or no flag.

Two findings are excluded even from the plan-level override: an
**all-zero** or **small-order** public key has no usable private
counterpart at all, so `--allow-weak-admin-key` (and `admin import
--allow-weak`) never authorizes one — that refusal is unconditional. A
known-*leaked* key from the blocklist file that is not also structurally
degenerate stays overridable, on the theory that the operator has
verified out-of-band that it is nonetheless the key they intend to use.

One hard interlock on top: `is_managed=true` with **zero** authorized
admin keys is refused outright — that combination locks the node with
nobody able to administer it.

And when `admin_nodes` lists keys and **every** one of them fails the
weak-key audit, the run is refused too (exit code 5,
`WeakAdminKeysRefusedError`), `is_managed` or not and `--dry-run`
included, before anything is written: excluding them all would authorize
none of the keys the template asks for and remove every other admin key
the device holds. The refusal names each failing `Keys` reference and its
audit finding, never the key itself. `--allow-weak-admin-key` lets the run
go ahead and authorizes the flagged keys, except that it never authorizes an
all-zero or small-order key, so a list of only those stays refused. When at
least one listed key passes, nothing changes: that key is authorized and
the others are reported as `resolved_admin_key_rejected`.

Whoever holds a radio whose key a node lists as an admin key can
administer that node over the mesh. Keep such a radio, a gateway for
remote work included, like a credential: revoking a lost one's key on
remote nodes takes a site visit (see
[`mesh remote`](commands.md#mesh-remote)).

### Rotating an admin node's key

A node whose recorded key is also an authorized admin key (named in
`admin_nodes`, or authorized on another node's `authorized_admin_keys`)
can never have that key silently replaced. Only a *template-managed*
node's `authorized_admin_keys` counts as that evidence — an observed
(adopted-but-not-enrolled) node's self-reported admin-key list is
untrusted and does not make a key admin-bearing, so it cannot block
remediation of it. `mesh provision`/`mesh admin
bootstrap` refuse outright — with `AdminKeyRotationRefusedError` — the
moment such a run would regenerate or adopt a new keypair for it, whether
that regeneration was forced (`--force-regenerate-key`), triggered by a
factory-default or missing-key state, triggered by the weak-key audit, or
an ordinary adopt of a device reporting a different public key than the
one on file. **There is no flag that overrides this refusal.** The device
cannot authenticate itself — the only proof of identity the protocol
offers is "it reports the private key we hold" — and a key *change* is by
definition the case where that proof is absent. Accepting one on the
strength of a command-line flag would let any device claiming an admin
node's id silently take over the fleet's admin key.

A legitimate rotation — a genuine key loss (firmware issue #7449) or a
deliberate replacement — instead goes through an out-of-band,
multi-step flow:

1. **Bootstrap a replacement admin under a new ref**, add it to
   `admin_nodes`, and provision the fleet so every node authorizes it
   too. Skip this step if a second admin is already in place.
2. **Remove the affected node's ref(s) from `admin_nodes`**, and
   re-point or overwrite every alias row that still holds its key (for
   example `ADMIN1_pub`, or an `observed-*` row from `mesh adopt`).
   `mesh admin list` shows only the configured and authorized admins, not
   every ref holding that material: `mesh db verify`'s warning
   `<ref> shares its public key with <refs> (alias for the same node)`
   names them all.
3. **Re-provision the fleet** so no node authorizes the old key any
   longer.
4. **Provision the affected node itself.** It is no longer admin-bearing
   at this point, so the regenerate/adopt it needed all along now
   proceeds normally. One exception: when `admin_nodes` named the node by
   its hex id, its own row still lists `<hex>_pub` in
   `authorized_admin_keys` (step 3 cannot rewrite the row of the node that
   is being refused), and that keeps it admin-bearing. Open the database
   in LibreOffice, delete `<hex>_pub` from that one cell of the node's own
   row in the `Nodes` sheet (keep the other `;`-separated refs), save, run
   `mesh db verify`, then provision it. The refusal itself has no override.
5. **Re-bootstrap it as an admin again**, if it should remain one, once
   its key is settled — this re-authorizes its *new* key, not the old
   one.

When the loss is on the *same* device (its old private key is gone, but
the device itself is still trusted and physically verified), steps 1–4
collapse to this:

1. **Verify the device in hand.** The fingerprint `mesh provision`'s
   refusal prints is `sha256:` followed by the first 8 hex digits of the
   SHA-256 of the raw 32-byte public key. Devices do not show it, so
   derive it from the base64 public key the device itself shows (without
   any `base64:` prefix):
   `printf %s '<public key>' | base64 -d | sha256sum | cut -c1-8`.
   If the refusal says instead that the reported key is already registered
   under another ref, this is not a key loss: the device holds another
   ref's keypair (a clone or an impostor), and the refusal gives no import
   command. Do not import it; see [Duplicate (cloned) keys](#duplicate-cloned-keys).
2. **Overwrite every label that holds the old key**, the node's own and
   every alias, in one command:
   `mesh admin import --overwrite --allow-alias <hex>=<public key> ADMIN1=<public key>`
   (just `--overwrite <hex>=<public key>` when no alias holds it). The
   refusal's own stderr message names the exact command, labels included.
3. **Re-run `mesh provision` on the device**, which then records its new
   key.
4. **Re-provision every node that lists any of those refs** (the import
   names them): until then they still authorize the lost key.

On firmware 2.8 and later, a device that lost its key also comes back
under a new node id, the one derived from its new key, so `mesh provision`
sees a node it does not know (FOREIGN), not a key change, and only the
device's names still tie it to its row. The plan warns
(`name_matches_active_row`) when its short or long name is an active
row's. A name proves nothing, since any board can carry it: make sure it
is the same physical board before moving the row. If it is, decline, run the `mesh db renumber OLD NEW --force` the warning
names (`--force` because no recorded key proves the new id), and re-run
`mesh provision`: the row, its keys and every admin key reference to them
move to the new id, and the re-run records the device's new key, or, when
the old key is an authorized admin key, refuses as above and names the
`mesh admin import --overwrite` to run. Accepting the plan instead enrolls
the device as another node and leaves the old row, with the key the
device no longer holds, authorized wherever it was. A replacement or a
different board should be enrolled as a new node, and the old row retired.

## CVE-2025-52464 and the weak-key audit

**"Repeated Public/Private Keypairs"**, CVSS 9.5, affects firmware
`>= 2.5.0` and `< 2.6.11`. Two root causes — vendor mass-flashing cloned
identical keypairs across devices, and an improperly seeded RNG pool on
some platforms. Impact includes decrypting DMs and impersonating a remote
administrator, which is precisely this project's threat model. Fixed in
2.6.11; 2.6.12 wipes known compromised keys.

The audit is layered; any hit marks the node `COMPROMISED` and forces
regeneration:

| Check | What it catches |
|---|---|
| `all_zero`, `small_order`, `repeated_byte`, `monotonic`, `low_entropy` | Structural checks on the key bytes |
| `consistency` | Recompute the public key from the private key and compare with what the device reports; a mismatch means corruption or a partial restore |
| `firmware_window` | A node reporting firmware in `[2.5.0, 2.6.11)` is treated as **presumptively compromised** regardless of the key's contents — unless the key is confirmed host-generated (see below) |
| `duplicate` | The public key matches another *node's* recorded key elsewhere in your `Keys` sheet; two of your nodes sharing a public key is the vendor-cloning bug; reported CRITICAL. Runs during `mesh provision` (see below) as well as `mesh db verify` |
| `blocklist` | The key appears in `data/known_bad_keys.txt` |

### What `data/known_bad_keys.txt` does and does NOT cover

It does **not** contain the keypairs affected by CVE-2025-52464 — **no
such list has ever been published.** This was verified during planning by
enumerating the complete file trees of `meshtastic/firmware` and
`meshtastic/Meshtastic-Android` and reading `NodeDB.cpp` and
`CryptoEngine.cpp` at tag `v2.6.12.9861e82`: the firmware's only duplicate
detection is the on-mesh advertisement check in `NodeDB.cpp` ("Remote
device has advertised your public key"), and the advisory itself
publishes no blocklist. The "compares against a hash of known duplicates"
claim in secondary reporting corresponds to nothing in the source.
Publishing such a list would also mean publishing live private keys for
nodes still in the field.

What **is** in it: the 7 canonical X25519 small-order/degenerate public
points from libsodium's `has_small_order()` blocklist in
`crypto_scalarmult/curve25519/ref10/x25519_ref10.c` — the all-zero point,
`0x01`-then-zeros, the two order-8 points, and `p-1`/`p`/`p+1`
(`p = 2**255-19`). Each carries a provenance comment, so the file is
auditable rather than a magic list. The same 7 values are also compiled
into `crypto/known_bad_keys.py:SMALL_ORDER_POINTS`, so they still apply if the
file is absent. A public key is compared with its top bit (bit 255)
cleared, as X25519 ignores that bit (RFC 7748; libsodium does the same),
so each point is also caught with that bit set, and a blocklist file
entry matches either form. The file was deliberately **not** padded with invented
entries — a padded blocklist gives false assurance, which is worse than
an honest short one.

Your effective controls against CVE-2025-52464 are therefore the
firmware-version window check and cross-node duplicate detection across
your own `Keys` sheet — **not** this file.

### Duplicate (cloned) keys

`mesh provision` runs the cross-fleet duplicate check on every run, not
only at `mesh db verify` time: the device's reported public key is
compared against every *other* node's recorded `<hex>_pub` row (never
this node's own row, and never a `mesh admin bootstrap --ref` label alias
or a `mesh adopt`-minted `observed-*` ref — those are legitimate aliases
of the *same* key, not a clone, and comparing against them would produce
a false CRITICAL on every bootstrap). A match marks the node
`COMPROMISED` and forces regeneration, exactly like any other finding in
the table above — unless the matched ref is itself an authorized admin
key, in which case `mesh provision` refuses outright (there is no flag
that overrides this; see ["Rotating an admin node's
key"](#rotating-an-admin-nodes-key)) rather than silently minting a new
keypair for an admin-bearing node.

The `Keys` sheet only knows our own nodes. `mesh provision`, `mesh admin
bootstrap` and `mesh adopt` therefore also run the [mesh key
check](commands.md#mesh-key-check): the device's public key is looked up in
the key data `mesh network` stored for our regions (refreshed first when more
than a week old, unless `--no-fetch`). Another node id heard with the same
key at the same time as the device's own id, or alternating with it, or any
other id active in the 12 hours before the data was fetched, is a mesh
**clone**, the CVE-2025-52464 failure mode on hardware outside our fleet:

- an ordinary node's key is regenerated (`regenerate_reason` says the key is
  advertised on the mesh by another node id);
- a node that backs admin keys is **only warned about**, never refused and
  never re-keyed: a public key is public, and anyone can replay a node-info
  packet carrying it, so mesh evidence alone must not be able to force an
  admin key rotation (or block provisioning). If the clone is real, rotate
  the key as ["Rotating an admin node's key"](#rotating-an-admin-nodes-key)
  says;
- `mesh adopt` only warns: it records what the device holds, and the next
  `mesh provision --enroll` regenerates the key.

The `Keys` sheet duplicate above keeps precedence. A key not seen elsewhere,
or not checked at all (no stored data, `--no-fetch` on old data, a failed
fetch: each said in a line), is **not proof of a clean key**: only nodes
whose node info travels on the default channel advertise their key in a
form lorastats can see, and a clone heard after the data's last fetch is
not seen. `mesh health` sums up the same findings for the whole fleet (a
`Keys:` line) without changing its exit code.

### The firmware-window check converges once meshprovision generates the key

The CVE is a *device-side* RNG failure: firmware in `[2.5.0, 2.6.11)` may
generate a weak key **itself** (on first boot, or on-device key
regeneration). It says nothing about a key meshprovision generated on
the host and pushed to the device — that key never went through the
device's RNG, so the vulnerability never applied to it, whatever
firmware the device happens to report.

`Keys.origin` records how each row's material was obtained:
`generated` (this host minted it, e.g. `mesh provision
--force-regenerate-key` or a factory-node's first provision),
`captured` (read back from an already-provisioned device — `mesh
adopt`, or the firmware issue #7449 recovery path), or `imported`
(`mesh admin import`). A blank cell means unknown provenance — a row
written before this column existed, or one whose origin was otherwise
never recorded.

On every run, `mesh provision` checks whether the node's own recorded
public *and* private key material both still match what the device
reports, and whether that row's `origin` is `generated`. Only then does
the firmware-window finding get suppressed (logged at `WARNING`
instead) — the `origin` label alone is never enough; the private key
material must actually still derive the recorded public key, so a hand
edit or a stale row cannot silently disable the check. Every other
finding (blocklist, structural weakness, `duplicate`) still applies in
full regardless.

Without this check, a node on CVE-window firmware would have its key
regenerated — and be rebooted — on **every single** `mesh provision`
run, even for a key meshprovision itself had just generated the run
before. With it, a second, unchanged run converges: no key regeneration,
no reboot, no database write, once the key's `generated` origin is on
file. A **legacy** node whose key predates the `origin` column, or whose
key was `captured`/`imported` rather than `generated`, still regenerates
on every run while its firmware stays in the window (fail-safe: unknown
or device-sourced provenance is never trusted) — the practical fix is to
upgrade its firmware to `>= 2.6.11`, which takes it out of the window
entirely.

Format and extension path: base64, one key per line, `#` comments. If the
community ever publishes a real list, merge it with no code change:

```bash
python scripts/update_known_bad_keys.py --source new_keys.txt --comment "provenance"
```

(also supports `--dry-run` and `--check`). Public keys only — never feed
it private key material. It prints the file it compares against and, after
a merge, the file it wrote. Without `--target` it updates
`MESHPROVISION_KNOWN_BAD_KEYS`'s file, else the checkout's
`data/known_bad_keys.txt` (or `./data/`'s); it never looks next to the
database. When `mesh` is installed with pipx, or the database's directory
has its own `known_bad_keys.txt`, that is not the file `mesh` reads (see
the search order below), so pass the one it does:

```bash
python scripts/update_known_bad_keys.py --source new_keys.txt --comment "provenance" \
    --target <database directory>/known_bad_keys.txt
```

**Search order.** The file is looked for, in order: the path in
`MESHPROVISION_KNOWN_BAD_KEYS` (if set — an unresolvable override path is
an error, not a silent fall-through); next to the configured database
(`<db_path's directory>/known_bad_keys.txt`, so a `--db-path`/
`MESHPROVISION_DB_PATH` pointed anywhere still finds an operator's own
list regardless of the current working directory); the installed
package's own `data/` (only if the file is ever vendored there);
`<repo root>/data/` (a checkout run from source); `./data/` relative to
the current working directory. Only the first candidate that exists is
used — the rest are not merged in. If none is found, this is logged at
INFO (not an error): the audit still runs against the 7 built-in
small-order points.

### Network-wide key scan

`mesh network keys` (see [Commands](commands.md#mesh-network-keys)) looks
beyond our own `Keys` sheet: it reads the public key every node of a
lorastats region advertises in its unencrypted node info and reports our
keys on other ids, other keys on our ids, weak keys (the audit above, with
the effective blocklist) and keys shared by several ids. A shared key is
classified so as not to cry wolf:

- **clone** (critical): two ids holding one key were heard at the same time
  (in a common UTC hour, with overlapping first-to-last sightings), or the
  sightings alternate between them (A, B, A). Two devices using one
  identity at the same time is the CVE-2025-52464 vendor-cloning signature;
  a hand-over cannot produce it (an old id last heard at 10:05 and a new one
  first heard at 10:40 share the hour, not the time).
- **migration** (info): firmware >= 2.8 derives the node id from the key
  (`node id = crc32(public key)`, NodeDB `createNewIdentity()`), so a node
  upgraded to it appears under a new id with its old key. Exactly one id
  holding the key is derived from it, and every other one was last heard
  before it first was. For one of our nodes' database key, our node must
  have been heard before (in the 30 days stored, whatever `--days`):
  heard nowhere, its key on its derived id is critical, since a clone
  looks the same, and the line names the command. For one of our nodes,
  move its database row with `mesh db renumber OLD` (see
  [Firmware 2.8 and beyond](firmware-compatibility.md#node-identity-the-node-id-follows-the-key)).
- **hand-over** (warning): otherwise, ids one after another -- a backup
  restored onto new hardware, a node re-flashed with its old key.

The evidence is when each id was first and last heard with the key and the
newest 168 distinct hours it was heard in (a week's worth), kept for 30
days, so a migration last week is still recognised. Only nodes on the default
channel can be seen. Keys are stored and shown as digests only (a 64-bit
SHA-256 prefix in `keys.json`, the usual 8-digit fingerprint on screen),
never as key bytes. The scan reads what nodes broadcast in clear; findings
about other people's devices are for telling their owners, and the tool
never contacts anyone. Only a critical finding involving one of our nodes
makes it exit `6`.

## Secret hygiene

- Nothing raw is ever logged or printed. Secrets are wrapped in
  `SecretBytes`, whose `repr`/`str` render `<redacted:sha256:ab12...>`,
  and a structlog processor scrubs event dicts as the last step before
  rendering. A unit test asserts no raw key material reaches log output.
- At `-vv`/`-vvv` the `meshtastic` and `bleak` libraries log raw frames
  and protobuf text. Any of their records that may hold key bytes (a
  bytes literal, an escaped byte string, a secret field name such as
  `private_key`, `wifi_psk`, `password`, the screen-lock `pin_code`, the
  lockdown `passphrase` or a `channel_url` in snake_case or camelCase, a
  `payload:` field, a run of 64 or more hex digits, a
  `TORADIO`/`FROMRADIO` frame line) is replaced by a one-line `record
  withheld` notice.
- Tracebacks use a plain formatter, never rich's `show_locals=True`, so a
  crash cannot dump local variables holding key bytes into the log.
- The 6-digit BLE PIN is treated as a secret like any other.
- A TCP connection (`--host`) is not encrypted. The device reports its
  whole security section to the connected client, private key included
  (firmware 2.6 through 2.8), and a key write sends the new private key:
  over TCP both cross the network in clear, as do every admin message
  and the config reads. Use USB or BLE, or a network segment you trust.
- `mesh adopt`'s `--show-admin-keys` is the one deliberate, narrow
  exception: it prints raw base64 public key material, and only for an
  admin key the device reports that isn't yet in the `Keys` sheet. It is
  off by default; without it, an unregistered admin key is reported by
  fingerprint only, in both human and `--json` output.
- `mesh adopt --from-backup`'s report follows the same rule as a
  live-device adopt: the node's own keypair and any decoded channel PSK
  are never rendered raw, in human or `--json` output — only fingerprints
  and a weak-key-audit summary (see [`mesh adopt`](commands.md#mesh-adopt)).
  The **input file itself** is a different matter — see the table below.

## Sensitive vs example files

| Path | Tracked in git? | What it is |
|---|---|---|
| `src/meshprovision/examples/env.example` | tracked, ships in every install | Variable names only, no values. `MESHPROVISION_CONTACT` ships empty. `mesh init`'s source for `.env`. |
| `.env`, `.env.*` | IGNORED | Your real environment, including your contact address |
| `src/meshprovision/examples/template.example.yaml` | tracked, ships in every install | Example template, generic `MT{n}{n}` naming. `mesh init`'s source for `config/template.yaml`. |
| `config/template.yaml` | IGNORED | Your operational template |
| `src/meshprovision/examples/fleets.example.yaml` | tracked, ships in every install | Example fleets with invented names |
| `config/fleets.yaml` | IGNORED | Your fleets, if you have any. Beside a template elsewhere (`--template-path`) it is **not** necessarily covered by this repo's `.gitignore` |
| `data/nodes_db.example.ods` | tracked | Fake nodes, ASCII placeholder "keys" |
| `data/nodes_db.ods` | IGNORED | Your real database — contains live private keys and BLE PINs |
| `data/backups/` | IGNORED (except `.gitkeep`) | Timestamped database backups, plus the single `nodes_db.known-good.ods` safety copy and its `nodes_db.known-good.json` provenance sidecar (same directory, same `0700`/`0600` treatment, same ignore rule — see [Recovering from a bad hand-edit](database.md#recovering-from-a-bad-hand-edit)). This is the default location for the default `data/nodes_db.ods` path only — a non-default `--db-path`/`MESHPROVISION_DB_PATH` gets its own `backups/` directory next to *that* file, which is **not** necessarily covered by this repo's `.gitignore`. For a symlinked database path, both the directory and the file names follow the file the link points to |
| `data/known_bad_keys.txt` | tracked | Public small-order X25519 points; no private material |
| `.cache/` and the platform cache dir | IGNORED | HTTP TTL response cache, plus the `mesh health` and `mesh network` histories (counts, key digests, no key bytes; see [Configuration](configuration.md)) and the replies stored with `mesh dm import`, `mesh dm listen` and `mesh dm ask`, `seed`, `seed-stop` or `install` with `--transmit`, and `mesh probe` (all but the first also store a private message a person at the node sends to the gateway), which hold node ids and names: share one only as `mesh dm fixture` writes it, once you have read it |
| A Meshtastic app `.cfg`/`.yaml`/node-db `.json` backup (for `mesh adopt --from-backup`) | never tracked; not covered by `.gitignore` since it can live anywhere | A `.cfg`/`.yaml` profile carries the node's **private key** and, when set, a channel PSK, both in clear — treat it exactly like `data/nodes_db.ods`. Keep it outside the repo, or under a path your own `.gitignore` already excludes |
| `*.key`, `*.pem`, `secrets/`, `*.log`, `logs/`, `*.ods.bak` | IGNORED | Never commit |

This is enforced by three independent layers: (1) `.gitignore`, (2) the
`detect-secrets` pre-commit hook (CI runs it over every tracked file), and (3)
`tests/unit/test_no_tracked_secrets.py`, which shells out to
`git ls-files` and fails CI if any sensitive pattern is ever tracked,
catching `git add -f` bypasses that `.gitignore` alone would miss.
