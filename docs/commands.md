# Commands

Part of the meshprovision docs — see the [README](../README.md).

This is the reference: every command and flag. For the usual jobs, step by step,
see the [Cookbook](cookbook.md).

The toolkit installs **one** console script, `mesh`. **Global options go before the
subcommand** — for example `mesh --no-cache status --json`, not
`mesh status --no-cache`. Every command and subcommand supports
`-h`/`--help`.

**Output contract:** STDOUT carries only what a script reads: `--json`
documents, the `mesh status`, `mesh health` and `mesh network` reports,
the `mesh remote diff --dry-run` report, those of `mesh dm ask`, `seed`,
`seed-stop` and `install` with `--dry-run`, that of `mesh probe` without `--transmit`,
`--dry-run` change lines and the
`mesh db backup --list` listing. Logging, prompts, warnings and errors go
to STDERR, and so does the human-readable result of `mesh init`, `mesh db list`, `mesh fleet list`,
`mesh fleet firmware`, `mesh next`, `mesh ota inspect`, `mesh dm show`, `mesh dm fixture`, `mesh dm listen`,
`mesh dm seed-status`, `mesh dm progress`, `mesh dm ask`, `seed`, `seed-stop` and `install` with `--transmit` once
they have sent the command, `mesh probe --transmit` once it was allowed to send,
`mesh admin list`, `mesh db verify`
and `mesh template validate` (with `--json`, their document goes to
STDOUT). So `mesh status --json | jq .` never needs filtering. A STDERR
that closes mid-run (`mesh provision --yes 2>&1 | head`) never stops a
write in progress: its remaining messages are dropped and the run, device
writes and database save included, finishes. Two things still fail: a
command whose result is printed on STDERR (those above, `mesh adopt
--dry-run` and `mesh peers` without `--apply`) exits `1` when it could not
print it, and a confirmation, prompt or choice refuses with exit code `5`,
as `--non-interactive` does, since nobody can see it. A STDOUT that cannot
be written fails the command with exit code `1`, also when its reader
closed the pipe: `mesh network graph | head -1` exits `1` when `head` is
gone before the whole report is written, and with the report's own code
(`3`, say) when a short one was written in time. `mesh provision` checks
STDOUT before any device write, when it prints the plan. A command
that stops on an error prints nothing on STDOUT, `--json` or not; the
error goes to STDERR and the exit code says which kind it was (see
[Exit codes](#exit-codes)). The exception is the confirmation:
`mesh provision`, `mesh admin bootstrap` and `mesh adopt` print the plan
(the `--json` document, or the change lines) before they ask, so a
non-interactive run without `--yes` prints it and then refuses with exit
code `5`, having written nothing. A non-zero exit code that reports findings
comes after the document: `2` or `4` from `mesh next` when a file of the setup does not load, `7` from `mesh status` and `mesh health`, `3`
(no data for any selected region; STDERR says so), `6` and `7` from
`mesh network`, `4` and `6` from `mesh db verify`, `6` from `mesh ota
inspect`, `5` from a `mesh remote
diff --dry-run` or `mesh dm ask`, `seed`, `seed-stop` or `install` refusal, from their `--transmit` without a reply or a key conflict in [`mesh probe`](#mesh-probe), and from `mesh peers` when a change failed or did
not survive the read-back, `2` from `mesh admin list` for a template admin
missing from `Keys`.

### How a node is named

Node ids are 8 hex digits (`deadbe01`), the form nearly every example here uses.
`!deadbe01` works too, but quote it in a shell (`'!deadbe01'`): bash reads
an unquoted `!` as history expansion.

Where a command takes a node that is in the database (`NODE`, `--gateway`,
`mesh status --node`), its **short name** works as well, except for the five commands named
below. mesh says on STDERR which node it took:

```text
$ mesh dm show HILL
Node name 'HILL' is !deadbe01.
...
```

- What reads as an id is an id, never a name: 1 to 8 hex digits, also after `0x`, or a decimal number. A node
  whose short name is `BEEF`, `be01`, `1234` or `0x1` is named by its id only. Type `be01` all the same, and mesh
  says that this id is not in the database, and which node comes close.
- The whole short name has to match; upper and lower case are the same. The long name does not
  count, nor does a part of a name. For those the error names the node that comes close.
- A name that two rows have is refused with exit code `2` and both ids. An archived row counts
  too, and a name that only an archived row has is refused as well: use the id.
- **Names are for reading and asking, ids for sending firmware and for retiring or moving a node.** `mesh dm seed`,
  `mesh dm seed-stop`, `mesh dm install`, `mesh db forget` and `mesh db renumber` take ids only, for the gateway too, and are
  suggested with ids. With the wrong node the first three could leave it without working firmware, and no
  command takes back what `mesh db forget` archived. `mesh db renumber` moves a row and its keys to another id.
- A name can move: when a node was renamed and another one has its old name now, an old command
  that you paste again acts on that other node, so read the line that says which node it is. You need not
  have changed the name yourself: `mesh probe` writes the one a node answers with to its row.
- `mesh fleet add`, `mesh adopt --node-id`, `MESHPROVISION_GATEWAY`
  and the template take an id only.
- The commands that `mesh next` and the `Next:` lines suggest use the short name if it leads back to that
  one node and needs no quotes: up to 24 letters, digits, `.`, `_` and `-`, at least one letter or digit, and
  no `-` at the start.
  For any other node they use the id. `--json` always has the id.

Tables fit the terminal width, or 80 columns when the output is piped:
long cells wrap or are cut with `…`, though node ids are never cut (nor
`mesh health`'s verdict and importance, or, at 80 columns or more,
`mesh admin list`'s refs and fingerprints, which wrap instead; no cell of
`mesh fleet firmware` is cut, and at 80 columns or more its versions stay on
one line; a narrow
`mesh health` table leaves out its metric columns first, and its
importance below about 60 columns). Set
`COLUMNS` (for example `COLUMNS=200 mesh db list`) for wider tables, or use
`--json` for everything. Messages on STDERR are never wrapped, so a path
or a command in them stays on one line for copying.

## Global options

| Option | Meaning |
|---|---|
| `--log-level` | Logging verbosity (default: `MESHPROVISION_LOG_LEVEL`, else `WARNING`) |
| `-v`, `--verbose` | Increase log detail; repeatable. `-v`: this tool's own logs (`INFO`). `-vv`: `DEBUG`, plus `meshtastic`/`httpx`. `-vvv`: also `bleak`/`httpcore`/`urllib3`. An explicit `--log-level` overrides `-v` |
| `--db-path` | Override the ODS node database path |
| `--template-path` | Override the provisioning template path |
| `--cache-ttl` | HTTP response cache time-to-live, in seconds |
| `--no-cache` | Bypass cache reads; responses are still written back to the cache |
| `--force-refresh` | Alias for `--no-cache` |
| `--non-interactive` / `--interactive` | Turn every prompt into an error |
| `--env-file` | Explicit `.env` file to read instead of searching upward from the CWD. Must exist (except for `mesh init`, which creates it); a missing file is an error rather than a silent fall-back to the defaults |
| `--no-hints` | Do not say what to do next after a command (see [Next steps](#next-steps-hints)); also `MESHPROVISION_NO_HINTS=1` |
| `--version` | Print the version and exit |
| `-h`, `--help` | Show help and exit |

`--non-interactive` is auto-enabled whenever stdin is not a TTY, and it
turns every prompt into an error — which is what makes `mesh` cron-safe
(see [Running from cron](#running-from-cron)).

A `mesh` command named in a hint or message (`Run: mesh db restore
--known-good`, `mesh init`'s next steps) repeats the `--env-file`,
`--db-path` and `--template-path` given on the command line, so running
it acts on the same files; values from the environment or `.env` carry
over by themselves and are not repeated.

## Next steps (hints)

When a command is done, most of them say what to do next, in a block that
starts with `Next:` at the end of STDERR. For example, a node that has
received a whole firmware image:

```text
$ mesh dm ask deadbe01 ota --gateway deadbe0a --host 192.0.2.10 --transmit
...
Next:
  - deadbe01 holds all of 2.8.4.2612281054. Wait 60 s, then install it. It reboots and is gone for about a minute. mesh first asks you to type its short name:
      mesh dm install deadbe01 --gateway deadbe0a --host 192.0.2.10 --transmit
```

The same command while that node still sends an image to another one:

```text
Next:
  - deadbe01 has sent 48 of 277 parts (17 %), about 25 h more at 9.0 parts per hour. Ask again in about 3 h:
      mesh dm ask deadbe01 ota --gateway deadbe0a --host 192.0.2.10 --transmit
  - Both ends of the transfer and the time left, without the radio:
      mesh dm progress deadbe01
```

- There are at most three, built from what just happened, with the nodes,
  the gateway and the transport options as you typed them, quoted for a shell. A node you did not
  type gets its [short name](#how-a-node-is-named) where that is safe. A
  word in angle brackets, such as `<GATEWAY>`, is one mesh does not know:
  replace it, brackets included.
- A hint runs nothing. Where mesh cannot tell whether a command is allowed, it
  names the `--dry-run`, which says so. A later run can still be
  refused: nodes and databases change.
- There is no block when nothing is left to do, and none after a refusal, whose message
  names the remedy itself. Two results with a non-zero exit code have one: a command
  of `mesh dm` that nobody answered, and `mesh db verify` when all it misses is
  the key of an admin label. `mesh status` and `mesh health` print theirs before
  they exit `7`; a `mesh status` that exits `0` has none.
- After `mesh dm seed`, `seed-stop` and `install` the commands to go on with are only in the
  block. With `--json` or `--no-hints` the sentence about the answer names them.
- STDOUT never has it, and with `--json` there is none at all. To switch it off, put
  `--no-hints` before the subcommand (`mesh --no-hints status`), or set
  `MESHPROVISION_NO_HINTS=1` in the environment or in `.env`. That also
  leaves out the list `mesh init` prints after it created files.
- For everything that is open, not only what follows the last command: [`mesh next`](#mesh-next).

## `mesh next`

```bash
mesh next                      # what to do now, the most urgent first
mesh next --all                # every item, not only the first 7
mesh next --fleet hilltops     # the setup, and the nodes of one fleet
mesh next --json
```

Goes through everything that is stored and lists what is open: one line that says why, and
the command to copy.

```text
$ mesh next
What to do now, by what is stored here; no node was asked.
  Stored: newest answer of a node 30 min ago (deadbe02); no health history; database changed 2 h ago.
  To refresh that: `mesh health` (from the web), or `mesh dm ask NODE ota --gateway GW --transmit` (over the radio).
1. deadbe02 holds all of 2.8.4.2612262108. Installing it reboots the node. See first whether that is allowed:
      mesh dm install deadbe02 --gateway deadbe0a --dry-run
```

A command names a node by its [short name](#how-a-node-is-named) where that is safe, the line above it by
its id. One that sends or installs firmware, as here, or archives or renumbers a node has ids only.

**It is offline and read-only.** It asks no node and no website, writes no file, not even the
known-good copy of the database, and charges no airtime. So it cannot know what changed since:
the second line says how old its newest facts are.

| Order | `kind` | Listed when |
|---|---|---|
| 1 | `setup` | A file of the setup is missing or does not load, the airtime journal cannot be read, the contact address is not usable, `mesh db verify` would report an error, or there is no active node yet |
| 2 | `transfer` | A transfer started with `mesh dm seed` runs (ask when it is time to, until then `mesh dm progress`), its sender was busy, or it ended and the receiver neither answered since nor runs that version or a newer one. A transfer you stopped is not listed |
| 3 | `install` | A node of yours said that a whole image waits that is newer than what it runs, or was asked to install one and has not said what it runs since |
| 4 | `critical` | A node watched as [`critical`](#watch-levels) was last heard longer ago than `mesh status` allows it, or the image it received failed its check |
| 5 | `firmware` | A node is behind the newest nightly fork version in the database and one with the same build could send it, or a node's newest `ver` reply, or a later `ota` reply about an installed image, states something else than its row (`mesh dm record`; only its `--dry-run` when the row has a newer version, nothing proves who sent the reply, or mesh cannot read all of it, and it says which), or a node holds a newer image as `installed` and nothing shows that it runs it (ask it for `ver`; it is not told to get an update until that or a later website report settles it), or a website gave another version in the last 7 days that mesh left out because the node answered later. One transfer at a time |
| 6 | `fleet` | Nodes without a fleet and a watch level: your own when `fleets.yaml` has a fleet for them, observed ones always |
| 7 | `admin_key` | An admin label of the template has no key |
| 8 | `database` | For 14 days mesh noted no news of your nodes, by a website, an answer or a connected device. It names [`mesh db scan`](#what-a-device-has-heard). Not with `--fleet`, and not with `MESHPROVISION_NO_AUTO_RECORD=1`, as then nothing is noted. Or nodes you could ask over the radio with [`mesh probe`](#mesh-probe): their row lacks a name, the hardware model or the position, nothing ever confirmed it, or `mesh db scan` saw another name or model since |

- **Commands of `mesh dm` are planned first**, by [the same rules](#planning-a-command) as the
  command itself, with every node of the database that has a key as the gateway. One that may send
  it is filled in; for several it is `<GATEWAY>` and the text names them. Which of them is
  connected mesh cannot know. The `--dry-run` form is named.
- **`mesh probe` is planned first too.** Only as many nodes are named as it would ask together now, and
  the command is its dry run. The gateway is the one of `MESHPROVISION_GATEWAY`, else the one you
  used last, else a node of yours. One question settles it: a node that has no position is not named again once it
  answered and that was recorded. A node that got the question is not named for 12 h. An empty firmware version is no
  reason, because only a build with LoRaOTA tells it over the radio.
- **What would be refused now is not named.** The text then gives the reasons, as in the table of
  refusals, and the command shows what is stored instead. Other rules can still refuse later.
- **What a node runs** is what its row says, or its own answer to `ver` or `ota` if that is newer than
  the row's `last_updated_ts` and than a version mesh recorded [by itself](#what-mesh-changed-by-itself)
  since. `installed` in an answer to `ota` counts only under the rules by which mesh
  [records it](#mesh-dm). A note of an old transfer never leads to sending an older version. When every possible
  sender said that its image is no update, the list says so, and how old the answer is: one over
  24 h old, or older than the sender's row, leads to asking again.
- **`Nothing to do`** goes by what is stored. When even the newest of that is over 24 h old, the
  line says how old it is.
- One question to a node is listed once, for its most urgent reason.
- A transfer or install started from the phone app has no note, so it is not listed.
- With the template or the database missing or broken, only the setup is listed.

| Option | Meaning |
|---|---|
| `--all` | List every item. Without it the list ends after 7 with `and N more` |
| `--fleet` | Only what is about the active nodes of this fleet, or the setup and admin keys (repeatable). An unknown name is refused with exit code `2` |
| `--json` | Emit JSON, with every item |

`--json` prints `generated_at`, `stored` (`answer_at`, `answer_node_id`, `health_at`, `database_at`,
`compared_at`, each or `null`), `setup_loads`, `partial` (whether a missing or broken file kept it from looking at
the nodes) and `items`, in order, each with `kind`, `node_id`, `target_id`, `text`, `command` (`null`
for a step outside mesh) and `blocked_by` (the codes by which mesh would refuse the radio command now).
A new `kind` may be added.

The exit code is `0`, also with things to do. When the template or `fleets.yaml` does not load it is
`2`, for the database `4`; the list is printed first and starts with that.

## `mesh init`

Creates whatever first-run artifacts (`.env`, `config/template.yaml`,
`data/nodes_db.ods`) are still missing. Prompts for
`MESHPROVISION_CONTACT` — the one value with no default — unless
`--contact` is given; with a `.env` already there, `--contact` is ignored
with a warning (edit the file instead). Only ever creates what is missing,
so it is safe to re-run. The database is created empty via the same
schema-writer `mesh db restore` uses, **never** copied from
`data/nodes_db.example.ods`, which carries fake illustrative rows.

Any `mesh` command run interactively offers this same wizard whenever
setup is incomplete, before the command it was actually asked to run gets
a chance to fail with a "file not found" error. That offer never fires
for a help-only invocation, for `mesh init` itself, for `mesh next`, or when
`--non-interactive`/a non-TTY stdin applies — a non-interactive run with
missing setup keeps failing exactly as it always has, with the same hint.

```bash
mesh init                                      # prompts for everything missing
mesh init --yes --contact YOUR_EMAIL           # fully scriptable
mesh init --json                               # machine-readable summary
```

| Option | Meaning |
|---|---|
| `-y`, `--yes` | Create every missing file without asking |
| `--contact` | Value for `MESHPROVISION_CONTACT` (your own email address or `http(s)://` URL); skips the prompt |
| `--json` | Emit JSON instead of human text |

`--json` prints `created`, `present` and `declined` (lists of paths) and
`notes` (a list of strings, for example a `.env` without a contact), the
same four keys whether or not anything was missing.

Without `--json`, the summary goes to STDERR: with STDERR closed,
`mesh init --yes --contact ...` still creates the missing files but then exits `1`,
having reported nothing (see the output contract above). Re-run it, or use
`--json`, to see what is there.

## `mesh provision`

Connects over Serial/BLE/TCP, classifies the node as `FACTORY` /
`PROVISIONED` / `FOREIGN`, builds and prints an exact change plan, and
(unless `--dry-run`) applies it and records the result.

A node with no recorded key that reports a valid keypair has that
keypair recorded (`origin=captured`), not regenerated; a key already
registered under another ref is refused, unless that ref is the one
being bootstrapped with `mesh admin bootstrap --ref`.

Bluetooth is always planned on with a fixed PIN (`bluetooth.enabled=true`,
`mode=FIXED_PIN`): the row's `ble_pin`, or a new random 6-digit PIN
(100000 to 999999, never a leading zero) for a row without one. The template has no setting to leave Bluetooth off or in
another pairing mode.

**Maintenance warning.** Applying a plan writes the device's
configuration and reboots it. Before asking for confirmation (and also
with `--yes`, `--json` or `--non-interactive`), a non-empty plan is
checked against what [`mesh network`](#mesh-network) last stored: when, in
the 24 hours before a region's last fetch (at most 48 hours ago), the
node's [impact level](#mesh-network-impact) was `medium` or `high` -- every
other node counting, ours included -- one warning goes to stderr, for
example ``warning: !deadbe01 carried 100.0% of Zachód's stored relayed
traffic in the 24 h before 2026-11-01 01:30; 1 node(s) used it as their
only first hop; 1 node(s) and 1 gateway(s) got at least half of their
relayed receptions through it. Applying this plan reboots it. See:
`mesh network impact deadbe01` ``. It judges the stored traffic alone: the
region's node list is not stored, so a relay byte can resolve differently
than in `mesh network impact`, which asks for it (and has its own
`--days`). It asks nothing (no request, no contact), changes
nothing else (the prompt, `--yes` and the JSON on stdout stay as they
are), says nothing on `--dry-run`, for an empty plan or one that only
writes `default_channel` (which applies without a reboot), without a recent
store or when the node carries little, and any problem reading the store
just leaves it out. `mesh admin bootstrap` runs the same pipeline and
gives the same warning. When the plan writes a new node key and the
device runs firmware >= 2.8, it ends `Applying this plan reboots it and
changes its node id (firmware >= 2.8 derives it from the new key)`.

**Firmware >= 2.8: the node id follows the key.** Firmware 2.8 sets the
node id to `crc32(public key)` at every boot and after every key change
(see [Firmware 2.8 and beyond](firmware-compatibility.md)), so a plan that
writes a new node key (a FACTORY node, `--force-regenerate-key`) brings the
device back under a new id after its reboot. The plan says so in advance
(warning code `node_id_changes`, for a parseable firmware version >= 2.8).
The final verify then accepts the new id only with both proofs: it is
exactly the id derived from the public key this run wrote, and the device
holds this run's private key (a secret that exists nowhere else); the
verify then runs as usual and, when everything is confirmed, the database
follows the node: its row, key rows and key references move to the new id
as `mesh db renumber` would move them (with a `node id was !OLD until
<date>` note), a first provisioning is recorded under the new id with the
same note, and the region memo entry and the `mesh health` history move
too (as with `mesh db renumber`). It prints `Node !OLD now
reports !NEW (firmware >= 2.8 derives the node id from the public key);
the database follows it.` When the template's `admin_nodes` names the old
id, it adds `Your template's admin_nodes names OLD, this node's id before
the renumber: change it to NEW, ...`: until then `mesh db verify` and every
`mesh provision` refuse the entry, which names no key row any more. A
`mesh admin bootstrap --ref OLD` that renumbers the device this way files
its keys under `NEW` only and reports `NEW` as its `ref`; its plan-time
note says so. When the new id is proven but another field is
not confirmed, the database is not updated and this run's keypair stays in
its pending file under the old id. For a node with a row the line says
the database was not updated and names `mesh db renumber OLD NEW`, which
moves the row and the pending keypair, to run before `mesh provision`
again (the next `mesh provision` alone is refused, see below); for one
without a row (a first provisioning) it says the next `mesh provision` of
the new id finds this run's keypair by its key. Any other id is still a
stop: a device holding our key under another id, or reporting the derived
id without our private key, ends FAILED with the database not updated. A fresh key
whose derived id would be reserved (below 10, or the broadcast address),
another row's or a key row's owner is drawn again (up to 16 times)
before anything is sent. If the new id already has a row, nothing is
saved (exit code 4).

**Firmware before 2.8: other nodes keep the old key.** Older firmware
keeps the node id when the key changes, and a node that already holds a
public key for that id never replaces it from the node's announcements,
so its direct messages and remote admin to the re-keyed node fail (seen
in the firmware simulator at 2.6.13 and 2.7.26). A plan that writes a
new node key to a device reporting a parseable firmware version below
2.8 says so (warning code `peers_keep_old_key`) and names the expected
remedy: on each node that knew the old key, run `meshtastic
--remove-node '!ID'`, then `mesh peers`, which adds the node again with
the key from the database. That remedy is read in the firmware source
only; it has not been tried on a device or in the simulator.

**Transport selection priority:** `--port` > `--ble-address`/`--ble-scan`
> `--host` > auto (serial first; exactly one port is auto-used, zero
ports offers BLE then a TCP host prompt, several ports prompts).
`--interface {serial,ble,tcp}` forces a mode and makes ambiguity a hard
error instead of a prompt. `--ble-address` also takes a device's
advertised name (`Meshtastic_ab3c`); the firmware builds that name from
the short name, so the reconnects after a write go to the address the name
first resolved to, and still find a node that provision renamed.

```bash
mesh provision --dry-run --port /dev/ttyUSB0
mesh provision --port /dev/ttyUSB0 --yes
mesh provision --interface tcp --host 192.168.1.50
mesh provision --ble-scan --ble-scan-timeout 15
mesh provision --interface serial --port /dev/ttyACM0 --rename
mesh provision --port /dev/ttyUSB0 --force-regenerate-key
mesh provision --port /dev/ttyUSB0 --allow-lockdown
mesh provision --dry-run --interface tcp --host 192.168.1.50 --json
mesh provision --port /dev/ttyUSB0 --enroll
mesh provision --port /dev/ttyUSB0 --fleet hilltops --short-name PEAK --long-name "Example Peak"
```

| Option | Meaning |
|---|---|
| `--timeout` | Connect timeout, in seconds |
| `--ble-scan-timeout` | BLE scan duration, in seconds |
| `--dry-run` | Print the plan; write nothing to the database or the device. The [mesh key check](#mesh-key-check) may still fetch key data more than a week old and store it in the cache, unless `--no-fetch` |
| `-y`, `--yes` | Assume yes to every confirmation |
| `--enroll` | Bring an observed (`mesh adopt`-recorded) node under template management |
| `--allow-lockdown` | Explicitly authorize enabling `security.is_managed` when the safety gates pass |
| `--allow-weak-admin-key` | Authorize admin keys that fail the weak-key audit; does not relax the `security.is_managed` safety gate, and never overrides an all-zero or small-order key |
| `--force-regenerate-key` | Regenerate the node keypair unconditionally |
| `--rename` | Allow renaming an already-provisioned node |
| `--fleet NAME` | Provision the node as one of this fleet of `fleets.yaml`, and record it in the database once that succeeds. Default: the fleet its row names (see [Provisioning by fleet](#provisioning-by-fleet)) |
| `--short-name`, `--long-name` | Give the node this name, at most 4 and 24 bytes (UTF-8), with or without a fleet. Needs no `--rename` |
| `--no-reconnect` | Verify writes against the in-memory interface only (weaker guarantee) |
| `--discard-extra-content` | Save even though the database holds content mesh does not keep; the save deletes it, after a backup of the file as it is now (see [Content mesh does not keep](#content-mesh-does-not-keep)) |
| `--no-fetch` | Ask lorastats nothing: check the device's key against stored mesh data only (see [Mesh key check](#mesh-key-check)) |
| `--json` | Emit JSON instead of human text |

`--no-reconnect` is a deliberately **weaker** guarantee: writes are
verified against the in-memory interface only. The default reconnects and
re-reads, because of firmware issue #7449 (a restored private key could
be discarded on reboot, with the device regenerating fresh keys).

Because `--no-reconnect` never reconnects, it has no way to tell a key
that genuinely persisted apart from one firmware silently discarded on
reboot, so it refuses outright -- before any device I/O -- whenever the
plan would regenerate the node's key. A FACTORY node always regenerates a
key, so a FACTORY node can never be provisioned with `--no-reconnect`. For
everything else (renames, ordinary field writes), a write that can't be
read back is reported `CONFIRMED` with a `"written; not read back
(--no-reconnect)"` note rather than being misreported as a mismatch.

A node whose `Nodes` sheet row has `management=observed` (recorded by
`mesh adopt`, below — or simply a row you typed in by hand, since a blank
`management` cell reads back as `observed`) is refused with exit code 5
unless `--enroll` is passed — checked before any admin-key resolution
runs, and before
`--dry-run`'s early return, so an unenrolled node never even reaches a
plan preview it didn't ask for. `mesh admin bootstrap` inherits the same
gate, since it drives this same pipeline. `--enroll` graduates the row to
`management=template` on a successful apply; it is a one-time flag —
once enrolled, ordinary `mesh provision` runs do not need it again.

A node archived via `mesh db forget` is refused outright, checked before
the enrollment gate (exit code 5, no bypass flag) — `mesh admin
bootstrap` inherits this too.

A firmware >= 2.8 device whose LoRa region is still `UNSET` is refused
when the plan would set it (exit code 5, before anything is written,
`--dry-run` included): firmware 2.8 creates the node's key and changes its
node id the moment a region is first set, which would send the rest of
the run's writes to an id the device no longer has. Set the region first
(Meshtastic app, or `meshtastic --set lora.region <R>`), reconnect, and
run `mesh provision` again. An older or unparseable firmware version is
not refused, nor an unlicensed device that already holds a key pair and
the id derived from it when the plan writes no new key: setting its
region keeps both. `mesh admin bootstrap` inherits this.

A plan that sets `security.serial_enabled` to `false` is refused over a
serial connection (exit code 5, before anything is written, `--dry-run`
included): the firmware stops serving its API over serial the moment the
write lands, so the verify could not reconnect and the node would no
longer answer over USB. There is no override flag; run it over BLE or TCP
instead, where the plan carries a `serial_api_disabled` warning. `mesh
admin bootstrap` inherits this.

A `lora` write sends the whole section, starting from the device's own
read. It is refused before it is sent (the section fails, nothing after it
is written) when it would carry region `UNSET`, `tx_enabled: false` or
`hop_limit: 0` without the template asking for that value: the firmware
takes such a section without an error, and the node goes off the air or
its own packets no longer go past its direct neighbours. That only
happens when the device's read is incomplete; reconnect and run it again.

A plan that writes `lora` with `lora.use_preset: false` is refused (exit
code 5, before anything is written, `--dry-run` included) when the node
holds 0 for its bandwidth, spread factor or coding rate, as a node on a
preset does: the template cannot set them, so the write would hand the
firmware a 0, which it uses or replaces with a default of its own (a
`lora` section with bandwidth 0 crashed firmware 2.6 and 2.7 in the
simulator). Set the node's own radio
parameters in the Meshtastic app first, or keep `use_preset: true`. `mesh
admin bootstrap` inherits this.

A plan that writes `lora` is also refused (exit code 5, before anything is
written, `--dry-run` included) when the device's firmware cannot run the
template's region or preset. Firmware with no frequency plan for the
region falls back to 902-928 MHz and keeps transmitting there: `EU_866`,
`EU_N_868` and the ITU regions (`ITU1_2M`, `ITU2_2M`, `ITU3_2M`,
`ITU1_70CM`, `ITU2_70CM`, `ITU3_70CM`, `ITU2_125CM`) before 2.8.0,
`ANZ_433` before 2.7.0, `KZ_433` and `KZ_863` before 2.7.1, `NP_865` and
`BR_902` before 2.7.4;
firmware 2.8.0 and later have none for `UA_868`. Firmware with no radio
parameters for the preset runs `LONG_FAST`'s and names an unnamed primary
channel "Invalid", which takes the node off the default LongFast channel:
`LONG_TURBO` before 2.7.17, the `LITE_*`, `NARROW_*`, `TINY_*` presets and
`MEDIUM_TURBO` before 2.8.0. An unparseable firmware version is refused
too. Update the node's firmware first, or pick another region or preset.
On 2.8 and later a change to one of the ITU (amateur) regions is also
refused while the node's owner is not licensed (`is_licensed`): the
firmware refuses the region and drops the whole `lora` write. Licensed
mode is turned on outside meshprovision (see
[Firmware 2.8](firmware-compatibility.md#modem-presets-and-regions-by-firmware-version)).
`mesh admin bootstrap` inherits this.

A plan that writes `lora` with `lora.use_preset` and no
`lora.modem_preset` in the template keeps the device's own preset, and is
refused (exit code 5, before anything is written, `--dry-run` included) on
firmware 2.8 or an unparseable version when the template's region does not
run that preset (for `EU_868`, a turbo preset or a `LITE_*`, `NARROW_*` or
`TINY_*` one), as a node set up in another region can hold: 2.8 drops a
`lora` write that changes the region to one the preset does not fit, so
the write could never be verified. In the same region (a node on
`use_preset` false can keep such a preset stored), 2.8 clamps it to the
region's default (`LONG_FAST` in `EU_868`), a radio move the plan cannot
verify, or switches the node between `EU_868`, `EU_866` and `EU_N_868` to
the one that runs it. Set `lora.modem_preset` in the template. Older
firmware runs `LONG_FAST` in place of a preset wider than the band and
reports it, and is not refused. `mesh admin bootstrap` inherits this.

A plan that writes `lora` with `lora.use_preset` and a `lora.channel_num`
above the preset's frequency slot count in the region (1 for the 250 kHz presets in
`EU_868`, 2 for `LONG_MODERATE` and `LONG_SLOW`) is refused (exit code 5,
before anything is written, `--dry-run` included) on firmware 2.8 or an
unparseable version: 2.8.0 to 2.8.2 replace such a value with the slot
the channel name picks and 2.8.3 and later with 0 (the default slot), or
any 2.8 drops the whole `lora` write when it also changes the region, so the
write could never be verified. Use 0 (the firmware picks the slot) or a
slot in range. The same refusal covers a template without
`lora.channel_num` that changes the region of a device whose own
`channel_num` is above the new slot count; a region or preset change that
keeps a smaller one is planned with a warning (`stale_channel_num`), as
the number then names a slot of the new grid. Older firmware keeps the value but wraps it onto a slot,
and the plan warns instead (`channel_num_wraps`). `mesh admin bootstrap`
inherits this.

A plan that writes `device` with `device.role: REPEATER` is refused (exit
code 5, before anything is written, `--dry-run` included) on firmware
2.7.11 and later or an unparseable version: that firmware stores `CLIENT`
in its place on every `device` write, and turns
`store_forward.is_server` on when store and forward is enabled, so the
write could never be verified. Use `ROUTER` or `CLIENT` for such a node.
`mesh admin bootstrap` inherits this.

A plan that writes `device` with `device.rebroadcast_mode: KNOWN_ONLY` is
refused (exit code 5, before anything is written, `--dry-run` included)
on firmware 2.8.0 and later or an unparseable version: in that mode the
firmware then ignores every admin message from the connected client, so
the node could no longer be configured or verified over USB, BLE or TCP.
Older firmware still answers, and the plan warns that it stops doing so
after an upgrade (`known_only_ignores_client`). Use another mode, such as
`LOCAL_ONLY`. `mesh admin bootstrap` inherits this.

A node the database holds a key for that reports neither a public nor a
private key while its region is set is refused (exit code 5, before
anything is written) instead of given a new key: stock firmware keeps a
node's key once its region is set, so this is an incomplete read or a
lockdown build hiding its security settings. Reconnect and run it again,
or pass `--force-regenerate-key` to give it a new key anyway. A node whose
region is unset (factory reset) still gets a new key.

A node that firmware >= 2.8 renumbered (it derives the node id from the
public key, see [Firmware 2.8 and beyond](firmware-compatibility.md)) is
refused before anything is written (exit code 5, `NodeRenumberedError`,
no bypass flag) when the id it reports has no row and either its public
key is exactly one live row's recorded key, or it holds (both halves) the
pending keypair an interrupted run wrote for another id that still has a
row — in both cases only when the reported id is the one derived from
that key. The message names the row and the command that moves it,
`mesh db renumber OLD` for the key match, `mesh db renumber OLD NEW` for
the pending keypair, or for a key match while `OLD` also has a pending
keypair for another key (see [`mesh db`](#mesh-db)); re-run afterwards.
A pending keypair of an id with no row (an interrupted factory
provisioning) is instead recovered for the new id, and its file cleared
once the row is saved. A node whose id has a row of its own only ever uses its
own pending keypair. `mesh admin bootstrap` inherits both.

The same refusal (exit code 5, no bypass flag) covers a node with no row
of its own whose public key is exactly one row's recorded key when that
row cannot be moved automatically: the row was archived via `mesh db
forget` (the hint says to clear its `archived_at` cell by hand, then run
`mesh db renumber OLD NEW`, with `--force` when the
device reports an id not derived from that key), or the row sits at the id firmware >= 2.8
derives from that key while the device reports another id, as a node
moved by `mesh db renumber` and then put back on firmware < 2.8 does (the
hint names upgrading it, or `mesh db renumber NEW OLD --force`). Either
may also be a clone of that key (CVE-2025-52464); nothing is written.

A template whose `admin_nodes` keys **all** fail the weak-key audit is
refused before anything is written, `--dry-run` included (exit code 5,
`WeakAdminKeysRefusedError`, naming each failing `Keys` reference and its
finding, never key material): the run would authorize none of them and
remove the device's other admin keys. `--allow-weak-admin-key` lets it
proceed, except for all-zero and small-order keys, which no flag
authorizes. `mesh admin bootstrap` inherits this for the entries it does
not register itself. See [Security](security.md).

A node whose recorded key also backs an authorized admin key is refused
(exit code 5, `AdminKeyRotationRefusedError`, no bypass flag —
`--force-regenerate-key`, `--allow-weak-admin-key`, `--allow-lockdown`,
`--enroll` and `--rename` all still refuse) the moment the plan would
regenerate or adopt a new keypair for it. `mesh admin bootstrap` inherits
this too. Nothing is written to the device or the database. See
["Rotating an admin node's key"](security.md#rotating-an-admin-nodes-key)
for the out-of-band procedure a genuine rotation requires.

**Transactional guarantee:** the writes go in one settings transaction;
after it commits and the device reboots, the run reconnects, re-reads
the config once and compares every section it sent to intent (a
reconnect between the commit and a deferred `security` write checks only
the node's identity); key writes are additionally verified by reading
the public key back off the device. There is no rollback on the device:
a write that landed stays. Any unconfirmed write marks the node
`UNCERTAIN`, leaves the ODS **unchanged**, logs a warning, and exits
non-zero. A run that stops early lists every section it never sent as
"Not written". If committing the settings transaction fails, each
section already sent is reported `unconfirmed` (the device may or may
not have saved it) and is not re-read: the writes may sit only in the
device's memory, where a power loss drops them, yet a re-run would read
them as current and plan nothing. The same holds when the commit is
interrupted: Ctrl-C, SIGTERM or SIGHUP during the writes still commits
what was sent, and one that cuts the commit itself short gets one more
commit attempt before the run exits 130. The database is not updated,
and the log says whether that attempt went out, with the advice below
when it did not. (The device may then get two commits; that this is
harmless is not tried on a device.) A run killed with SIGKILL, by a
second SIGTERM, or by the host losing power leaves the same state and
cannot report it. After any of these, on firmware before 2.8,
power-cycle the device (this discards any unsaved settings), then run
`mesh provision` again: a re-run without the power cycle can say "No
changes needed" for settings the device never saved. Firmware 2.8 and
later save an abandoned transaction by themselves, without a reboot,
when the first admin message from any client arrives 60 s or more after
its last write (read in the firmware source, 2.8.0 to 2.8.3; not tried
on a device), so whether such writes persist or are lost depends on
timing: wait at least 60 s, then run `mesh provision` again. Its first
admin message makes the firmware save them, so what the re-run reads is
what the node keeps, and it plans whatever still differs. Disconnect
other clients, such as the phone app, while provisioning: the firmware
has one settings transaction for every client, so their writes would be
committed with ours. Whenever a `security` section that sets
`is_managed` was sent but never confirmed, the run warns that the node
may now be locked to its admin keys.

**Concurrent-write guarantee:** writers (`mesh provision`, `mesh adopt`,
`mesh admin bootstrap`/`import`, `mesh db forget`/`renumber`/`restore`,
`mesh fleet add`/`set` and `mesh init`) hold an exclusive lock on `<db>.lock` for the whole
load-modify-save cycle, including the device conversation and any
confirmation prompt. `mesh db backup` takes no lock — it copies the raw
file, reading the inode it opened through to completion even if a
concurrent writer replaces the path mid-copy, so a
backup is always a complete snapshot of one version of the database. A
second write command that can't acquire the lock within
`MESHPROVISION_LOCK_TIMEOUT` seconds (default 60, sized for a full
multi-section device transaction) fails fast with exit code 4 and a
message naming the holder's pid when known, rather than silently
discarding whichever write loses the race. Read-only commands (`mesh db verify`, `mesh db backup`)
are never blocked by it, and `mesh status`, `mesh health` and `mesh network` wait at most 5 s to
record [something newer](#what-the-websites-change-in-the-database).
`--dry-run` doesn't take the lock. POSIX only: on a platform without
`fcntl` the lock is a no-op, logged once at WARNING.

**`--json`** prints the plan as one document on STDOUT (`mesh admin
bootstrap` follows it with a second, see there), also when the
plan is then applied (the apply's progress and verify go to STDERR):
`detection` (`node_id`, `state`, `is_new`), `drifts` (`kind`, `field`,
`recorded`, `observed`: what the device holds against the database row
before the plan), and `plan`: `node_id`, `state`, `is_new`, `name_change`
(the current and desired short name, long name and `is_unmessagable`),
`sections`, `key_plan`, `lockdown` (`enable`, `reason`, `gates`),
`warnings`, `ble_pin_set`, `device_id` (the hardware id, `null` when
unknown), `build_env`, `bootloader_version` and `lora_ota` (the firmware
build, each `null` when the device did not report it) and
`region_table_differences` (one entry per region the device's own table
lists differently, `[]` when none; see
[Device facts](#device-facts)). Each of `sections` has `section`, `kind`,
`reboots_device` (whether that section's own write reboots the device
outside a settings transaction: `security` always, `lora` on firmware
before 2.8 when a radio parameter changes; the settings commit reboots
anyway) and `changes`, each with `section`, `field`, `current`,
`desired`, `secret` (secret values read `<redacted>`), `reason` and
`firmware_value` (the value the firmware is expected to hold in place
of `desired`, which the verify also accepts; `null` when none). Each of
`warnings` has `code`, `message`, `section` and `field` (`null` when the
warning has none). `device_notifications`: see
[Client notifications](#device-facts). `discarded_extra_content` is `null`, or with
`--discard-extra-content` over a database holding content mesh does not
keep, `places` and `backup` (see
[Content mesh does not keep](#content-mesh-does-not-keep)).
`mesh_key_check` is the [mesh key check](#mesh-key-check)'s result, `null`
when it did not run.

**Plan warnings.** Every warning the plan prints has one of these codes
(`warnings[].code` in `--json`); none of them stops the run:

| Code | When |
|---|---|
| `name_truncation_risk` | A desired short or long name is over the firmware's byte limit and would be cut silently |
| `region_change_reboots` | A change of `lora.region`, `modem_preset`, `use_preset`, `channel_num` (unless the node stays on its frequency slot) or `frequency_offset` moves the radio to other frequencies or modem settings: the node stops hearing nodes that keep the old ones (the name predates the wording) |
| `unknown_module` | A module option names no known module section; nothing is written for it |
| `module_has_no_enabled_field` | The device reports no `enabled` field for a module the template switches; nothing is written for it |
| `device_key_differs_from_db` | The device's public key differs from the Keys sheet: the device's key is adopted, not overwritten |
| `lockdown_not_authorized` | The safety gates for `security.is_managed` pass but `--allow-lockdown` was not given: it stays false |
| `foreign_node` | The node is not in the database and does not look like a factory-default node |
| `name_matches_active_row` | A FOREIGN node has the short or long name of an active database row (factory-default names are not compared). On firmware 2.8 and later it may be that node, renumbered after it lost its key: the warning names the `mesh db renumber OLD NEW --force` to run before re-running, instead of enrolling it as another node (see [Security](security.md#rotating-an-admin-nodes-key)) |
| `resolved_admin_key_forced` | An admin key that failed the weak-key audit is authorized anyway (`--allow-weak-admin-key`) |
| `resolved_admin_key_rejected` | An admin key failed the weak-key audit, or is all-zero or a small-order point, and is not authorized |
| `live_admin_key_revoked` | An admin key on the device that a non-empty `admin_nodes` does not name is removed (an empty `admin_nodes` keeps the device's admin keys) |
| `live_admin_key_rejected` | An admin key on the device that failed the weak-key audit is removed |
| `duplicate_admin_key_ref` | Two `admin_nodes` entries name the same key: it is authorized once |
| `pending_key_recovered` | The keypair an interrupted run generated is recorded from its pending-keypair file |
| `default_channel_reboot_unknown` | The plan writes `default_channel`, which applies without a reboot (read in the firmware source; not tried on a device) |
| `field_unsupported_by_firmware` | `security.packet_signature_policy` is not changed: only firmware 2.8 and later have it, and the device reports an older or unparseable version, or a 2.8 build without XEdDSA signing (`has_xeddsa` false in its metadata, as most STM32WL builds), which stores `COMPATIBLE` whatever is written |
| `primary_channel_unavailable` | `default_channel` is not changed: the device reports no enabled primary channel |
| `node_id_changes` | The plan writes a new node key on firmware 2.8 or later, which derives the node id from it (see above) |
| `interval_raised_at_boot` | An interval is below the minimum the firmware raises it to at boot on a default channel; the verify accepts the raised value (see [Configuration](configuration.md)) |
| `serial_api_disabled` | `security.serial_enabled: false` switches off the serial API from the commit on (over a serial connection the plan is refused instead) |
| `region_change_sets_ignore_mqtt` | A region change makes the firmware set `lora.ignore_mqtt` to true where the region has a duty-cycle limit; the verify accepts it, and the next run sets the template's `false` |
| `role_defaults_rewrite` | A `device.role` change makes the firmware reset some settings to the role's defaults; the verify accepts them, and the next run sets the template's values |
| `position_precision_capped` | `default_channel.position_precision` is above what firmware 2.8 keeps on a channel anyone can decrypt: the node holds the cap, and the verify accepts it |
| `known_only_ignores_client` | `device.rebroadcast_mode: KNOWN_ONLY` on firmware before 2.8.0, which from 2.8.0 on ignores the connected client in that mode (on 2.8.0 and later the plan is refused, above) |
| `tx_power_limited_by_region` | `lora.tx_power` is 0 or, unless the owner is licensed, above the region's limit for the device's firmware version: the firmware holds the limit, and the verify accepts it |
| `peers_keep_old_key` | The plan writes a new node key on firmware before 2.8: other nodes keep the old key (see above) |
| `channel_num_wraps` | `lora.channel_num` is above the preset's slot count on firmware before 2.8, which keeps it but wraps it onto a slot (on 2.8 the plan is refused, above) |
| `primary_name_moves_slot` | The primary channel's name puts a preset with two frequency slots on another slot than an unnamed primary does (see [Configuration](configuration.md)) |
| `stale_channel_num` | The plan changes `lora.region` or `modem_preset`, the template leaves `lora.channel_num` unset, and the device keeps a slot number of its old frequency grid: set `lora.channel_num` (0 lets the firmware pick) |
| `ble_pin_unusable` | The node's BLE PIN starts with 0 and it is a known nRF52840 board on firmware before 2.8.3, which cannot pair with such a PIN (see [Troubleshooting](troubleshooting.md#ble)) |
| `device_id_changed` | The device's hardware id (`MyNodeInfo.device_id`) differs from the one the node's row recorded: other hardware under this node id (a swapped board, or a clone of the key), or the upgrade from firmware 2.7 changed how the firmware derives it (see [Device facts](#device-facts)). Applying the plan records the new id |
| `region_table_mismatch` | The region -> preset table firmware 2.8 sends (`FromRadio.region_presets`) differs from this build's own table; the warning lists each region that differs (also `region_table_differences` in `--json`: under `plan` for `mesh provision`, top level for `mesh adopt`). The device's table decides what it accepts: a template region or preset it lacks is refused (see [Device facts](#device-facts)) |
| `mesh_key_elsewhere` | The pre-flight mesh key check found the device's public key advertised on the mesh by another node id (in the stored lorastats raw packets): a migration (info), a hand-over or an ambiguous case (warning), or a clone (critical). A clone regenerates the key of an ordinary node; for a node that backs admin keys it is only this warning (anyone can replay a public key, so mesh evidence never refuses). The message names the key by its 8-digit digest (see [Mesh key check](#mesh-key-check)) |

### Provisioning by fleet

With a [`fleets.yaml`](configuration.md#fleets-fleetsyaml) beside the
template, a node gets the template with its fleet's settings over it. The
fleet is the one `--fleet` names, else the one in the node's `fleet` cell;
the run prints it (`Fleet: hilltops`), and the `--json` plan then has a
`fleet` key. A node with an empty `fleet` cell gets the template alone,
with or without the file, exactly as if there were no fleets. The admin keys and the `security` section are the same in
every fleet.

- The template and every fleet are validated before anything is connected.
  A `--fleet` that the file does not define, or that is given without a
  file, is refused then (exit code `2`).
- A node whose `fleet` cell names a fleet that the file does not define, or
  that has no file to define it, is refused (exit code `2`), also with
  `--enroll`: the plain template could be the wrong one. The node is known
  only once the device is read, so this comes after connecting, but before
  anything is written. Restore the file (or check `--template-path`), empty
  the cell with `mesh fleet set NODE --no-fleet`, or, where there is a
  file, name one of its fleets with `--fleet`.
- `--fleet` is recorded on the row only together with the rest of a
  successful run, also when the device needs no change. `--dry-run` stores
  nothing. A run that fails names the options to give the next one again.
- A node of a fleet with `manage: false` is refused (exit code `5`), also
  with `--enroll`, until it is in another fleet: `mesh fleet set`, or
  `--fleet` with another fleet's name.
- In a fleet with `names: manual` a node keeps its recorded names, and
  `--rename` changes neither. A node with no recorded short or long name is
  refused (exit code `5`) until you give it with `--short-name` and
  `--long-name`. In every other fleet the names come from the fleet's
  patterns; a node that already has names keeps them when it changes
  fleet, unless run with `--rename`.
- A given name that another active node has is a warning, not a refusal.

`mesh admin bootstrap` follows the row's fleet in the same way, but has none
of the three options.

### Mesh key check

Before it locks the database or connects, `mesh provision` (and `mesh admin
bootstrap`, `mesh adopt`) loads the key data `mesh network` stored for our
nodes' regions (the region memo, as `mesh network` picks them). A region whose
data is more than a week old, or was never fetched, is fetched first: raw
packets only (one request per region, never the node list; a region
fetched before asks from its previous fetch but at most 24 hours back, a
region never fetched asks for everything lorastats keeps, about a day; an
answer over the size cap is asked again for a shorter window, the last 24
hours for a first fetch and then half the window each time down to about
3 hours, so up to 5 requests), under the same budget, lock and 429
cool-down as `mesh network`.
`--no-fetch`, a missing `MESHPROVISION_CONTACT`, a failed or busy fetch or no
known region never stop the run: the stored data is used, with a line such as
`PL key data is 9 days old (fetch failed); a clone heard since then is not seen`.
With no region of ours known (or no active node in the database), every stored
region is looked up and each one more than a week old gets such a line.

Once connected, the device's public key is looked up (as its 64-bit digest,
never the key) among the ids that advertised it on the default channel:

| Verdict | When | Effect |
|---|---|---|
| No data (`no-data`) | No stored key data for any region | info line: not checked (not proof of clean); `mesh adopt` reports it as a warning |
| Not seen (`not-seen`) | No other id advertised the key | info line |
| Migration (`migration`) | One other id (not key-derived), quiet before the device's key-derived id (firmware 2.8) was first heard, at most a week before | info, plan warning `mesh_key_elsewhere` |
| Hand-over (`handover`) | Other ids, none heard in the 12 hours before the data's last fetch | warning, plan warning |
| Ambiguous (`ambiguous`) | One other id (not key-derived) still active while the device's derived id was never heard: probably a migration the data has not seen yet | warning, plan warning |
| Clone (`clone`) | Another id heard at the same time as the device's own id, or alternating with it, or any other id active within those 12 hours | critical, plan warning; see below |

A clone is the CVE-2025-52464 failure mode: two nodes holding one keypair can
read each other's direct messages. For an ordinary node `mesh provision`
regenerates the key (`regenerate_reason` names the mesh evidence). For a node
that backs admin keys (a functioning admin ref, one named in `admin_nodes` or
authorized on a node, holds its key; or `mesh admin bootstrap --ref LABEL` runs where `LABEL_pub` already
holds it) it does **not**: anyone can replay a public key on the
mesh, so mesh evidence alone never rotates an admin node's key nor refuses
the run; the plan warning says so (rotate it as
[Security](security.md#rotating-an-admin-nodes-key) says if the clone is
real). A key the database already holds under another row is refused as
before; that refusal comes first. `mesh adopt` only warns (exit 0) and records
the node; `mesh provision --enroll` then regenerates the key. Only default-
channel node info carries a key: no finding is not proof of clean. Text shows
no severity level (the line reads `Mesh key check: <digest> is advertised by N
other id(s) heard at the same time or still on the air: ...` for a clone,
`... is advertised by <ids> (still heard, last ...)` for an ambiguous case,
`... was advertised by ...` for a migration or a hand-over), and the 8-digit
digest; `--json` (`mesh_key_check`: `verdict`, `severity`, `key`,
`others`, `fleet_others`, `first_heard`, `last_heard`, `regions`,
`data_as_of`, `stale_regions`, `notes`) the 16-digit one.

### Device facts

`mesh provision`, `mesh admin bootstrap` and `mesh adopt` also read what
the device says about itself during the connection (see [Firmware
2.8](firmware-compatibility.md#device-facts) for the firmware sources):

- **Hardware id.** `MyNodeInfo.device_id` (a silicon or factory id on
  ESP32, nRF52, nRF54, RP2040/RP2350 and STM32WL) is recorded in the
  `device_id` column of the node's row, and kept when the device reports
  none (firmware locked down for the client, a native node with no MAC, a
  failed efuse read); an all-zero id counts as none, never as other
  hardware. A native (Linux/Portduino, `hw_model` `PORTDUINO`) node's id is
  configured or a host MAC, which containers on one host or on different
  hosts can share: it is recorded, but never used for the checks below.
  It survives the node id change firmware >= 2.8 makes when the key
  changes, so: a device whose id has no row but
  whose hardware id is one active row's is refused like a renumbered node
  (exit code 5), naming `mesh db renumber OLD NEW --force` (or, if the
  board now serves as another node, clearing that row's `device_id`
  cell), unless it holds that row's pending keypair: then the refusal is
  the interrupted run's, naming the command without `--force`; a device
  holding a row's key but reporting another hardware id is still refused, and the message says it may be a clone of the key; a
  hardware id that differs from the row's under the same node id is the
  `device_id_changed` warning (not a refusal: firmware 2.7 derived the id
  differently on some boards); and the final verify stops, with the
  database not updated, when the device that answers the reconnect
  reports another hardware id than before the writes. `mesh db verify`
  reports one hardware id on two active rows (`duplicate_device_id`).
  `--json` has it as `plan.device_id` (provision) and `device_id` (adopt),
  `null` when unknown.
- **Firmware build.** The build name (`MyNodeInfo.pio_env`, the PlatformIO
  environment, for example `rak4631`) and the bootloader version
  (`DeviceMetadata.bootloader_version`, shown as `X.Y.Z`) are recorded in
  the `build_env` and `bootloader_version` columns of the node's row, and
  kept when the device reports none; so after a change to firmware that
  reports no build name, clear or correct the cell by hand. `lora_ota`
  follows from the build name: `node` for a `*-tiny-router*` build of the
  nightly fork (it takes firmware updates over LoRa), `hub` for its
  `*-ota-hub` build, `none` for any other. `mesh adopt` prints them
  (`firmware build:` line). `--json` has `build_env`, `bootloader_version`
  and `lora_ota` in `plan` (provision) and at the top level (adopt), `null`
  when the device did not report them, and in `mesh db list --json` as
  recorded. Nothing is refused or warned about because of them.
- **Client notifications.** What the firmware tells the client when it
  refuses or changes part of a write (`LORA_REGION_REQUIRES_LICENSE`,
  `LOW_ENTROPY_KEY_RESTORE_REJECTED`, `MANAGED_MODE_REQUIRES_ADMIN_KEY`,
  `ROUTER_REBROADCAST_NONE_REJECTED`, `PUBLIC_CHANNEL_POSITION_PRECISION_REDUCED`,
  `LICENSED_IDENTITY_WILL_CHANGE`, ...) is printed as `device
  notification: TYPE (LEVEL): message` lines: those received before the
  plan with it, the rest after the verify. Firmware before 2.8.3 sends no
  type (`untyped`); a type this build does not know shows as its number.
  The text is scrubbed of anything shaped like a key. A provisioning run
  without `--json` ends with the full list (`Device notifications this run
  (N):`). `--json` adds `device_notifications` (a list of `type`,
  `type_number`, `level`, `message`; `type` is `null` when untyped) to
  `mesh adopt`'s document and to `mesh admin bootstrap`'s second document
  (all of them). **`mesh provision --json` is one document, printed before
  anything is written, so its `device_notifications` holds only the
  notifications received before the plan;** those the device sends in
  answer to the writes (a refused region, a rejected key restore) are on
  STDERR only. A run keeps the first 100 notifications; any more are
  only counted, as one `... and N more device notification(s), not kept`
  warning (in `mesh adopt`'s `warnings`; on STDERR for `mesh provision`
  and `mesh admin bootstrap`, `--json` or not).
- **Region table.** Firmware 2.8 sends its own region -> modem preset
  table. A difference from this build's table is the
  `region_table_mismatch` warning (`region_table_differences` in
  `--json`: `plan.region_table_differences` for `mesh provision`, top
  level in `mesh adopt`'s document; `[]` when they agree or the device
  sent none); a template
  region the device's table lacks, or a preset its region's entry lacks,
  is refused before anything is written. Not when the table is full (all
  38 region slots or all 8 preset groups used; firmware 2.8.3 then leaves
  the remaining regions out), nor for a preset when the entry's list is
  full (11): the table cannot prove the region or preset is missing.
- **Radio.** A template region the board's radio cannot tune is refused:
  2.4 GHz (`LORA_24`) on a board with a sub-GHz radio only (`RAK4631`,
  `HELTEC_V3`, `HELTEC_WSL_V3`, `HELTEC_MESH_NODE_T114`, `T_ECHO`, `TBEAM`,
  `TRACKER_T1000_E`), and a sub-GHz region on `BETAFPV_2400_TX` (SX1280
  only). Other boards are not checked: one hardware model can ship with
  different radios.

## `mesh adopt`

For a node that is already configured and already in service — the
normal case for an existing fleet you're bringing into meshprovision for
the first time. Connects the same way `mesh provision` does, but is
**strictly read-only toward the device**: it never calls `writeConfig`,
never diffs against the template, and never renames, reconfigures, or
regenerates anything on the node. It records the device's actual live
state — names, admin keys, firmware version, region, role, BLE PIN —
into the database as `management=observed`, so `mesh provision` leaves
it alone until you explicitly decide otherwise with `--enroll`.

```bash
mesh adopt --port /dev/ttyUSB0
mesh adopt --dry-run --interface tcp --host 192.168.1.50
mesh adopt --port /dev/ttyUSB0 --yes --show-admin-keys
mesh adopt --port /dev/ttyUSB0 --force
mesh adopt --from-backup Meshtastic_MT01.cfg --node-id a0cb5cc4
mesh adopt --from-backup profile.cfg --from-backup nodedb.json --yes
```

| Option | Meaning |
|---|---|
| `--from-backup PATH` | Adopt from an exported Meshtastic app config backup instead of a device — repeatable, see below |
| `--node-id ID` | Authoritative node id for `--from-backup` (any form `mesh` accepts: `!a0cb5cc4`, `a0cb5cc4`, or decimal) |
| `--no-lookup` | With `--from-backup`, skip the loranet long-name lookup used to suggest `--node-id` |
| `--no-channel-psk` | With `--from-backup`, don't record the channel PSK decoded from `channel_url` |
| `--dry-run` | Print the report without writing to the database |
| `-y`, `--yes` | Assume yes to every confirmation |
| `--json` | Emit JSON instead of human text |
| `--discard-extra-content` | Save even though the database holds content mesh does not keep; the save deletes it, after a backup of the file as it is now (see [Content mesh does not keep](#content-mesh-does-not-keep)) |
| `--no-fetch` | Ask lorastats nothing: check the device's key against stored mesh data only (see [Mesh key check](#mesh-key-check)); unrelated to `--no-lookup` |
| `--force` | Re-adopt (demote) a node that is currently `management=template`; with `--from-backup`, also proceeds despite conflicting node-id evidence (see below) |
| `--show-admin-keys` | Print the `mesh admin import` command (and the raw base64) for each admin key the device reports that isn't already registered under a real ref |

With `--json`, the report document also carries `discarded_extra_content`
(see [Content mesh does not keep](#content-mesh-does-not-keep)) and
`mesh_key_check` (see [Mesh key check](#mesh-key-check); its lines are
report `warnings`, a clone included: `mesh adopt` never refuses for it).

`mesh adopt` also records the node's own keypair — its public half
always, and its private half too when the device exposes one — the same
`<node_id>_pub`/`<node_id>_priv` shape `mesh provision` writes, so
`public_key_ref`/`private_key_ref` on the Nodes row actually resolve.
The private half is only recorded when it is proven to derive the
reported public key. When it is not (a node-db `.json` backup, or a
device that does not expose a matching private key) and an existing
`<node_id>_priv` row does not belong to the public key being recorded,
`mesh adopt` refuses, `--dry-run` and `--force` included, rather than
leave a mismatched pair. It never deletes that row for you: back up the
database (`mesh db backup`), remove the row from the `Keys` sheet by
hand if the old key is really no longer needed, and re-run, or adopt
from a source that reports the matching private key.

Every admin key the device reports gets registered under a real or
synthetic `Keys` sheet ref — see
[`observed-*` rows](database.md#observed--rows) for how that resolution
works and how `--show-admin-keys`/`mesh admin import` turns a synthetic
ref into a named one.

Re-adopting an already-`observed` node **replaces** `authorized_admin_keys`
with exactly what's currently live — unlike `mesh provision`'s
narrow-only rule for a template-managed row, an observed row has no
desired state to preserve against, so it mirrors reality every time,
including dropping a ref for a key that's no longer on the device.
A node-db export adopted without a profile, or a profile without a
`security` section (an owner-only or lora-only YAML), carries no admin keys
at all, so it keeps the recorded ones (`admin_keys_reported: false` in
`--json`); a profile's `security` section or a live device reporting none
still clears them. Likewise a profile without a `lora` or `device` section
keeps the recorded region or role; a section it does carry replaces them,
even with default values.
A blank short or long name (a device whose NodeDB is not yet repopulated
after a reboot, or a backup without an owner) is no evidence and keeps the
recorded name, and a BLE PIN already recorded is kept when the device has
no fixed PIN (`mesh provision --enroll` then sets that recorded PIN).
Re-adopting a `management=template` row is refused unless `--force` is
passed, and the confirmation prompt names the demotion explicitly. A
node archived via `mesh db forget` is refused outright, `--force`
included — archiving is a separate, deliberate decommission decision
that `mesh adopt` never silently reverses. A node firmware >= 2.8
renumbered is refused the same way as by `mesh provision`, naming the
`mesh db renumber` command, `--force` included: when the id it reports has
no row and is derived from exactly one live row's recorded public key, or
from the pending keypair an interrupted `mesh provision` left for a row that
still exists (which the device holds). It also refuses, like `mesh
provision`, a device holding an archived row's key or the key of a row
renumbered to that key's derived id, rather than recording the key under
a second row. `mesh adopt` never recovers a
pending keypair: one whose id has no row is ignored.

**Typical workflow for an existing fleet:**

```bash
mesh adopt --port /dev/ttyUSB0                    # record what's actually there
mesh admin import FRIEND=<base64-from-the-report>  # only if it reports an unregistered key you want to keep
mesh provision --port /dev/ttyUSB0 --enroll        # only when you're ready for template enforcement
```

The last step is optional and per-node — a fleet can stay `observed`
indefinitely; `mesh status` and `mesh db verify` work the same either way.

**Adopting from a config backup, for a node you can't currently reach:**
`--from-backup` builds the exact same report and does the exact same
writes as a live-device adopt, from a Meshtastic app export instead of a
device — no interface is ever opened. Pass one or two files (repeat the
flag), auto-detected by content; each must be a regular file of at most
8 MiB:

- A **`.cfg` profile** — Radio Config → Backup & Restore → Export in the
  app. Carries names, `channel_url`, full config (including the node's
  own public/private key and any admin keys), the BLE PIN, and an
  optional fixed position. Carries no node id, hardware model, or
  firmware version.
- A **node-db JSON export** — Settings → Export node database in the
  app (`Meshtastic_nodedb_<SHORT>_<ts>.json`). Carries `myNodeNum` and,
  for the exporting node's own entry, its id, hardware model, role, and
  firmware version. Carries no private key, admin keys, region, or
  channel — the two files are complementary.
- A **YAML profile** — `meshtastic --export-config`'s output (the Python
  CLI, not the app). Same content as a `.cfg`.

A backup never asserts its own node id with authority — even a node-db
export's `myNodeNum` is a self-reported value a hand-edited or
mismatched file could get wrong — so `mesh adopt` resolves one from,
in order of strength: an explicit `--node-id`; a `Keys` sheet public-key
match (the backup's own public key already belongs to a registered
`<id>_pub` row); or a paired node-db export's `myNodeNum`. Two of these
disagreeing is a refusal unless `--force` is passed (which then falls
back to the same precedence order). One disagreement is refused even with
`--force`, naming `mesh db renumber OLD NEW` instead: the public key is
`OLD`'s (a live row) while `--node-id` and `myNodeNum` (whichever are
given) both say `NEW`, the id firmware >= 2.8 derives from that key, and
`NEW` has no row. When `--force` overrides a paired
node-db export's `myNodeNum`, that export's entry is ignored; if the
paired profile carries the same public key as that entry, both files
describe the export's node, and `mesh adopt` refuses even with `--force`
rather than file that node's key under another id. If none of them resolve anything,
and `--no-lookup` wasn't passed, `mesh adopt` searches loranet's dump for
a `long_name` match and prints it as a `--node-id` hint — **this is
advisory only**: when the cache directory is untrusted or the contact is
a placeholder, the search is skipped with a warning (nothing is sent)
and the refusal and its `--node-id` advice stand; a name match is never enough on its own to adopt a
node, since names collide and a `.cfg`'s `long_name` is exactly the kind
of thing an attacker crafting a lookalike backup could set. See
[Firmware 2.8 and beyond](firmware-compatibility.md) for the broader
node-identity-trust concern this mirrors.

A `.cfg`'s `channel_url` is decoded and, when the primary channel's PSK
is the full 32-byte AES256 form, recorded as a `<node_id>_psk` row (the
one case this project's `Keys` sheet can hold — see
[Keys sheet](database.md#keys-sheet)); a 1-byte "default preset" or
16-byte AES128 PSK is reported as a warning and never written.
`--no-channel-psk` skips this entirely. A `.cfg`'s `fixed_position`, when
set with a non-zero latitude or longitude, fills `gps_lat`/`gps_lon`/`gps_alt`
(latitude and longitude both 0 is no position, as in a YAML backup). Both,
like `hw_model` and `firmware_version`, are only ever *added* on re-adopt — a
`--from-backup` run that doesn't report one never blanks a value a previous
adopt recorded.

Because a `.cfg`/YAML profile is the one place `mesh adopt` ever sees a
node's *private* key without touching the device, it also runs the
weak-key audit against the node's own keypair (consistency included) —
the live-device path has never done this, since `build_adoption_report`
only audits admin keys.

## `mesh status`

It never writes to a device. In the database it updates two facts by itself, a node's firmware
version when a source has a newer one, and its hardware model when none is recorded; see [What the
websites change in the database](#what-the-websites-change-in-the-database). With `--no-record` it is
strictly read-only.

Data sources: loranet.pl's bulk `https://loranet.pl/nodes.json` dump
(preferred for telemetry) and lorastats.pl per-node queries (last-seen
corroboration); most recent wins, but a last-seen time more than 5 minutes
ahead of the clock (a gateway with a wrong clock) is ignored. With no active
node in the database and no `--node`, neither source is asked and the exit
code is `0`. Whether a node
is online, stale or offline depends on how often it is expected to be heard
(see **Online, stale, offline** below): a client with default settings is
stale after 6 h 45 m and offline after 24 h; nothing is ever stale before
2 h or offline before 24 h.

**Online, stale, offline.** A node is judged against its *expected interval*
`E`, the longest gap a healthy node of its configuration leaves between two
packets, taken from the first of:

| Source (`--json` `expected_interval_source`) | `E` |
|---|---|
| `override` | `--expected-interval HOURS` (every reported node; combine with `--node`) |
| `history` | the mean gap between the hours its [`mesh health`](#mesh-health) history heard it in (last 7 days; needs 3 heard hours; hours after the last heard one do not count, so an outage does not stretch its own interval) |
| `template` | for a template-managed node: the `device.node_info_broadcast_secs` of the template, with the settings of the node's fleet over it (at least 3600 s, the firmware's minimum; unset means the role default of that `device.role`) |
| `role` | its role's node-info default: 3 h; 24 h for `TAK`/`TAK_TRACKER`; 48 h for `CLIENT_HIDDEN`/`REPEATER`, which send none |

`E` is at most 48 h. Then

- stale after `max(2 h, 2 E + E/4)`: two expected packets missed (the firmware
  itself forgets a neighbour after twice its interval), plus a quarter
  interval for send jitter and upload delays;
- offline after `max(24 h, 5 E + E/4)`: five in a row missed, which happens
  well under once a month for a 6-hourly node even at 30% packet loss
  (broadcasts are never retried).

| `E` | stale after | offline after |
|---|---|---|
| 1 h | 2 h 15 m | 24 h |
| 3 h (role default) | 6 h 45 m | 24 h |
| 6 h | 13 h 30 m | 31 h 30 m |
| 12 h | 27 h | 63 h |
| 24 h (TAK) | 54 h | 126 h |

Node info anchors the defaults because every role but `CLIENT_HIDDEN` sends
it, and unlike telemetry and position the firmware never stretches its
interval on a crowded mesh (above 40 nodes online it multiplies those by up to
14 on `LONG_FAST`), nor holds it back below 40% channel utilization; device
telemetry is also off by default in recent firmware. `--stale-after` and
`--offline-after` (default 2 and 24 hours) are the floors, so
`--expected-interval 0.5` gives the fixed 2 h / 24 h thresholds of earlier
versions. The template is the one `MESHPROVISION_TEMPLATE_PATH` names: a
missing file is skipped silently, one that does not load with one warning;
with `--expected-interval` only its interval is unused (its modem preset is
still shown, see [`mesh health`](#mesh-health)). A node in a fleet takes the
interval and preset of its own fleet (see **Fleets** below). `--json` gives each
node's `expected_interval_seconds`, `expected_interval_source`,
`stale_after_seconds` and `offline_after_seconds`; the top-level `thresholds`
are the floors. Learning reads the history files only (no request); a node
gets a history from `mesh health`, `mesh status --detail full` or the refresh
below.

`--region` (repeatable) names the lorastats region(s) to query, in order. It
overrides `MESHPROVISION_LORASTATS_REGIONS` (comma-separated). Regions are
matched exactly as typed, after Unicode NFC normalization (so `Zachód` typed
with a combining accent is the same region, and a region given twice is
queried once); `Zachód` and `zachód` are different regions to this tool. At
most 16 regions can be given.

**Region list.** When neither is given, `mesh status` asks the regions
lorastats.pl publishes in its own site navigation (`Warszawa`, `Zachód`,
`Gdańsk`, ... at the time of writing; they can change). lorastats.pl has no
API that lists them, so mesh reads the region links of one server-rendered
page, `https://lorastats.pl/Nodes`, although lorastats.pl asks API clients
not to scrape its HTML pages and bans IP addresses that do. To keep that to
one request a week:

- the page is requested only when no region is configured;
- the list is kept in `lorastats_region_list.json` in the cache directory for
  7 days; `--no-cache`, `--force-refresh` and `--watch` polls never request
  it again, only `mesh status --refresh-regions` does (refused when regions
  are configured), and at most once per `mesh` process;
- a request that fails (an error, or a page that names no region) is asked
  only once, without the usual retries, and is recorded in the same file: no
  `mesh` process requests the page again for a day (`--refresh-regions`
  still does);
- only the link targets are read: no script runs, no link is followed,
  nothing of the page is logged, and every name must pass the same check as
  `--region`.

If the page cannot be read (or names no region) the cached list is used, with
a warning, however old; without one, lorastats is reported as a failed source
whose hint asks you to set `MESHPROVISION_LORASTATS_REGIONS`. Both also hold,
without a request, for the day after a failed one. There is no
built-in list. To never request the page, configure the regions, for example
`MESHPROVISION_LORASTATS_REGIONS=Zachód,Warszawa`.

**Which region a node is in.** lorastats.pl only answers for a node in the
region it lives in (by its last reported position); any other region answers
like "no data". With more than one region, `mesh status` learns where each
node lives:

- the region a node was last found in is remembered in
  `lorastats_regions.json` in the cache directory (for 30 days) and asked
  first, alone, while it keeps answering with a record of the node heard in
  the last 24 hours (`mesh status`'s offline floor, so a node heard every few
  hours costs one request); a remembered region that is no longer in the list
  is ignored;
- otherwise lorastats.pl's region-free status endpoint is asked first: a node
  it does not know (HTTP 404) is not asked about in any region, and not asked
  about again for an hour; for a known one the regions are asked in order
  until one answers with such a record;
- a region's record heard longer ago does not end the search (a node moved to
  another region leaves its old record behind): the other regions are asked
  too, once each, and the freshest record wins and is remembered (the
  remembered region, else the earlier one, on a tie). A region that fails
  then ends the search with the record in hand instead of failing lorastats
  for the run.

So each node costs one request when its remembered region answers with a
fresh record, one when
lorastats does not know it, and at most one more than the number of regions
otherwise (with lorastats.pl's 10 regions: 11, at most 17 with 16 regions).
Reading the region list adds one request a week. A single region is asked
directly, one request per node, and the region is still remembered for `mesh
network`. A status answer other than 200, 404 or 500
makes lorastats a failed source for that run. `--json` names the region a
node was found in as `lorastats_region` (`null` when lorastats did not report
the node).

```bash
mesh status
mesh status --json
mesh status --node deadbe01 --node '!a0cb5cc4'
mesh status --fleet hilltops --fleet friends
mesh status --source loranet
mesh status --region Zachód --region Gdańsk
mesh status --refresh-regions
mesh status --stale-after 1 --offline-after 12
mesh status --node deadbe01 --expected-interval 6
mesh status --watch --interval 60
mesh --no-cache status --json
mesh status --no-fail-on-offline
mesh status --detail brief
mesh status --detail full
mesh status --no-history-refresh
```

| Option | Meaning |
|---|---|
| `--json` | Emit JSON instead of a table |
| `--watch` | Poll repeatedly instead of running once |
| `--interval` | Poll interval, in seconds (`--watch` only); defaults to the cache TTL (at least 5 s, at most one week) |
| `--node` | Report on this node only, by its id or [short name](#how-a-node-is-named) (repeatable) |
| `--fleet` | Report on the active nodes of this fleet only (repeatable; not together with `--node`) |
| `--source` | Restrict to `loranet` or `lorastats` (repeatable) |
| `--region` | lorastats region to query (repeatable; overrides `MESHPROVISION_LORASTATS_REGIONS`) |
| `--refresh-regions` | Read the lorastats region list from lorastats.pl again now, instead of the cached one (only when no region is configured) |
| `--stale-after` | Hours a node is online for at least (default 2); its expected interval can make it longer |
| `--offline-after` | Hours before a node can be offline, at least (default 24); its expected interval can make it longer |
| `--expected-interval` | Expect every reported node every HOURS (at most 48) instead of the learned interval; 0.5 gives the fixed thresholds |
| `--detail` | Table columns: `brief`, `default` (the default) or `full` (below) |
| `--history-refresh`, `--no-history-refresh` | Whether the table refreshes a node's health history over an hour old (on by default, below) |
| `--record` / `--no-record` | Whether a newer firmware version from the sources, or a hardware model where none is recorded, goes to the node's row. On by default (see [What the websites change in the database](#what-the-websites-change-in-the-database)) |
| `--fail-on-offline`, `--no-fail-on-offline` | Whether an offline or unseen database node, or a stale one watched as `critical`, makes the exit code non-zero (on by default, below) |

The table columns are: Node, Short, Long, Mgmt, Status, Last seen, Every,
Timestamp, Metrics, Batt, Volt, ChUtil, AirTx, Seen By, Uptime; the default
view leaves out Node and Mgmt (they are in `--json` and `--detail full`),
so there a node without a short name shows its node id under Short.
Node, Short and Status are never cut short or wrapped, however narrow the
terminal; the other columns are squeezed to make room.

When the node has a local health history (see `mesh health`), a `Batt`,
`Volt`, `ChUtil` or `AirTx` reading is followed by an arrow: `↑` when it went
up, `↓` when it went down, green when that is good for the node (a higher
battery or voltage, a lower channel or air utilization) and red when it is
bad, or a yellow `~` for little change (under 2 % battery, 0.05 V, 1 point of
channel utilization or 0.5 point of air utilization). The reading shown in
the table (from when the device last reported its metrics) is compared with
the median of the history readings in the 6 hours before it; when there are
none, with the previous history reading, but only if no reading was probably
missed in between (it is at most 1.5 typical gaps away, the typical gap being
the median gap between the node's earlier readings, else its expected
interval). A battery shown as `powered` (external power) or `-` gets no arrow,
and a history that is stale against the shown reading gives no arrow rather
than an old one (the table refreshes histories over an hour old, see below).
No baseline, no arrow.

**`--detail`** chooses the table's columns; `--json` is the same for `brief`
and `default`.

- `default`: the columns above without Node and Mgmt, exactly as without `--detail`.
- `brief`: Node, Short, Status, Last seen, Batt, Seen By, Uptime -- the least
  that tells, at a glance, which node it is, whether and when it was last
  heard, whether its battery holds, whether gateways still relay it and
  whether it rebooted recently.
- `full`: all the columns above plus the health of [`mesh health`](#mesh-health)
  over 7 days for every reported node: Health (the verdict), Pkt/h, GWs,
  Direct, Hops max/limit, SNR median, Top relay, and a caption line on the
  refresh. It refreshes each node's history exactly as `mesh health` does
  (two lorastats requests per node with a known region, at most once every 10
  minutes, never a gateway check; `--watch` polls share that interval), so it
  costs up to `2 N` requests more than `default`, and none within 10 minutes
  of the previous refresh. `--json` keeps every key and adds `health` per
  node (as in `mesh health --json`) and a top-level `health` (`days`,
  `network_requests`, `refresh`, `failures`); each node's `availability`,
  `expected_interval_*`, `stale_after_seconds` and `offline_after_seconds`
  come from its refreshed history, as do Status and Every. The exit code is
  decided as without `--detail`, from those statuses: health verdicts and
  refresh failures do not change it (use `mesh health` for that).

The table (`default` and `brief`, not `--json`) refreshes the health history of
a node with a known lorastats region when it is over an hour old, so that the
trend arrows have something recent to compare with and the expected interval
learns from fresh data: two lorastats requests per such node (packet reports
and decoded packets, only what is new since the last refresh), at most once an
hour per node, also across `--watch` polls, never a gateway check. The
refreshed histories already count for that run: Every, Status and the exit
code use the interval they give (an `--expected-interval` override stays). A
failed refresh is logged and does not change the table or the exit code; once
lorastats fails with a 5xx, a transport error or a 429, no other node is asked
about in that run (see `mesh health`).
`--no-history-refresh` skips it (the stored histories are still read;
`--history-refresh`, the default, keeps it), and `--json` and `--source
loranet` never make it.

- **Every** is the node's expected interval `E` (see above), gray when it is
  only its role's default.
- **Metrics** is how long ago the device last reported its metrics (loranet's
  `lastDeviceMetrics`); `Batt`, `Volt`, `ChUtil` and `AirTx` are as of that
  moment, which can be much older than `Last seen` (a node that is still
  relayed by gateways keeps a fresh `Last seen`). Each reading comes from the
  first source that has it, so one loranet left out is lorastats' and can be
  of another time than `Metrics` says (its trend arrow too). A battery level
  of 0% or less is shown as `-`: it is no reading (a node without a battery
  sensor reports 0).
- **Seen By** is `1d/7d/30d`: how many distinct MQTT gateway topics relayed the
  node within the last day, week and month (loranet's `seenBy`; its map-report
  topic `.../map/` is not a gateway and is not counted, nor is the node's own
  topic: a node that only uplinks itself is seen by 0, but its packets still
  count for Last seen). A node that uplinks its own packets over MQTT gets a
  trailing `@` after the counts: green when it did within the last day, dim up
  to 30 days, none when older or never (`self_uplink_seen` in `--json`). It is not a
  radio-neighbour count. `--json` keeps `neighbor_count` (all time, gateways only) and adds
  `seen_by_counts` (`day`/`week`/`month`), `last_device_metrics` and
  `last_boot`.
- **Uptime** is the time since the last boot: `now - LastBoot` from lorastats
  for an online node. For a stale, offline or unknown node it is the uptime
  as of `Last seen` (`Last seen - LastBoot`, drawn gray), since the node may
  have gone down after that. It is `-` when no source reports a boot time,
  and also when the device's own metrics show a reboot after that `LastBoot`
  (the uptime they report is more than 65 minutes shorter than the time from
  `LastBoot` to those metrics). The uptime a device sends with its metrics is
  not used as a fallback, since it is as old as those metrics.

Colors mark individual cells, not whole rows. `Status` is green / yellow / red
for online / stale / offline. `Last seen`, `Timestamp`, `Metrics` and the four
readings fade green (within 24 h), yellow (2 days), orange (7 days) and red
(older), each tier stretched to the node's own thresholds: green at least
until the node is stale, yellow and orange at least until it is offline (so
the colors only differ from the fixed tiers for a node expected less often
than about every 9 h 36 m); gray means the timestamp is unknown. A reading that is itself
suspicious is drawn bold orange, and an alarming one bold red, whatever its
age: battery at or below 20% / 10%, voltage at or below 3.5 V / 3.3 V,
channel utilization above 25% / 40%, transmit air utilization above 5% / 10%.
`Seen By` is orange when no gateway relayed the node for a week and red when
none did for a month, unless it uplinks itself (marked `@`): then it stays
orange, heard but by no other gateway; `Uptime` is orange under an hour (a recent reboot) and
gray for a node that is not online.
These thresholds are heuristics, not firmware limits.

Short/Long prefer the most recently observed name; a node no source has seen
this run still shows the name already on file in the `Nodes` sheet, so it
stays identifiable instead of rendering `-`.

**Timestamps.** The table's `Timestamp` column and the summary caption's
`data as of` clause (below) render in the machine's local timezone (the
standard `TZ` environment variable overrides it, same as any other
timezone-aware program); `--json` stays UTC (`Z`-suffixed) throughout, so
scripted consumers get byte-identical output regardless of the host's
timezone or DST. Since every row is in that same one zone, it's named once
in the column header (`Timestamp (CEST)`) rather than repeated per row.

The summary caption also states how stale the report is, per source, since
a status run can be served entirely from the HTTP cache: `data as of
loranet 14:28:03, lorastats 14:32:10 CEST` is when that source's data was
actually last fetched from the network — not "now" — so a cache hit never
masquerades as fresh data. `--json` carries the same information, in UTC,
under `data_as_of`.

`--watch` respects the cache TTL (default poll interval = the cache TTL,
floored at 5 s, capped at one week) and
prints a per-poll cache hit/miss/request line to stderr. With `--no-cache`,
only the first successful poll bypasses the cache; later polls respect the
TTL like a plain `--watch` (lower `--cache-ttl` for fresher data), so a
short `--interval` never re-queries lorastats for every node on every poll. `--interval`
takes 1 s up to one week, `--stale-after`/`--offline-after` up to
1000000 hours and `--expected-interval` up to 48 hours (all above 0); a value
outside that range, `nan` or `inf` is a usage error (exit code `2`).

`--fail-on-offline` is **on by default**: an offline node, a database node no
source gives a last-seen time for (`unknown`: no source reports it, or none
that does says when it was last seen; not an archived one, nor a `--node` that
is not in the database), or any source failure, exits `7`. So does a node
provisioned moments ago that no source reports yet, and so does a source
that answered but had an entry it could not parse (`skipped_entries` in
`--json`) or a field it could not convert (`field_coercions`). Pass
`--no-fail-on-offline` to suppress that for offline and unseen nodes (a
source failure, a skipped entry or a failed field conversion still exits
`7`). The summary line counts the unseen nodes
("without a last-seen time") and `--json` gives their number as `unseen`.
A node's [watch level](#watch-levels) changes which of its states count: a
`critical` one also when stale (the summary line then has `1 stale critical
node(s)`), a `quiet` one never.

**Renumber hints.** When the key data [`mesh network`](#mesh-network)
stored shows a reported node's recorded public key advertised on the id
firmware 2.8 derives from it (the evidence
[`mesh db renumber`](#mesh-db) without arguments lists), a line below the
table says so, for example ``!cf1a2b18 Nod4: now !081a2b05 on firmware
2.8; run `mesh db renumber cf1a2b18` `` (`may now be` when the old id was
not heard in the week before, which a clone looks like too). A move
`mesh db renumber OLD` would refuse says why instead of naming the
command, as the list does: `!cf1a2b18 Nod4: heard as !081a2b05 on firmware
2.8, but a renumber is refused: ...`. At most three are named, those sure
to have moved first, then how many more (`, some possibly clones` when one
of the rest is a `may now be`). Only the stored data is read, never fetched for this; the exit
code does not change. `--json` adds `renumber` (each `old`, `new`,
`short_name`, `confirmed`, `last_heard`, `regions`, `command`: the line's
command, with the `--db-path`, `--template-path` or `--env-file` given on
the command line, `refused`: why `command` would be refused, else `null`;
empty without any), every other key kept.

**Cache note:** every outbound request goes through the TTL disk cache; a
second run inside the TTL performs zero network calls. A response that is
rejected as invalid (a maintenance or error page served with HTTP 200, an
empty or unrecognised loranet dump) is dropped from the cache, so the next
run fetches it again instead of failing until the TTL expires. `--no-cache` /
`--force-refresh` bypasses reads but still writes the response back.
Otherwise, lorastats responses are reused for at least 60 s (status-endpoint
answers for at least an hour), even with `--cache-ttl 0`, so a short `--watch
--interval` cannot query lorastats about every node on every poll; the
loranet.pl dump (~13 MB) is likewise reused for at least 60 s, so
`--cache-ttl 0` with `--watch` does not download it every 5 s. The
remembered regions are used with `--no-cache` too. A host that answers HTTP 429 (rate limited) is not
asked again by any `mesh` process using the same cache directory for the
`Retry-After` time it gave (10 minutes when it gave none, at most a day): the
cool-down is kept in `rate_limits.json` in the cache directory, so a cron'd or
repeated `mesh status` or `mesh health` waits too, and `--no-cache`,
`--force-refresh` and `--cache-ttl 0` do not skip it. Meanwhile each run (and
`--watch` poll) lists that source as failed and says when it will retry. A
request refused this way does not count as a failed read of the lorastats
region list page.

**Archived nodes** (see `mesh db forget` below) are excluded from the
default report and from `--fleet` — an explicit `--node` request for one
still wins.

**Fleets.** When a reported node is in a [fleet](#mesh-fleet), the table has
a `Fleet` column (not with `--detail brief`) and each node in `--json` a
`fleet` key, `null` for a node in none; otherwise neither is there. `--fleet
NAME` limits the report, its requests and its exit code to that fleet's
active nodes, in the order of the database. A name that neither
[`fleets.yaml`](configuration.md#fleets-fleetsyaml) defines nor any row has
is refused with exit code `2`, naming the known fleets; a known fleet without
active nodes gives an empty report and exit code `0`.

A template-managed node's expected interval (so when it is stale or offline)
and the modem preset shown when no source reports one come from the template
with its own fleet's settings over it. A fleet that the file does not define,
a missing file or one that does not load is a warning, never a failure: the
nodes are shown under the name in their row and judged with the template
alone, and watched as `normal` unless their own `watch` cell says otherwise.
`--watch` reads the file once, when it starts, and gives each such
warning once. The nodes of a `manage: false` fleet are shown, and count in
the exit code, like any other, unless they are watched as
[`quiet`](#watch-levels).

### What the websites change in the database

`mesh status`, `mesh health` and `mesh network` get facts about your nodes from loranet.pl and
lorastats.pl anyway (`mesh network keys` and `impact` from lorastats.pl only). When a firmware
version is newer than the row's, or the row has no hardware model, they write it to the row, without
asking, and STDERR has a line for each cell:

```text
recorded: Hilltop firmware 2.8.3.2611010000 -> 2.8.4.2612281054 (loranet 22:48)
recorded: Hilltop hardware (empty) -> RAK4631 (loranet 22:48)
```

No further request is made for it. Only `firmware_version` and an empty `hw_model` are written, and
the `main_chipset` that follows from the model. `last_updated_ts` stays as it is.

**A website counts less than the node itself, and less than you.** A value is left out when:

- the node has no row, or an archived one;
- the row's `last_updated_ts`, or an answer of the node about the same fact, is newer than the
  website's value or less than 5 minutes older. A firmware version from loranet.pl is as old as the
  node's last map report, not as its last packet;
- the row has another hardware model. The board behind a node does not change, so this is a finding
  and not an update: `mesh health` goes on to report it as drift;
- the row had the same value as the website once and was changed since, by you or by the node's
  answer, and the website still says the same. Only another version from the website counts again;
- the source does not say from when the value is (lorastats.pl never does). It then fills an empty
  cell only;
- it is dated in the future, or is not a whole version or a known model;
- the stored data of `mesh network` last heard the node with another key than the recorded one, since
  the row was updated.

An older version from a newer report is recorded, with `(older than before)` after it.

**Names, role and region are never written.** When a source has other ones than the row, STDERR
says so in one line, and [`mesh db learned --differs`](#mesh-db) lists them, with the values left out
above that are not simply out of date:

```text
1 node differs from loranet: see `mesh db learned --differs`
```

**When it cannot be saved**, the report is the same and so is the exit code. A line `not recorded
(database busy)`, or with another reason, says so; the next run tries again. While LibreOffice has
the file open it is left alone: `not recorded (open in LibreOffice)`.

**`--json`** has three more keys at its end: `recorded` (each `node_id`, `column`, `before`,
`after`, `is_older`, `source`, `observed_at`), `not_recorded` (`null`, or `database_busy`,
`database_open`, `database_error`, `no_database` or `turned_off`) and `differs` (each `node_id`,
`column`, `recorded`, `observed`, `reason`, `source`, `observed_at`; `null` when nothing was
compared). `reason` is `null` for a name, role or region, else `direct_is_newer`,
`model_is_recorded`, `changed_since`, `not_dated` or `wrong_key`.

**To switch it off**, give `--no-record`, or set `MESHPROVISION_NO_AUTO_RECORD=1` in the environment
or in `.env`; `--record` turns it on for one run then. Nothing is compared or noted either.
`--no-fetch` learns nothing, as it asks nobody.

## `mesh health`

Per-node health and importance from lorastats.pl's packet reports, with a
local 30-day history. It never writes to a device; in the database it updates a node's
firmware version and fills in a missing hardware model, as [`mesh status`
does](#what-the-websites-change-in-the-database). Besides what `mesh status` writes it keeps one
history file per node in the cache directory.

```bash
mesh health                     # every active node, one row each
mesh health ab1a2b57            # one node in detail (several can be given)
mesh health --fleet hilltops    # one fleet's active nodes, one row each
mesh health --days 30 --json
mesh health --no-fetch          # history and database only, no request at all
mesh health --refresh           # refresh even if refreshed in the last 10 minutes
```

| Option | Meaning |
|---|---|
| `NODE` (any number) | Report on these nodes in detail instead of every active node in a table; also checks what each uplinked as an MQTT gateway |
| `--fleet NAME` | Report on the active nodes of this fleet only, one row each (repeatable; not together with `NODE`). Importance still counts all your nodes. The `Fleet` column, the `fleet` key, unknown names and warnings are as for [`mesh status`](#mesh-status) |
| `--days N` | Window of the history to judge, 1 to 30 days (default 7) |
| `--no-fetch` | Ask nothing: use the local history and the database only (no `MESHPROVISION_CONTACT` needed, nor checked) |
| `--refresh` | Refresh the history even if it was refreshed in the last 10 minutes (still at most once a minute per node); refused with `--no-fetch` |
| `--record` / `--no-record` | Whether a newer firmware version from the sources, or a hardware model where none is recorded, goes to the node's row. On by default (see [What the websites change in the database](#what-the-websites-change-in-the-database)) |
| `--expected-interval HOURS` | Every reported node's expected interval (above 0, at most 48), as for `mesh status`; without it each node's is learned from its history, else taken from the template or its role |
| `--json` | Emit one JSON document instead of text |

The regions are those of `mesh status` (`MESHPROVISION_LORASTATS_REGIONS`, else
lorastats.pl's region list); global `--no-cache` applies to the `mesh status`
part. Exit code `7` when any node's verdict is `crit`, any source or refresh
failed, or (unless `--no-fetch`) a database node that is not archived is
`unknown` (no history and no source has heard it, as `mesh status` counts it),
else `0`. The verdict of a node watched as [`quiet`](#watch-levels) does not
count. With no active node in the database and no `NODE` given there is
nothing to ask: no request is made (`--json`: `fetched` is `false`,
`network_requests` `0`) and the exit code is `0`.

**Keys.** Below the table a `Keys:` line sums up the fleet's findings of
[`mesh network keys`](#mesh-network-keys) over its 30-day window: how many of
our keys another id advertises, clones with our nodes, our ids with another
key, how many are critical, and how old each region's data is. Our regions'
key data more than a week old (or never fetched) is fetched first, raw
packets only (at most the last 24 hours for a region fetched before;
everything lorastats keeps, about a day, for one never fetched; not with
`--no-fetch`); a failure is a
dim note, never a failure of the run. `--json` has `keys` (`checked`,
`our_key_elsewhere`, `clones_with_ours`, `other_key_on_ours`, `critical`,
`findings`, `data_as_of`, `stale_regions`, `note` (the coverage caveat),
`notes`, `renumber`; `null` when it could not be made) and `key_notes`. Key findings never change the exit code: `mesh
network keys` exits `6` for them. Below the `Keys:` line, a fleet node
heard on its firmware 2.8 key-derived id gets the same renumber hint as in
`mesh status` (`renumber` in `keys`, the same fields).

**What it asks, and how often.** `mesh health` first runs the collection of
`mesh status` for the reported nodes (same requests, same caching, see above).
Then, for every reported node that lorastats reported in a region (a node whose
region is not known is never looked for and shows "without lorastats data"),
it refreshes the node's history with two requests:
`/API/{region}/PacketReports/JSON?fromNode=<id>&since=<time>` and
`/API/{region}/PacketsParsed/JSON?fromNode=<id>&since=<time>`. With `NODE`
arguments it adds `/API/{region}/PacketReports/JSON?gateway=<id>&since=<1 h
ago>` for each, at most once an hour per node. A node's history is refreshed
at most once every 10 minutes (once a minute with `--refresh`), counted from
the refresh stored in its history file and, within one process, from the last
attempt even if it failed or could not be stored. So, beyond `mesh status`:

| Case | lorastats requests |
|---|---|
| a node refreshed in the last 10 minutes (1 minute with `--refresh`) | 0 |
| a node without a known lorastats region | 0 |
| a due node | 2 |
| a due node with `mesh health NODE` | 3 (the gateway check at most once an hour) |
| a region of ours whose key data is more than a week old (or never fetched), for the `Keys:` line | 1 raw-packets request (`/API/{region}/PacketsRaw/JSON`; up to about 25 MB for a busy region never fetched); more, up to 5, only when an answer exceeds the size cap and is asked again for a shorter window |
| `--no-fetch` | 0 (and no other request either) |
| worst case, `N` due nodes, `R` stale regions (at most 4) | `2 N + R`, `3 N + R` with `NODE` arguments (`R` more only if an answer exceeds the size cap: up to 5 per region) |

plus the HTTP client's usual retries of a request that failed with a 5xx or
transport error. One such failure (after its retries), or a 429, stops the
refresh: no other node, and no gateway check, is asked about in that run (or
`--watch` poll), and each is reported as failed ("not asked: lorastats failed
for ..."), so lorastats being down costs one node's retries instead of every
node's. A failure of one node's own answer (a 404, an unusable or over-large
body) does not stop the others, and boot times are recorded either way. The
answers are fetched fresh, at most 8 MiB each, and not kept in the HTTP cache
(each `since` is a different URL); after a 429 answer no further lorastats
request is sent, by this or any other `mesh` process, for the cool-down
`mesh status` documents.

**The history.** lorastats keeps its reports for only a day or two, so each
node's history is kept in `health/<node id>.json` in the cache directory, for
30 days: per UTC hour the receptions, packets, direct receptions, receptions
per gateway and per relay byte (the busiest 64 of each), per hop count and per
whole-dB SNR step, an RSSI sum/min/max and the decoded packets per port and
per `HopStart`; plus the telemetry readings, local-stats counters, positions,
the newest node info, neighbours, boot times (lorastats' `LastBoot` as `mesh
status` saw it) and gateway checks. A refresh asks from one hour before the
start of the hour of the previous one (the extra hour absorbs a Warsaw-time
`since` misread around a DST change) and *replaces* those hours rather than
adding to them, so running it twice, or two `mesh` processes running it at
once, never counts a packet twice. An hour that lorastats was asked about,
still holds and heard nothing in is recorded as silent; an hour nobody asked
about stays unknown. lorastats deletes its oldest reports first, so it is
taken to hold every hour from that of the oldest reception it returned, and
the last 24 hours (a node's first refresh records silent hours only from its
oldest reception on, at most 30 days back; that reception's time is trusted,
so one wrongly dated weeks back makes every hour since then that heard nothing
a silent one rather than an unknown one). Everything older than 30 days is
dropped on every write, a file is at most 2 MiB (the oldest days go first),
and a file not written for 30 days is deleted. The files of the nodes a run
refreshes are never deleted by it; of the other files the least recently
written go first while there are more than 128 files (or than the run's nodes
plus 32) or they take more than 256 MiB in all, so a fleet of more than 128
nodes keeps every node's history; a month of a node heard by 10-30 gateways an
hour takes 0.5-1 MB. Files are written atomically and owner-only; a missing,
corrupt or foreign file reads as an empty history. Deleting the directory only
loses the history.

**The table** (no `NODE`): Node, Short, Verdict, Importance, Last heard (the
newer of the last reception in the history and `mesh status`'s last seen),
Every (the node's expected interval, see [`mesh status`](#mesh-status)), Pkt/h, GWs (distinct gateways in the window besides the node itself), Direct (share of direct
receptions), Hops max/limit (most hops seen / the node's `HopStart`; `?` when
unknown), SNR median, Top relay (busiest relay byte and its share), Batt (the
reading the battery rule judges: the newest battery reading from the history or
`mesh status` within 24 h, or within the node's stale threshold when longer,
`powered` when that is external power, so a node plugged in since a low
reading shows `powered`; when every reading is older, the newest in
gray), and the first two reasons. The caption counts the nodes that differ from
the database (see **Drift** below). **The detailed report** (`NODE`) shows the expected interval, where it came
from and the stale and offline thresholds it gives, every metric with its
sample size, the gateways, hop counts, relays (with the node of ours each
byte likely is), decoded packets per port, battery trend, local stats, boots,
neighbours, the gateway check, every finding and suggestion, the drift from the
database, and the limits below. `--json` carries all of it:

| Level | Keys |
|---|---|
| top | `generated_at`, `days`, `fetched`, `network_requests`, `failures` (per source or node), `refresh` (`refreshed`, `no_region`, `skipped_rows`; `null` with `--no-fetch`), `keys`, `key_notes` (see Keys above), `nodes` |
| each node | `node_id`, `display`, `short_name`, `long_name`, `lorastats_region`, `role`, `history_fetched_at`, `expected_interval_seconds`, `expected_interval_source`, `stale_after_seconds`, `offline_after_seconds`, `modem_preset`, `online_local_nodes`, `verdict`, `findings`, `importance`, `suggestions`, `drift`, `metrics`, and `fleet` and `watch` as in `mesh status` |

**Verdict.** `crit` if any rule below says so, else `warn` if any does, else
`ok`; `unknown` when there is no history and no last-seen time at all. Each
node is judged against its own expected interval `E` and the stale and offline
thresholds it gives, exactly as in [`mesh status`](#mesh-status); a history
refreshed by this run already counts (it replaces a template or role default,
never `--expected-interval`). These are heuristics, not firmware limits:

| Rule | Warn | Crit | Why |
|---|---|---|---|
| not heard (history or `mesh status`) | over its stale threshold (at least 2 h) | over its offline threshold (at least 24 h) | `mesh status`'s own thresholds for the node |
| never heard in the covered hours | covered hours over its stale threshold | over its offline threshold (fewer: `unknown`, not heard yet) | a node expected every 6 h may be unheard for a few hours of history |
| battery (newest reading within 24 h, or within its stale threshold when longer, unless it is external power; 0% ignored) | at or below 20% | at or below 10% | as `mesh status` colours it |
| battery trend (6+ readings over 12+ h; not when the battery reading above is external power) | falling 10 points a day or faster | | a node that will be flat within days |
| one gateway only besides the node itself, or none but itself (20+ receptions) | yes | | one gateway failing loses the node; its own uplinks show nothing of its reach |
| boots in the window | 3 or more per 7 days (3 for any window up to a week, 13 for 30 days) | | crashes or brown-outs |
| mean channel utilization | over 25% | over 40% | firmware delays sends above 25% |
| mean transmit air utilization | over 5% | over 10% | 10% is the common duty-cycle limit |
| longest run of silent covered hours | 5 `E` or more, at least 6 | | outages hidden by a fresh last-seen (as long as the offline rule, so a few lost packets of a slow node do not count) |

For a node watched as [`critical`](#watch-levels) six of these rules have no
warning, only `crit`, at the thresholds under Warn: not heard, never heard in
the covered hours (when that is a warning: fewer covered hours stay `unknown`),
battery (not its trend), one gateway only, boots, and the longest run of silent
hours.

**Importance** (`high` from 5 points, `medium` from 2, else `low`) counts what
our other nodes (the active database nodes and any `NODE` asked for) would lose
without the node: 3 if it is an MQTT gateway (it uplinks its own packets or one
of ours, or its gateway check saw it uplink anything); 3 per node of ours it is
the only gateway of (with 20+ receptions); 2 per node of ours whose busiest
relay byte is unambiguously its own and carried at least half of that node's
relayed receptions (20+); 1 for a router role (`ROUTER`, `ROUTER_LATE`,
`ROUTER_CLIENT`, `REPEATER`). A node watched as [`quiet`](#watch-levels) is
none of these others: its traffic makes no other node more important. It gets
an importance itself.

The level is then raised to how much the node's **region** relied on it, when
[`mesh network`](#mesh-network) stored that region at most 48 hours ago: the
node's [impact level](#mesh-network-impact) in the 24 hours before the fetch,
every other node counting, in the region where it matters most (as the
`mesh provision` maintenance warning reads it). Only `medium` or `high` counts;
the level is the higher of the two, never a sum, and the score stays the fleet
points. The detail then reads, for example, `Importance: high (fleet score 4:
medium; region Zachód: high)`, with a last reason line `region Zachód (mesh
network data of 2026-11-01 10:00:00 CET): carried 16.0% of relayed traffic;
only first hop of 12 nodes; 15 nodes and 9 gateways got at least half of their
relayed receptions through it`. The table's Importance column shows the
raised level. The importance itself only reads the store and never fetches;
the `Keys:` summary (above) may first have refreshed a region whose key data
is more than a week old (not with `--no-fetch`), and the importance then
reads that data. Without fresh data, or when the
region rates the node `low`, the level and the detail are the fleet
score's alone. In `--json`,
`importance` adds `fleet_level` (the level from the points alone) and
`network`: `null`, or `region`, `data_as_of`, `level`, `carried_share`,
`sole_first_hop_for`, `origins_relying`, `gateways_relying` and
`only_gateway_for` (counts).

**Suggestions** are worded as such; nothing is ever changed on a node:

| Suggestion | When |
|---|---|
| lower the hop limit to `max(3, most hops seen + 1)` | its `HopStart` is above that, from 20+ receptions with a hop count |
| longer telemetry interval | more than the preset's limit (below) of telemetry packets an hour on a channel busier than 25% |
| longer position interval or smart position | more than the preset's limit of position packets an hour |
| a faster preset for the whole mesh | a `LONG_*` preset and more than 60 nodes online around the node (its own count, from its loranet map report) |
| check the role | a `CLIENT_MUTE` whose id byte is the busiest relay of one of our nodes (a byte collision, or the role is not what it reports) |
| check a router's placement | a router role uplinked by fewer than 3 gateways besides itself (20+ receptions) |
| another router within its reach | one relay byte carried 80%+ of its relayed receptions (20+) |

**Drift from the database.** For each active, template-managed node whose
row a device run has filled (it has a firmware version and a `last_updated_ts`), `mesh health`
compares what it already collected with the row; it asks nothing more of
anyone, and the node is never contacted. The short and long names and the
role come from the newest node info in the node's history, the hardware
model from `mesh status`'s sources, heard when the source that reports it
last saw the node (not when another source did). A value counts only when
it was heard in the last 7 days, more than 5 minutes after the row was
last updated (a node announces a new name with its next node info, every 3
hours by default), and when both sides have it: an empty cell, a role
lorastats does not name, or a hardware model this installation does not
know is not compared. Drift never changes the verdict or the exit code.
The detail lists each difference with where and when it was heard, and
`--json` has `drift`: a list of `{field, recorded, observed, source,
seen_at}`, `source` being `node_info` or `sources`. `mesh status --json
--detail full` carries the same list in each node's `health`. Rows `mesh
adopt` records (observed, not template-managed) are not judged: their
names are their owners' to change. Names and role are compared only for
nodes whose node info lorastats decodes (a node on a private primary
channel key gets none, and so no name or role drift). A name the firmware
truncated shows as drift until the row is fixed. To bring a node back to
its row, run `mesh provision` with the node connected.

**Presets.** The preset is the newest one loranet reports for the node (only
with a map report), else, for a template-managed node, the template's
`lora.modem_preset` (when `lora.use_preset` is on); `--json` has it as
`modem_preset`, with `online_local_nodes`. The chatty limit is an airtime
budget: 2 packets an hour on `LONG_FAST`, i.e. about 1.1 s of
airtime an hour, converted with a typical 40-byte packet's airtime per preset
and kept between 1 (a second or more per packet on `LONG_MODERATE` and
`LONG_SLOW`) and 6 an hour (a lot from one node on any shared mesh, however
cheap):

| Preset | ms per packet | Limit (packets an hour) |
|---|---|---|
| `SHORT_TURBO`, `SHORT_FAST`, `SHORT_SLOW`, `MEDIUM_TURBO`, `MEDIUM_FAST` | 23-160 | 6 |
| `MEDIUM_SLOW` | 300 | 3.7 |
| `LONG_TURBO` | 378 | 3.0 |
| `LONG_FAST`, or unknown | 559 | 2 |
| `LONG_MODERATE`, `LONG_SLOW` | 1642, 3023 | 1 |

Channel and transmit air utilization are judged the same on every preset:
they are shares of time, and 25% / 40% are where the firmware itself holds
back telemetry and position / node info, 5% and 10% the EU duty cycle's
polite and legal transmit limits; a faster preset only takes more nodes to get
there. The hop-limit suggestion does not depend on the preset either: no
guidance distinguishes presets, and it never suggests fewer hops than were
seen.

**How the numbers are computed, and their limits.**

- A *reception* is one `PacketReports` row: one packet uplinked by one MQTT
  gateway. Whether the gateway heard it over radio or MQTT cannot be told, so
  "heard by" means "uplinked by".
- *Direct* means the last transmitter (`RelayNode`, the last byte of its id)
  is the node itself; another node with the same last byte relaying it counts
  as direct too (1 in 256 per relay).
- *Hops* are `HopStart - HopLimit`, and only decoded packets
  (`PacketsParsed`, joined by packet id) carry `HopStart`: in the data seen
  so far a few percent of the receptions. The hop counts are that sample (the
  `decoded` share is shown), and the hop limit is the node's most common
  `HopStart`.
- *Relays* are known by their last id byte only; a byte is named as a node of
  ours only when exactly one has it, and then as "likely".
- *RSSI* is shown as lorastats gives it, a positive number; in the data seen
  it rises with SNR (as `RSSI + 256` would), so it is not converted to dBm and
  no rule uses it.
- Packets per hour count distinct packet ids per covered hour; telemetry and
  position rates and the battery readings come from decoded packets, so the
  rates are lower bounds.
- Battery trend is a least-squares slope of the telemetry battery readings in
  the window.
- lorastats times are Warsaw local time; a reception in the repeated hour of
  the autumn DST change may be filed an hour early.
- lorastats keeps about a day or two: what is older comes from the local
  history, so a node first refreshed today has today's data only.

## `mesh network`

Region-wide views of the mesh from lorastats.pl's raw packets: every
gateway's uplink of every packet in a region, not only our nodes'. It never writes to a
device; in the database it updates the firmware version of your own nodes and fills in a missing
hardware model, as
[`mesh status` does](#what-the-websites-change-in-the-database). It
keeps a 30-day store of each region's traffic in the cache directory.

```bash
mesh network keys                     # key scan of our nodes' regions, last 30 days
mesh network keys --region Zachód     # another region (repeatable)
mesh network keys --no-fetch --json   # stored data only, no request at all
mesh network relays                   # relays carrying our packets, last 24 h
mesh network relays --all --days 7    # every relay of the region by share
mesh network impact                   # what depends on our nodes
mesh network impact c464e761          # what depends on any node, in detail
mesh network graph --json             # relay graph, single points, every edge
```

| Subcommand | What it shows |
|---|---|
| `keys` | Every public key the region's nodes advertise, and what is wrong with them |
| `relays` | The relays carrying our packets that are not ours (`--all`: every relay), with how much we depend on each |
| `impact [NODE]...` | What depends on our nodes (or on any node): traffic carried, who relies on it, an impact level |
| `graph` | A relay graph: observed sole first hops, inferred cut vertices toward MQTT, our nodes' paths |

| Option (every subcommand) | Meaning |
|---|---|
| `--days N` | Window of the stored data, 1 to 30 days (default: 30 for `keys`, 1 for the others) |
| `--region R` | A lorastats region to look at (repeatable, at most 16); default: our nodes' regions |
| `--no-fetch` | Ask nothing: use the stored data only (no `MESHPROVISION_CONTACT` needed, nor checked) |
| `--refresh` | Fetch even if fetched in the last 15 minutes (still at most once a minute per region); refused with `--no-fetch` |
| `--record` / `--no-record` | Whether a newer firmware version from the sources, or a hardware model where none is recorded, goes to the node's row. On by default (see [What the websites change in the database](#what-the-websites-change-in-the-database)) |
| `--json` | Emit one JSON document instead of text |

"Ours" is every active (not archived) node of the database, observed ones
included.

**Which regions.** Without `--region`, the lorastats regions our nodes were
last found in, as remembered by `mesh status` and `mesh health` (the region
memo in the cache directory; nothing is asked to find them), the region of
most nodes first, at most 4. A `mesh network` run with no region given and
none remembered stops with exit code 2: run `mesh status` once, or pass
`--region`. Never every region: a busy region's day of raw packets is about
25 MB.

**What it asks, and how often.** This is the one place meshprovision asks
lorastats for whole regions instead of per node (see [design
notes](design-notes.md)), so it keeps to a budget. Per selected region:

| Request | When | Size |
|---|---|---|
| `/API/{region}/PacketsRaw/JSON` | at most once every 15 minutes (once a minute with `--refresh`); with `since=` once the region has been fetched, never more than 24 hours back (a region not fetched for longer catches up on its last day only) | about 25 MB for a busy region's first day, then about 0.6 MB per hour since the previous fetch |
| `/API/{region}/Nodes/JSON` (no `node=`) | kept in the HTTP cache for at least an hour | 0.1-2 MB |
| `--no-fetch` | nothing | |

The raw packets are fetched fresh, at most 128 MiB each, and never kept in the
HTTP cache: they are summarized and dropped, one region at a time. The node
list is capped at 4 MiB; global `--no-cache` applies to it. A 429, a 5xx or
a transport error (after the client's retries) stops the run's requests:
every later one is reported as "not asked: lorastats failed for ..." instead
of costing its own retries, and after a 429 no `mesh` process asks
lorastats.pl again for the cool-down `mesh status` documents.
The 15 minutes count from the fetch recorded in the region's store, so when
that cannot be written (a read-only or full cache directory) the raw
packets are not fetched at all: the region is reported as a failure naming
the directory (exit code 7) and its stored data is used, rather than every
run downloading the whole day again. Two runs never fetch a region's raw
packets at once: one that finds another fetching it (a lock file,
`fetch.lock`, in the region's directory) skips the request and says
another mesh process is fetching it, in a dim line (and, when nothing is
stored for the region yet, in the exit-code 3 error); it shows whatever is
stored. Every view's `--json` has `refresh` (`refreshed`, `failures` with
each `region`, `message` and `hint`, `skipped_rows`, and `busy`, the
regions another process was fetching; `null` with `--no-fetch`). Where the lock cannot be taken (a file system without locks) the
fetch goes ahead as before.

**The store.** `network/r-<digest>/` in the cache directory, one directory
per region (the digest is of the region's name, so `Zachód` and `zachód` stay
apart on any file system). Per UTC hour it keeps only counts: packets per
sender; relayed receptions per relay byte and gateway, and direct receptions
per sender and gateway, each with their SNR and RSSI sums; per sender the
receptions each relay byte carried last (and how many had taken one hop);
packets that only one relay byte or only one gateway carried; and the links
seen in traceroutes and neighbour reports. Never a payload, a position, a
text or a key. A refresh asks from one hour before the start of the hour of
the previous fetch and replaces those hours, as for `mesh health`'s history,
so nothing is counted twice; silent hours are recorded as such. `keys.json`
holds the keys seen (as 64-bit digests, see below), `relays.json` the node
each relay byte was last resolved to (for a week), `state.json` the last
fetch. Bounds: 30 days; a day file at most 8 MiB, a region at most 64 MiB,
all regions at most 256 MiB (the oldest days of the region refreshed longest
ago go first); a region not refreshed for 30 days is removed. Files are
written atomically and owner-only; a missing, corrupt or foreign file reads
as empty. Deleting the directory only loses the history.

**Exit codes** (every subcommand): `3` when no selected region has any data
(nothing stored, and the fetch failed or `--no-fetch` was given); `6` for
`keys` when a critical finding involves one of our nodes; `7` when a request
failed (a region's raw packets or its node list; the output then says how
old the stored data is); else `0`.

### `mesh network keys`

Every node-info packet that travels unencrypted (the default channel)
carries its sender's public key. Each refresh records, per node and key, a
64-bit digest of the key (never the key), when it was first and last heard
and the newest 168 distinct hours it was heard in, the node's
short name, hardware and role, whether its id is derived from the key
(firmware 2.8 sets `node id = crc32(public key)`) and the [weak-key
audit](security.md#cve-2025-52464-and-the-weak-key-audit)'s verdict, computed
while the key was in memory. The scan then reports, for the window:

| Finding | Severity |
|---|---|
| *our key on another id*: one of our nodes' database public key advertised by another node | critical; `info` (a *migration*) when that node's id is the key's derived id and ours was heard (in what is stored, the last 30 days, whatever `--days`), last before it first was, at most a week before: our node moved to its firmware 2.8 id and the database should follow. It is also a *migration* once the database has followed (`mesh db renumber`): our id is the key's derived one, the other id is none of our nodes and was last heard before ours first was, at most a week before. When ours was not heard at all, or last heard more than a week before, it stays critical, and the line says it may be a move and names the `mesh db renumber OLD` command (not when the row's `notes` say it had that id until a day after which it was not heard with the key: the line then says so) |
| *our id, other key*: one of our nodes advertising a key that is not its database key (not an old key last heard before the database key first was: a re-key) | critical when the database key is derived from the node id (a firmware 2.8 node cannot change its key and keep its id), else warning (database out of date, re-flashed, or a spoof) |
| *weak key*: the audit's findings | the audit's severity |
| *clone*: one key on several ids heard at the same time (a common hour with overlapping first-to-last sightings), or alternating between them | critical |
| *migration*: the only id derived from the key appeared after every other id holding it went quiet | info |
| *hand-over*: one key on several ids one after another (a restored backup, a re-flashed node) | warning |
| *key changed*: one id heard with more than one key (not one of ours with a database key: see above) | warning; critical when the old key was derived from the id and the new one is not |

Example (the synthetic region of the end-to-end tests):

```text
Key scan: PL, last 30 days (data as of 2026-11-01 01:05:16)
Coverage: 2 of 2 listed nodes visible (only default-channel NodeInfo carries a key); 10 node(s) advertised a key in the window. No finding is not proof of clean.
Our nodes: 1 of 3 advertised a key; no finding involves them.
CRITICAL  clone (outsiders)  sha256:5cc7e745  2 nodes heard at the same time: c1000001 Cl1, c2000002 Cl2; their direct messages can be read by each other (CVE-2025-52464)
CRITICAL  weak key (outsiders)  sha256:01d0fabd  5e000001 Weak: blocklist, low_entropy, small_order
WARNING   hand-over (outsiders)  sha256:a47214d5  used by 4a000001 Old, then 4a000002 New; the older id was last heard 2026-10-31 20:05:16 (a restored backup or a re-flashed node)
INFO      migration (outsiders)  sha256:edff37d9  11110001 Mig became c322e59d Mig (firmware >= 2.8 derives the node id from the key)
Info: 1 node(s) use a key-derived id (firmware >= 2.8).
```

With two or more regions that have data, an `Across regions:` section
follows. It pools every region's sightings and judges them again, so a key
on ids in several regions (as a clone's copies are when they sit in
neighbouring regions) is one finding naming all its ids, each with the
regions it was heard in; so is an id heard with one key in one region and
another key in the next (a *key changed* finding, each id with the regions
of all its keys). Only what no single region already reported (the same
kind, key and ids, in any order, and at least as serious) is listed: a
region's *key changed* warning does not hide the pool's critical one (the
old key, derived from the id, heard in another region). A key change is
listed again when the pool's newest key is not the region's: an id that went
from key A to key B in one region and was heard with A again, later, in the
next is now on A, which the region's line (naming B) cannot tell. An id heard with the
same key in two regions is one node, never its own clone. A critical finding involving one of our nodes
exits `6`, like the per-region ones. The pooled view adds findings; it never
overrules a region's: a region's critical finding still exits `6` when the
pool reads the same key more mildly. For example, our key on its derived id
in a region where our node was not heard is critical there (a clone cannot
be told from a move to firmware 2.8 not yet followed by the database); with
our node heard in another region the pool reads it as a *migration* (info),
listed under `Across regions:`, and the exit code stays `6` until the
database follows (`mesh db renumber`) or the region hears our node.
Only sightings inside the window are pooled: with a `--days` too short to
include our node's last sighting in the other region, that *migration* is
not listed (the region's own verdict does not depend on `--days`).

Keys are shown by the usual 8-digit fingerprint; `--json` gives each
finding's `kind`, `severity`, `key` (the 16-digit digest), `nodes`, `fleet`,
`checks` and `last_heard`, per region with `data_as_of`, `nodes_with_key`,
`nodes_listed`, `fleet_seen`, `derived_ids`, `coverage` (`listed`,
`listed_visible`, `with_key`, `note`) and `stale` (the data is more than a
week old: the text says so in a dim line), plus `cross_region` (the pooled
findings, with the same fields and `regions`: id -> regions), `refresh` and
`exit_code`. Exit code `6` only for a critical finding involving one of our
nodes: findings about other people's devices are reported in full, but we
cannot fix them, and a permanently failing exit code would only teach to
ignore it. Only nodes on the default channel are visible (about half of a
region's nodes in the sample this was designed on); the tool never contacts
anyone.

### `mesh network relays`

Which relays carry our nodes' packets without being ours (`--limit N` rows
per region, default 20; `--all` lists every relay of the region by its share
of relayed traffic instead). Every reception names the node that transmitted
it last only by the last byte of its id, shared by about one node in 256 (a
byte of `0` reads as not given, which is what older firmware sends, so a node
whose id ends in `00` is never seen relaying nor heard directly), so each
byte is first **resolved**: its candidates are the nodes heard in the
window whose id ends in it (senders, gateways, and lorastats' node list),
never a `CLIENT_MUTE` node. A relay's rebroadcast comes from the same radio
as its own packets, so each candidate is scored by *coverage* (the share of
the byte's relayed receptions heard at gateways that hear the candidate
directly) and *distance* (how far, per gateway, the relayed receptions' mean
SNR and RSSI are from the candidate's own direct ones; only receptions with
both values count):

| Label | Rule |
|---|---|
| `high` | coverage at least 50 %, distance at most 4 dB, and every other candidate covers less than a third of that or is at least 4 dB farther |
| `medium` | the only candidate, unless its distance (above 4 dB) contradicts it; or coverage at least 50 % with no rival above a third of it but no radio to compare; or a byte that would be ambiguous whose node was resolved `high` in the last week and is still a candidate (`medium (learned <date>)`) |
| `ambiguous` | otherwise: the row names the candidates, never one node |
| `unknown` | no candidate heard in the window |

The thresholds were tuned on one region's day and err towards `ambiguous`.
Per relay: **Ours via** (its share of our relayed receptions), **Our nodes**
(how many of ours it relayed), **Sole 1st hop** (our nodes for which it was
the only first hop: at least 90 % of at least 5 first-hop events, the node
never heard directly by a gateway), **Region** (its share of the region's
relayed receptions), **Gateways>=50%** (gateways with at least 20 relayed
receptions that got at least half of them through it, and the largest such
share), **Last seen** (lorastats' node list) and **Notes**, the gaps in what
is known about it: not in lorastats' node list, no node info, an id not
derived from its key, or not in loranet; then `rebooted <1h ago` (its uptime,
counted from when its metrics were sent, under an hour) and `battery low` (at
or below 20 %, the `mesh health` warning level). **Device** is its device
health from loranet.pl's node dump: battery (`ext` on external power, level
101 or above, as in `mesh status` and `mesh health`) and voltage, uptime,
channel utilization (a value no device reports is left out: a battery
level of 0 or below, a voltage at or below zero
or above 100 V, a percentage outside 0-100, a negative uptime or one past
a 32-bit counter), and `(metrics 3d old)` when loranet's device
metrics are more than 24 hours old; `-` when loranet does not know it. The
dump is downloaded once per run (13-16 MB, through the same HTTP cache as
`mesh status`, so a `mesh status` just before costs nothing) and only for
`relays` (and `graph`); `--no-fetch` asks loranet nothing and says so (`loranet
not asked (--no-fetch)`), and a failed download prints `loranet: <error>`,
keeps the table and exits `7`.
A relay that is one of ours is never a row (see `mesh
network impact`). Example (the end-to-end tests' region):

```text
Relays we depend on but don't own: PL, last 24 h (data as of 2026-11-01 01:19:46)
20 of our packets, 10 of their receptions relayed; 153 relayed receptions in the region

  Relay      Name                                       Role     Conf        Ours via   Our nodes   Sole 1st hop    Region    Gateways>=50%   Last seen             Device                        Notes
 ━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━
  c0ffee61   Rtr                                        ROUTER   high           70.0%           1   d0000a01 Our1    69.9%   2 (max 100.0%)   2026-11-01 01:09:46   ext 12.80V, up 2d, ChU 7.9%   id not key-derived
  0xe4       ambiguous (e10000e4, e20000e4, e30000e4)   -        ambiguous      30.0%           1   -                 7.2%    0 (max 30.6%)   -                     -                             -

Shares are of receptions at gateways, by last hop. Meshtastic floods: when a relay is gone, another node usually rebroadcasts instead. These numbers show who carries traffic now, not what breaks without it.
```

`--json` lists every row (no limit) with `byte`, `node`, `confidence`,
`learned_at`, `candidates` (`node`, `coverage`, `distance_db`),
`relayed_receptions`, `region_share`, `origins`, `our_receptions`,
`our_share`, `our_origins`, `our_sole_first_hop`, `our_sole_path_packets`
(our packets whose every reception it relayed last), `gateways_relying`,
`max_gateway_share`, `gateways_hearing_directly`, `role`, `last_seen`,
`last_boot`, `gaps` and `device` (`null`, or `source` `loranet`,
`battery_level`, `external_power`, `voltage`, `uptime_seconds`,
`channel_utilization`, `air_util_tx`, `metrics_at`), per region with
`relayed_receptions`, `our_packets` and `our_relayed_receptions`, plus
`loranet` (`asked`, `data_as_of`, `error`). Default window 1 day. Exit code
`0` (3/7 as above; 7 also when loranet failed).

### `mesh network impact`

What depends on our nodes (without `NODE`), or on any node, ours or not
(`mesh network impact NODE...`), over `--days` (default 1). For a node:

- **Carried**: the region's relayed receptions whose relay byte resolves
  (`high`/`medium`) to it. A node whose byte resolves to another node, or is
  ambiguous, is credited with nothing, and its line says so ("0xbc:
  attributed to bb0000bc"): never a guess.
- **Origins / gateways relying on it**: other nodes with at least 20 relayed
  receptions that got at least 50 % of them through it.
- **Only first hop of**: other nodes with at least 20 first-hop events that
  went at least 90 % through it, never heard directly by a gateway.
- **Packets whose every reception it relayed last.**
- **Would no longer be seen by MQTT/lorastats without it**: other nodes with
  at least 5 packets of which at least half were uplinked by it alone, as a
  gateway. Not "cut off from the mesh": gateways are MQTT visibility.

For one of ours, our other nodes do not count as depending on it. Its
**level** is `high` when any origin or gateway relies on it for 80 % or more,
it is anyone's only first hop or only gateway, or it carried 10 % of the
region's relayed receptions; `medium` when it carried 3 %, or anyone relies
on it for 50 %; else `low`. Without `NODE` the view also sums up our nodes
together: the receptions they carried (and those of ambiguous bytes with one
of ours among the candidates, shown but never added), how many outsider
origins and gateways rely on us for 50 % and 80 %, the outsider packets that
reached gateways only through us, and the outsiders seen by MQTT mostly only
through our gateways. Example (the end-to-end tests' region):

```text
Impact of our nodes: PL, last 24 h (data as of 2026-11-01 01:25:48)
Our nodes carried 25 of 153 relayed receptions (16.3%); possibly 0 more (ambiguous relay bytes with one of ours among the candidates).
Outsiders relying on us: 1 of 3 origins (with >= 20 relayed receptions) got >= 50% via us, 1 >= 80%; 1 of 3 gateways >= 50%, 0 >= 80%; 25 of 122 outsider packets reached gateways only via us; 0 origin(s) seen by MQTT mostly only through our gateways.

  Node       Name   Relay byte                     Carried   Origins>=50%   Gateways>=50%   Sole 1st hop for   Only gateway for   Level
 ━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━
  d0000a01   Our1   0x01: not seen as a relay      0.0%      0              0               0                  0                  low
  d0000c03   Our3   0x03: high                     16.3%     1              1               1                  0                  high
  d00000bc   Our2   0xbc: attributed to bb0000bc   0.0%      0              0               0                  0                  low

Shares are of receptions at gateways, by last hop. Meshtastic floods: when a relay is gone, another node usually rebroadcasts instead. These numbers show who carries traffic now, not what breaks without it.
```

and `mesh network impact c0ffee61` for an outsider's router:

```text
Impact of c0ffee61 Rtr: PL, last 24 h (data as of 2026-11-01 01:25:48)
Level: high
Relay byte 0x61: high
Carried 107 of 153 relayed receptions (69.9%).
Origins getting >= 50% of their relayed receptions via it: a1000011 (100.0%), a2000012 (100.0%)
Gateways getting >= 50% of their relayed receptions via it: 6a000072 (100.0%), 6a000071 (85.1%)
Was the only first hop seen of: a1000011, a2000012
Packets whose every reception it relayed last: 57
Would no longer be seen by MQTT/lorastats without it: -
Shares are of receptions at gateways, by last hop. Meshtastic floods: when a relay is gone, another node usually rebroadcasts instead. These numbers show who carries traffic now, not what breaks without it.
```

These are shares of receptions at gateways, by last hop: Meshtastic floods,
and when a relay is gone another node usually rebroadcasts instead (its own
rebroadcast was suppressed only because it heard this one first), so they
show who carries traffic now, not what breaks without it; the only stronger
claim is "was the only first hop seen". `--json` gives per region either
`fleet` (`relayed_receptions`, `carried`, `possibly_carried`,
`origins_judged`, `origins_relying_half`, `origins_relying_most`,
`gateways_judged`, `gateways_relying_half`, `gateways_relying_most`,
`outsider_packets`, `sole_path_packets`, `only_gateway_origins`) and `nodes`,
or (with `NODE`) just `nodes`; each node has `node`, `relay_byte`,
`relay_confidence`, `relay_attributed_to`, `carried`, `carried_share`,
`origins_relying`, `gateways_relying` (each `node` and `share`),
`sole_first_hop_for`, `sole_path_packets`, `only_gateway_for` and `level`.
Exit code `0` (3/7 as above).

### `mesh network graph`

A relay graph of the region over `--days` (default 1), for single points of
failure. Its edges are undirected, between node ids, each with its evidence
counted per source: `direct` (a sender and a gateway that heard it directly),
`relayed` (a relay and a gateway that heard it as the last hop), `first_hop`
(a sender and the relay that took its packet's first hop: receptions after
exactly one hop) -- each kept from 2 observations -- and `traceroute`,
`neighbor` (consecutive nodes of a traceroute, a node and a neighbour it
reported) and `gateway` (a gateway and the virtual node `MQTT`, which joins
every gateway) from one; `loranet_neighbor` is kept apart (below). Relayed
receptions whose relay byte is ambiguous or unknown cannot be placed and are
counted as left out.

**loranet's neighbour lists** (what a node last reported hearing, kept by
loranet.pl for weeks) are added apart, from the same single download as
`mesh network relays` (which itself never reads them): only reports made in
the window between two nodes the
graph already has (the node set never grows; at most 64 per node; an entry
that does not parse is skipped), as
`loranet_neighbor` evidence (reports in both directions summed). The
measures below never count them; a line says how many reports were used and
how many edges only they show, each cut vertex they bypass says `loranet
neighbour lists show another path for k of n`, and an our-node's paths read
`1 (2 with loranet neighbour lists)` when they differ. Printed apart as one
more "Not claimed" line: they are one-direction reports, shown apart, and
never create a single point or a sole first hop. `--no-fetch` asks loranet
nothing (and says so); a failed download keeps the graph and exits `7`.

Two measures, labelled and never merged into one score:

- **Observed: sole first hops** (the strong claim): senders with at least
  20 first-hop events (5 for ours) that went at least 90 % through one relay,
  never heard directly by a gateway -- "was the only first hop".
- **Inferred: cut vertices toward MQTT** (the weak claim): nodes whose
  removal leaves others without any path to MQTT in the graph. Only nodes
  with at least 20 receptions as an origin are counted as cut off: a node
  heard once or twice has one edge because it was barely observed, not
  because it has one neighbour.

For each of our nodes: vertex-disjoint **paths to MQTT** in the graph
(counted up to 4), its distinct observed **first hops**, its **sole first
hop**, and the **gateways** that heard it directly, with a note: `single
point (1 path)`, `no path to MQTT seen`, or `single observed first hop;
other neighbours known` when the graph has other ways out but one relay
always won the rebroadcast race. What the graph does **not** claim is printed
above it: an absent edge is not an absent link (only the last and first hops
of packets that reached a gateway are seen, the middle of a longer path only
in traceroutes); flooding redundancy is suppressed on the air, hence
invisible; gateways are MQTT visibility, not mesh connectivity (a node cut
off from MQTT may still talk on the mesh); and one window of data does not
model moved nodes or changing conditions. Example (the end-to-end tests'
region):

```text
Relay graph: PL, last 24 h (data as of 2026-11-01 05:00:37)
15 nodes, 16 edges (MQTT joins every gateway); 11 relayed receptions left out (ambiguous or unknown relay byte).
loranet neighbour lists: 0 report(s) in the window between nodes of the graph, 0 edge(s) no observation shows (shown apart below).
Not claimed: An absent edge is not an absent link: only the last and first hops of packets that reached a gateway are seen (the middle of a longer path only in traceroutes).
Not claimed: Flooding redundancy is suppressed on the air, hence invisible here.
Not claimed: Gateways are MQTT visibility, not mesh connectivity: a node cut off from MQTT may still talk on the mesh.
Not claimed: One window of data: moved nodes and changing conditions are not modelled.
Not claimed: loranet neighbour lists are what a node reported hearing (one direction, from the window only); they are shown apart and never create a single point or a sole first hop.
Observed: sole first hops (the only first hop seen; the strong claim)
  c0ffee61 Rtr was the only first hop of a1000011, a2000012, d0000a01 Our1
  d0000c03 Our3 was the only first hop of a3000013
Inferred: cut vertices toward MQTT (the weak claim; only nodes with at least 20 receptions as an origin are counted as cut off)
  c0ffee61 Rtr cuts off a1000011, a2000012
  6a000073 cuts off a3000013
  d0000c03 Our3 cuts off a3000013
Our nodes

  Node       Name   Paths to MQTT   First hops   Sole first hop   Gateways   Note
 ━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━
  d0000a01   Our1   1               1            c0ffee61 Rtr     0          single point (1 path); single observed first hop
  d0000c03   Our3   1               1            -                1          single point (1 path)
  d00000bc   Our2   1               1            -                1          single point (1 path)
```

`--json` carries `not_claimed`, and per region `nodes`,
`left_out_receptions`, every edge (`a`, `b`, `evidence` per source) for
other graph tools, `observed_sole_first_hops` (`origin`, `first_hop`,
`events`, `share`), `inferred_cut_vertices` (`node`, `cuts_off`) and `ours`
(`paths_to_mqtt`, `first_hops`, `sole_first_hop`, `gateways`, `note`), and
`with_loranet`: `null`, or `reports`, `edges_only_from_loranet`,
`cut_vertices` and `ours` (`node`, `paths`) with loranet's neighbour lists
added; top level `loranet` (`asked`, `data_as_of`, `error`). No DOT export.
Exit code `0` (3/7 as above).

## `mesh admin`

No node can be provisioned as managed until some admin's public key
already exists in the `Keys` sheet — that chicken-and-egg problem has two
first-class solutions.

```bash
mesh admin bootstrap --port /dev/ttyUSB0 --ref ADMIN1
mesh admin bootstrap --interface tcp --host 192.168.1.50 --ref ADMIN2 --dry-run
mesh admin bootstrap --ble-scan --ble-scan-timeout 15 --ref ADMIN4
mesh admin import ADMIN3=<base64 32-byte public key>
mesh admin import ADMIN1=<b64> ADMIN2=<b64> --json
mesh admin import ADMIN3=<b64> --dry-run
mesh admin list
mesh admin list --json
```

- `bootstrap` provisions the connected node **and** registers it as an
  admin: generates its keypair, writes it to the device, records it in
  both sheets, and authorizes whichever admins already exist. Run it once
  per admin node. Later admins are authorized on earlier ones only when
  those devices are next connected — the run **reports** which
  cross-authorizations are still pending rather than silently skipping
  them. It connects the same way `mesh provision` does, with the same
  connection flags (`--port`, `--ble-address`, `--ble-scan`, `--host`,
  `--interface`, `--timeout`, `--ble-scan-timeout`; see the transport
  selection priority above). It reuses `run_provision` wholesale, so it
  accepts and honors every option in `mesh provision`'s table above
  except `--rename`
  (`--dry-run`, `--enroll`, `--allow-lockdown`, `--allow-weak-admin-key`,
  `--force-regenerate-key`, `--no-reconnect`, `--discard-extra-content`,
  `--no-fetch`, `-y`/`--yes`, `--json`) in
  addition to its own `--ref`
  -- including the admin-key-rotation refusal above: bootstrapping a node
  whose recorded key already backs an admin ref is refused the same way,
  with no bypass flag. When the template's `admin_nodes` already lists the
  `--ref` label and it has no `Keys` row yet (the quick start's order),
  that one entry is left out of the run, with a note: the node is not
  authorized for itself, and the other entries apply as usual, or, with
  none left, the device keeps the admin keys it holds (an empty
  `admin_nodes`) -- for this run only. Once the label is registered, the
  next `mesh provision` or `mesh admin bootstrap` of that node plans
  `admin_nodes` as its whole admin key set: it authorizes the listed keys
  and removes every other admin key the device holds
  (`live_admin_key_revoked`). To keep an admin key the device already
  holds, register it with `mesh admin import <REF>=<BASE64>` and list
  `<REF>` in `admin_nodes` before that run. With `security.is_managed: true` and no other entry, the
  run is refused instead (`LockdownRefusedError`, exit `5`): locking the
  node would leave nobody able to administer it. When another listed
  entry has no `Keys` row either, the run plans no admin keys at all: the
  device keeps the ones it holds (none authorized; any key that fails the
  weak-key audit is still removed, and no other), the
  note names the unregistered labels, and once every label is registered
  `mesh provision` on that node applies `admin_nodes`. With
  `security.is_managed: true` that run is refused too. A `--ref` that is
  a node id (8 lowercase hex digits) other than the connected device's
  current id is refused before anything is written (exit `5`): keys
  filed under a node id belong to that node, so `mesh db verify` would
  read them as a second node holding the same key. List the device's own
  id in `admin_nodes` (on firmware >= 2.8, the id the bootstrap prints
  once it has written the new key), or use a label such as `ADMIN1`. An
  unresolved `admin_nodes` entry that is a node id gets a refusal hint
  saying the same. `mesh provision`
  itself still refuses any unregistered entry.

  **`bootstrap --json`** prints **two** JSON documents on STDOUT, one
  after the other (each indented, so read the stream with `jq -s` or a
  streaming decoder, not as one document): first the plan, exactly as
  `mesh provision --json` prints it (see above); then, only when the run
  saved the database (never with `--dry-run`, nor when the run stopped
  before saving), a second with `node_id` (the node's hex id), `ref` (the
  admin reference registered: `--ref`, or the node id without it),
  `authorized_on_this_node` (the admin refs authorized on this device)
  and `pending` (one text line per cross-authorization still to do, as
  printed on STDERR).
- `import` registers a public key you already hold, without touching a
  device. It validates length and canonical base64 (malformed key
  material exits `6`, naming the `REF` whose key it is; a missing `=`
  exits `2`), runs the weak-key
  audit, and refuses a key already registered under a different reference
  unless `--allow-alias` — except when that other reference is one of
  `mesh adopt`'s own `observed-*` refs, which is not a collision to
  refuse but exactly the rename this command performs (see
  [`observed-*` rows](database.md#observed--rows)). Three flags each gate
  exactly one refusal, independently of one another: `--overwrite` allows
  replacing an existing ref's differing key material, `--allow-alias`
  allows registering a key already authorized under another ref, and
  `--allow-weak` allows a key that fails the weak-key audit to be
  registered anyway -- except an all-zero or small-order key, which no
  flag ever authorizes. After an `--overwrite`, it warns about any other
  ref still holding the replaced key and names every active node that
  authorizes it: those devices keep the old key until `mesh provision`
  runs on them again. `--dry-run` runs every one of those checks and
  reports the outcome (including a refusal) without registering anything,
  matching `provision`/`adopt`/`admin bootstrap`'s existing `--dry-run`
  convention. `--discard-extra-content` saves over content mesh does not
  keep (see [Content mesh does not keep](#content-mesh-does-not-keep)).
  `--json` prints `registered` (each `ref`, `key_ref`, `fingerprint`),
  `skipped`, `dry_run` and `discarded_extra_content`.
- `list` covers the template's `admin_nodes`, plus any other admin ref an
  active (not archived) node authorizes; a key registered with `import`
  that neither lists is not shown (`mesh db verify` still audits it). It
  shows each admin's ref, whether the public key is present, a
  redacted fingerprint, whether the private counterpart is on hand,
  whether it is in the template, which node it resolves to, its weak-key
  audit result (`-` when no key is present, else `clean`, `warning`, or
  `compromised`), which nodes authorize it, and which authorizations are
  pending. Exits `2` if a
  template-listed admin is missing from the `Keys` sheet. `--json` prints
  `admins`, each with `ref`, `key_ref`, `present`, `fingerprint`,
  `has_private`, `in_template`, `node_id`, `audit` (`compromised`,
  `severity`, `summary`; `null` without a key), `authorized_on` and
  `pending_on`.

A REF is a label, never a key, and must not end in `_pub`/`_priv`/`_psk`
or start with `observed-` (reserved for `mesh adopt`'s own synthetic
refs).

## `mesh db`

```bash
mesh db verify
mesh db verify --strict
mesh db verify --json
mesh db backup
mesh db backup --list
mesh db backup --retention 20 --backup-dir /mnt/usb/mesh-backups
mesh db restore data/backups/nodes_db-20260101T000000.000000Z.ods
mesh db restore --known-good
mesh db list
mesh db list --json
mesh db list --fleet hilltops
mesh db learned
mesh db learned --since 2026-12-01
mesh db learned --differs
mesh db scan --port /dev/ttyUSB0
mesh db scan --host 192.0.2.10 --dry-run
mesh db forget deadbe01
mesh db renumber
mesh db renumber deadbe01
mesh db renumber deadbe01 3a7c19e2
```

| Option | Meaning |
|---|---|
| `--strict` (`verify`) | Treat a bare warning (no error or critical problem) as a failing exit code too |
| `--backup-dir` (`backup`, `restore`) | Directory backups are stored under/read from. Defaults to a `backups/` directory next to the database (`data/backups` for the default `data/nodes_db.ods` path), which mesh keeps owner-only (`0700`). A directory `--backup-dir` names is made `0700` only when mesh creates it; an existing one keeps its mode. Never affects where the known-good copy lives (see below) — that's always the database's own default-resolved location |
| `--retention` (`backup`) | Number of backups to retain; `0` keeps them all (default: 20). A database that does not load is still backed up as it is, but with a warning and without pruning, so repeated runs cannot push the last good backups out |
| `--list` (`backup`) | List existing backups instead of creating one; also reports the known-good copy's timestamp, when one exists |
| `--known-good` (`restore`) | Restore the known-good safety copy instead of naming a `BACKUP` path — mutually exclusive with it. Refused, before touching the database, when the copy's recorded provenance is not verified (see [Recovering from a bad hand-edit](database.md#recovering-from-a-bad-hand-edit)); a `BACKUP` path is never provenance-checked |
| `--fleet` (`list`) | List the nodes of this fleet only, archived ones too (repeatable). An unknown name is refused with exit code `2`, naming the known fleets. The table has a `Fleet` column when a listed node is in a fleet, and a fleet that `fleets.yaml` does not define is a warning |
| `--since DATE` (`learned`) | Only what was noted from this day on, or from a time such as `2026-12-28T14:30` (local time) |
| `--differs` (`learned`) | Instead of the changes, list where the sources say something else than the database and mesh does not write it |
| `--dry-run` (`scan`) | Compare and show only. Neither the database nor the journal is written |
| `--record`/`--no-record` (`scan`) | Whether what may be recorded is written. It is by default; `MESHPROVISION_NO_AUTO_RECORD=1` turns that off. `--no-record` writes nothing, like `--dry-run` |
| `--port`, `--ble-address`, `--ble-scan`, `--host`, `--interface`, `--timeout`, `--ble-scan-timeout` (`scan`) | Which device to connect to, as for [`mesh provision`](#mesh-provision). No other `mesh db` command connects to one |
| `-y`/`--yes` (`restore`, `forget`, `renumber`) | Assume yes to the confirmation |
| `--force` (`renumber`) | Move the row even when `NEW` is not the id derived from a key `OLD` is known to hold (the other guards still apply) |
| `--discard-extra-content` (`forget`, `renumber`) | Save even though the database holds content mesh does not keep; the save deletes it, after a backup of the file as it is now (see [Content mesh does not keep](#content-mesh-does-not-keep)) |
| `--json` | Emit JSON instead of human text |

With `--json`, each subcommand prints one document. A path is printed as
given when it came from you (`--db-path`, a backup you named) and
absolute when mesh made it (a new backup, the known-good copy), so join
them with care:

| Subcommand | Keys |
|---|---|
| `verify` | `path`, `node_count`, `key_count`, `problems` (each `kind`, `severity`, `message`, `sheet`, `ref`) |
| `backup` | `source`, `backup`, `created_at`, `size_bytes` |
| `learned` | `recorded`, or with `--differs` only `differs` (each `at`, `node_id`, `name`, `column`, `before`, `after`, `source`, `observed_at`; in `differs` `before` is what the database has, `after` what the source says, and `reason` is as in [`mesh status`](#what-the-websites-change-in-the-database)) |
| `scan` | `generated_at`, `gateway_id`, `dry_run`, `listed` (how many nodes the device has in its list), `nodes` (ours among them, each `node_id`, `name`, `is_gateway`, `heard_at`, `hops`, `snr`, `battery_percent`, `key`: `same`, `other`, `not_heard` or `not_recorded`), `not_listed`, `keys_elsewhere` (each `node_id`, `key_of`, `is_derived_id`), `would_record` (with `--dry-run` or `--no-record`; as `recorded`), and `recorded`, `not_recorded`, `differs` as for [`mesh status`](#what-the-websites-change-in-the-database). In `differs` a `column` can be `key`: then `recorded` names the key's reference and `observed` is `another key` |
| `backup --list` | `backups` (each `path`, `created_at`, `size_bytes`); `known_good` (the same and `provenance`) when there is one; `legacy_backup_notice` when backups sit in an old location |
| `restore` | `target`, `restored_from`, `pre_restore_backup` |
| `list` | `nodes` (each `node_id`, `short_name`, `long_name`, `hw_model`, `firmware_type`, `firmware_version`, `management`, `region`, `role`, `authorized_admin_keys`, `notes`, `archived_at`, `build_env`, `bootloader_version`, `lora_ota`, `fleet`, `watch`; text that is not recorded is `""`) |
| `forget` | `node_id`, `archived_at` (when it was archived, also for a node that already was), `discarded_extra_content` |
| `renumber` | see below |
| `renumber` (no `OLD`) | `candidates` (each `old`, `new`, `short_name`, `confirmed`, `last_heard`, `regions`, `command` (as the text names it, with the global file options given), `refused`), `key_data` (`checked`, `error`, `regions`: each `region`, `fetched_at`, `stale`) |

- `verify` layers cross-reference checks, a weak-key audit over every key
  row, and alias-aware cross-fleet duplicate detection on top of the
  schema validation that already happens at load. Because `mesh admin
  bootstrap --ref LABEL` deliberately files one physical node's key under
  both `<node_id>_pub` and `<LABEL>_pub`, a duplicate group is
  **critical** only when it spans two or more **distinct real nodes** —
  the CVE-2025-52464 vendor key-cloning signature. A node-plus-label
  group is an informational alias warning. Separately, an admin key
  that is authorized on more than one node but has never been given a
  real ref via `mesh admin import` (an `observed-*` ref, or legacy
  `unregistered_admin_keys` material) is its own **warning**,
  `unimported_admin_key` — one admin key shared across many nodes is
  the normal fleet setup, not a clone signature, so it never raises
  `verify`'s exit code above what `--strict` already does for a bare
  warning. A `Keys` row whose `owner_node_id` is an existing node's id
  written in another case (`DEADBE01` for node `deadbe01`) is an
  **error**, `non_canonical_node_owner`: lookups by node id are exact, so
  `mesh provision` would never find that key as the node's own and would
  refuse the node as a key clone. `verify` exits `6` when any problem is
  critical, else `4` for an error (or, with `--strict`, a warning), else
  `0`. Content outside the `Nodes`/`Keys`
  columns (a sheet you added, a cell right of a sheet's last column, a
  comment, a drawing or image, a value a merge hid) is an **error**,
  `extra_content`: a save would delete it, so every command that writes
  the database refuses it unless run with `--discard-extra-content` (see
  [Content mesh does not keep](#content-mesh-does-not-keep)).
  With a [`fleets.yaml`](configuration.md#fleets-fleetsyaml) beside the
  template it also warns, for active nodes, of a fleet the file does not
  define (`unknown_fleet`, one per fleet) and of a node whose `management`
  is `template` in a fleet with `manage: false`
  (`managed_in_unmanaged_fleet`); a file that does not load is itself a
  warning (`fleets_unavailable`). Without the file it warns once when active
  nodes have a fleet (`fleets_file_missing`), with their number and the path
  where the file is expected.
- `backup` writes only into the backup directory and never rewrites the
  database itself.
- `restore` replaces the live database with another file, so unlike
  `backup` it holds the cross-process write lock for the whole operation
  (as `forget` and `renumber`, which save the database, do too), excluding a concurrent `mesh provision`/`mesh
  admin` run. The current database is itself backed up first, so a
  restore is always reversible: the command prints where that backup
  went (`pre_restore_backup` with `--json`, next to `target` and
  `restored_from`; `null` when there was no database yet), and `mesh db
  backup --list` lists it. The restored
  file is loaded back immediately to confirm it is actually valid —
  restoring a corrupt or non-ODS file fails loudly on the spot rather
  than breaking the next unrelated `mesh` command. Pass either a
  `BACKUP` path or `--known-good`, never both — the latter restores the
  single safety copy every successful database load refreshes (see
  [Recovering from a bad hand-edit](database.md#recovering-from-a-bad-hand-edit)),
  which is also exactly what a load-failure error's hint points at.
- `list` is the offline counterpart to `mesh status`: a plain dump of the
  `Nodes` sheet's own content (short/long name, hardware model, firmware,
  management mode, region, role, authorized admin key refs; `--json`
  also gives `notes`) —
  no device connection, no `MESHPROVISION_CONTACT`, no network round
  trip. Shows an `Archived` column/field for every node, archived or not.
- `forget` archives (soft-deletes) a node: it's excluded from the default
  reports of `mesh status`, `mesh health` and `mesh network`, and refused by `mesh provision`/`mesh admin
  bootstrap`/`mesh adopt` (not bypassable with `--force`), but its row —
  including `authorized_admin_keys` and `notes` — is never deleted, so
  audit history survives. `mesh db list` still shows it. Its
  `short_name`/`long_name` are freed for a replacement device to reuse
  (an archived node's name is excluded from the pattern's used-name
  count, unlike every other field on the row). There is currently no
  CLI command to un-archive a node; the hint on a refused command names
  the manual workaround (edit the `archived_at` cell by hand).
- `renumber OLD [NEW]` moves a node's row to the id its firmware now
  reports. Without `NEW` it is the id firmware 2.8 derives from `OLD`'s
  recorded public key (or, with none, from the pending keypair an
  interrupted `mesh provision` left for `OLD`), and the confirmation says
  so (`!NEW is the id firmware 2.8 derives from !OLD's recorded key.`).
  Refused (exit code 4) when `OLD` has neither, when the two derive
  different ids (name the one the device reports), or when the derived
  id is `OLD` itself (`already at its key-derived id`); every guard below
  applies to the derived id as to a named one. Firmware >= 2.8 derives a node's id from its public key
  (`crc32(public key)`, see
  [Firmware 2.8 and beyond](firmware-compatibility.md)): a node upgraded
  from 2.7 comes back under a new id on its first 2.8 boot, and a 2.8
  node after every key change. Offline, under the write lock, after a
  backup and a confirmation (`--yes` to skip it), it moves the `Nodes`
  row (with `; node id was !OLD until <date> (firmware 2.8 key-derived
  id)` appended to `notes` on the same line, `<date>` being the UTC
  date; `(moved by hand with --force)` when `NEW` derives from no key
  `OLD` is known to hold), the `OLD_pub`/`OLD_priv`/`OLD_psk` key rows
  (material, origin and timestamp kept) and every `authorized_admin_keys`
  reference to them, on every row; then, after the save, the node's
  pending-keypair file, its lorastats region memo entry and its `mesh
  health` history (`Health history moved to !NEW.`), so `mesh status
  --detail full` keeps its metrics, uptime and 1d/7d/30d counts. A pending
  keypair that cannot be moved stays under `OLD` with a warning; the next
  `mesh provision` of `NEW` takes it from there (and removes it once the
  database is updated) only when the device holds both its halves and
  `OLD` has no row. A history `NEW` already has is kept, `OLD`'s left
  where it is, with a warning naming its file (also one a `mesh health` or
  `mesh status` run writes for `NEW` at the same moment: it is never
  overwritten); one that cannot be read, or written under `NEW`, stays
  under `OLD` with a warning, and the renumber stands either way. It
  prints `Renumbered !OLD to !NEW.` first, then the key rows and
  references moved, then what followed the save (pending keypair, health
  history, template), each warning after that line. A cache directory owned by another user or writable by
  others (see [Configuration](configuration.md)) is not touched: `The
  health history and region memo entry of !OLD were not moved to !NEW:
  ...`, also from `mesh provision`. `NEW` must be
  the id derived from `OLD`'s recorded public key (which no other node row
  may hold), or from the pending keypair an interrupted `mesh provision`
  left for `OLD`, unless `--force`. Always refused (exit code 4): `NEW`
  equal to `OLD`, reserved (below 10, or `ffffffff`), already a row or
  holding key rows or a pending keypair (never overwritten: provision the
  device reporting `NEW` first; an archived row at `NEW` stays for its
  audit history, and the hint says to delete it by hand if it is no longer
  needed); `OLD` archived. `OLD` without a row is
  exit code 3, as for `forget`, with the hint `Name the id the database
  has: mesh db list; mesh db renumber lists the nodes that came back
  under a new id.` Afterwards it reads the template (never
  editing it): when its `admin_nodes` names `OLD`, which now names no key
  row, it says `Template PATH names OLD in admin_nodes: change it to NEW.`;
  when it loads and does not, nothing; when there is none or it does not
  load, it reminds you to rename `OLD` in `admin_nodes` whenever `OLD`'s
  public key moved. A region memo entry `NEW` already has that is
  newer than `OLD`'s is kept.
  `renumber` with no argument changes nothing: it lists the nodes to
  renumber, from the key data `mesh network` stored (offline, nothing is
  fetched; see [`mesh network keys`](#mesh-network-keys)). A node is listed
  when its recorded public key was heard advertised on the id firmware
  2.8 derives from it, that id being no other row's: ``!OLD NAME: now !NEW
  on firmware 2.8; run `mesh db renumber OLD` `` when the old id was heard
  last before the new one first was, at most a week before (what `mesh
  network keys` calls a *migration*), `may now be !NEW` when the old id was
  not heard at all, or only longer before, in any region (a clone looks the
  same: check the device). Each line ends with when and where the new id
  was last heard: `(!NEW last heard <time>, PL)`. Our node heard with the
  key at the same time as the new id, or after it, is not listed, nor is a
  move back to an id the row's `notes` say it had (a `node id was !X until
  <date>` entry), unless that id was heard with the key after that day. A move the
  guards below would refuse says why instead of naming the command.
  `Nothing to renumber.` otherwise, when the key data was read and every
  region of ours is fresh; a region of ours whose key data is over a week
  old or was never fetched, no key data at all, or key data that could not
  be read is named, and the line then says `Nothing known to renumber:`
  and why. A database with no active nodes says only that (`Nothing to
  renumber: the database has no active nodes.`). Only default-channel
  NodeInfo shows keys: `mesh db renumber OLD` moves a node that is not
  listed just the same. `--force`, `--yes` and `--discard-extra-content`
  without `OLD` are a usage error (exit code 2).
  `--json`: `old`, `new`, `derived_from` (`recorded-key` or
  `pending-keypair` when `NEW` was left out, else `null`), `keys`,
  `referencing` (the rows whose references changed), `note`, `pending_keypair` (its new path or
  `null`), `region_memo` (the region moved or `null`), `template_admin_nodes`
  (whether the template's `admin_nodes` names `OLD`, `null` when it was not
  read), `health_history`
  (`moved`, `kept`, `failed`, or `null` with no history to move) and
  `discarded_extra_content`.

### What mesh changed by itself

`mesh db learned` lists each cell that mesh changed without a question, from a
[website](#what-the-websites-change-in-the-database) or from [a node's
answer](#what-a-reply-changes-in-the-database), from [a connected
device](#what-a-device-has-heard) or by [`mesh probe`](#mesh-probe), the oldest first:

```text
2026-12-29 23:48  Hilltop (deadbe01) firmware 2.8.3.2611010000 -> 2.8.4.2612281054 (loranet 22:48)
2026-12-29 23:48  Hilltop (deadbe01) hardware (empty) -> RAK4631 (loranet 22:48)
2026-12-30 01:37  Hilltop (deadbe01) firmware 2.8.4.2612281054 -> 2.8.4.2612290930 (ota reply 01:37)
```

First is when mesh wrote it, last the source (`reply` is an answer to `ver`, `ota reply` one to `ota`, `device` a connected device about itself, `gateway` and its id one about a node it heard, `probe` an answer to `mesh probe`)
and from when its value is. After the time of a `probe` stands what proves that the node sent it:
`its key`, `its signature` or `channel key only`. In `--json` that is `proof` (`key`, `signed`,
`channel`), `null` for the other sources. The list keeps old and new positions, also after you clear the
cells: look before you show it to anybody. `--differs` lists what is
only reported, until the database or the source changes. An image that may not run (`image_in_doubt`)
is listed until the node answers to `ver`, or a website reports the recorded version later than that:

```text
2026-12-29 23:48  Hilltop (deadbe01) role: the database has ROUTER, but CLIENT was seen (loranet 22:48)
2026-12-30 01:37  Hilltop (deadbe01) LoRaOTA: the database has none, but node or hub was seen (ota reply 01:37)
```

The second line is a node that answered to `ota` although its recorded build has no LoRaOTA. That column
follows from the build, so mesh does not write it: an answer to `ver` gives the build and ends the line.

It is offline and changes no file. The list is `learn/learned.jsonl` in the cache directory, one
line per change, readable by you only and without any key. At 256 KB it becomes `learned.1.jsonl`,
which replaces the one before. `learn/looked.json` has the time of the last comparison, for `mesh
next`. Another database has its own lines. When you delete the file, mesh
forgets which answers of a node it recorded, so a website's value may replace one sooner; replies
that are still stored count all the same. `learn/agreed.json` beside it holds the value at which a
website and a cell last agreed, by which mesh knows that you changed the cell; without it the next
newer report counts again. [`mesh db renumber`](#mesh-db) moves neither: a node starts anew under
its new id, and only reports about the new id count there. With `--no-cache` it is used as usual. A
line that cannot be written costs only the line.

### What a device has heard

`mesh db scan` connects to a device, such as your gateway, and compares the database with the list of
nodes that device keeps:

```text
deadbe0a has 4 node(s) in its list, itself included; 3 of them in the database:

  Node       Name           Heard        Hops   SNR   Key     Heard differently
  deadbe0a   Base station   connected    -      -     same    -
  deadbe01   Hilltop        1 h ago      1      5.5   same    role CLIENT
  deadbe02   Old mill       7 days ago   1      5.5   OTHER   -

recorded: Base station firmware 2.8.3.2611010000 -> 2.8.4.2612281054 (device 04:09)
recorded: Hilltop hardware (empty) -> RAK4631 (gateway deadbe0a 03:09)
```

**It sends nothing.** The device hands over its list when mesh connects, as for every command that
connects. Nothing goes over the radio, no node is asked, and nothing is written to the device. The
positions in the list are not looked at. Connecting over TCP may disconnect another program from it.

**What is recorded.** Of the connected device itself a newer firmware version, its build, bootloader
version and hardware model. Of the others only a hardware model where the row has none, when the
device heard the node after the row was updated and has the recorded key for it, or no key is
recorded. That is [no proof](database.md#cells-mesh-changes-by-itself). A record dated in the future
counts for nothing. A node list has no
firmware versions: ask the node (`mesh dm ask NODE ver`), or run `mesh status`. The database is
locked for that save only, after the connection is closed.

**What is only shown.** Another short or long name, role or hardware model is in the last column and
in [`mesh db learned --differs`](#what-mesh-changed-by-itself). The names in the list are those the
node last sent, so after you rename a node the list can have the old ones for some hours.

**Keys.** `OTHER` is a key that is not the recorded one: the database is out of date, the node was
re-flashed and the device still has its old key, or another device uses the id. When the id derives
from the recorded key it is another device. Nothing else of that node is compared then. A warning
also says when one of our keys is in the list for another id: the node itself after its update
to firmware 2.8 ([`mesh db renumber`](#mesh-db)), or a clone. No key is printed.

The exit code is `0`, also with differences and when the database is busy (`not recorded (database
busy)`). It is `4` when the database does not load, before mesh connects, and `5` when the device
cannot be reached.

### Content mesh does not keep

Every save rebuilds the database from the `Nodes` and `Keys` columns. The
`Nodes` sheet's `notes` column is the place for your own text; anything
else is deleted by the next save: another sheet with content, a cell
right of a sheet's last column, a comment (other than the column
descriptions mesh writes on the header row), a drawing, image, text box
or chart, or a value a merge hid. Read-only commands load such a file and
warn; `mesh db verify` reports it as an `extra_content` error. Every
command that writes the database (`mesh provision`, `mesh admin
bootstrap`, `mesh admin import`, `mesh adopt`, `mesh db forget`, `mesh db
renumber`, `mesh fleet add`, `mesh fleet set`) refuses it with exit code `4` when it opens the file, before
it changes anything or talks to a device, unless run with
`--discard-extra-content`. With that flag, the command first copies the
file as it is into its backup directory (the same place and naming as
`mesh db backup`, and pruning nothing), warns which content the save
deletes and where that copy is, and then runs as usual: its save, if it
gets to one, deletes the content. With `--json`, the command's document
reports `discarded_extra_content`: `null` when nothing is discarded (the
flag not given, `--dry-run`, or nothing to discard; no backup is taken
then), else `places` (each `"<cell> (<what>)"`, as the refusal names
them) and `backup` (the copy's path). A sheet name longer than 64
characters is cut to 63 and `…` wherever it is named.

## `mesh peers`

```bash
mesh peers --port /dev/ttyUSB0            # report what is missing
mesh peers --port /dev/ttyUSB0 --apply    # write it
mesh peers --host 192.168.1.20 --apply --json
mesh peers --port /dev/ttyUSB0 --apply --prune-archived   # also unfavorite archived nodes
```

Makes the connected device know the rest of your fleet and keep it
favorited. Every active (non-archived) node in the database, except the
device itself and the nodes of a fleet with `manage: false` in
[`fleets.yaml`](configuration.md#fleets-fleetsyaml) (named in one line; what
the device already holds of them, a favorite included, is left alone), is
sent to the device as a **contact** (id, names, hardware
model, role and the public key the Keys sheet records for it) and marked
**favorite**. A device only keeps the nodes it has heard recently and
evicts the rest; a favorite is never evicted, which matters most for
routers and base stations that must always reach, and hold the keys of, the
whole fleet.

A node whose fleet the file does not define, or that has no file to define
it, is not sent either; a warning names it. On a device that is itself in a
`manage: false` fleet, or in one defined nowhere, `--apply` is refused before
anything is written (exit code 5); the report without it still works.

Without `--apply` it only prints what is missing. With `--apply` it writes
and then reconnects and re-reads the device, so a write the firmware
silently dropped is reported (exit code 5), like `mesh provision`. If it
cannot reconnect, or a different device answers the reconnect, every node
it tried to write is reported `unconfirmed` (exit code 5, the `--json`
report still printed); run it again to check.
It is idempotent: a second run finds nothing to do. The database is only
read.

Three cases are reported and deliberately left alone: a node with no public
key in the Keys sheet cannot be added as a contact (it is still favorited if
the device already holds it under a key that passes the same weak-key audit;
otherwise it is reported like a weak key and not favorited); a node the device
holds under a *different* public key is not overwritten — that is either a
stale database or a spoofed identity, for you to decide (`mesh adopt` re-reads
the device; when that node got a new key on firmware before 2.8, the device
keeps the old one, and the message names the expected, untested remedy:
remove the node from it with `meshtastic --remove-node` and run `mesh peers`
again); and a node whose recorded public key fails the weak-key audit (the
structural checks and known-bad-keys blocklist of `mesh db verify`) or is
shared with another node is neither added nor favorited, because a favorite is
never evicted — run `mesh db verify`, then re-key the node (`mesh provision
--force-regenerate-key`). A run that leaves only such cases says so instead of
reporting the peers in sync; its exit code stays `0`.

`--prune-archived` also unfavorites every node archived in the database
(`mesh db forget`) that the device still has favorited, so the device may
evict it again. It only unfavorites: the device keeps the node and its key
until it evicts it or you remove it by hand, and the device's own node is
never touched. Without `--apply` it is only reported; an unfavorite the
device did not keep is reported after the read-back ("still has …
favorited", exit code `5`). The `sync_peers` step of `mesh provision` never
prunes.

Takes the same connection flags as `mesh provision` (`--port`,
`--ble-address`, `--ble-scan`, `--host`, `--interface`, `--timeout`,
`--ble-scan-timeout`) and `--json`. Run it once per device; to do it as the
last step of every provisioning run, leave `sync_peers: true` (the default) in
the template ([configuration](configuration.md)).

## `mesh fleet`

```bash
mesh fleet list
mesh fleet list --json
mesh fleet add deadbe0f --fleet friends --short-name EX1 --long-name "Example friend 1"
mesh fleet set deadbe01 deadbe02 --fleet hilltops
mesh fleet set deadbe01 --watch critical
mesh fleet set deadbe02 --no-fleet
mesh fleet set deadbe01 --no-watch      # its fleet's default again
mesh fleet firmware
mesh fleet firmware --fleet hilltops --latest 2.8.4.2612262108
```

A fleet is a name that groups nodes: the ones on hilltops, the ones you
carry, a friend's. It is the `fleet` cell of a node's row, and exists as
soon as one row names it or a `fleets.yaml` (below) defines it. A node is in
one fleet or none. The `watch` cell
says how closely that one node is watched. Both are cells you may also edit
in LibreOffice (see [the Nodes sheet](database.md#nodes-sheet)). The
commands use only the database, and `list` and `firmware` also the
`fleets.yaml`: no device, no network.

What a fleet is (whether mesh manages its nodes, who names them, their
default watch level, which template settings differ) goes in an optional
[`fleets.yaml`](configuration.md#fleets-fleetsyaml) beside the template.

`mesh provision` and `mesh peers` follow that file (see [Provisioning by
fleet](#provisioning-by-fleet)). `mesh status` and `mesh health` show each
node's fleet, judge the node by that fleet's settings and take `--fleet` (see
**Fleets** under [`mesh status`](#mesh-status)), and follow its [watch level](#watch-levels).

| Option | Meaning |
|---|---|
| `--fleet NAME` (`add`, `set`) | The fleet: letters a-z, digits and dashes, at most 32 characters, not starting with a dash; capitals are read as lower case. Required for `add` |
| `--fleet NAME` (`firmware`) | Report on the active nodes of this fleet only (repeatable). An unknown name is refused with exit code `2`, naming the known fleets |
| `--latest VERSION` (`firmware`) | The fork version to compare with, such as `2.8.4.2612262108`; anything else, an upstream version or ten digits that are no date and time too, is refused with exit code `2`. Default: the newest one in the database. See [Firmware report](#firmware-report) |
| `--no-fleet` (`set`) | Take the nodes out of their fleet; not together with `--fleet` |
| `--watch` (`add`, `set`) | `critical`, `normal` or `quiet`. See [Watch levels](#watch-levels); an empty cell means the fleet's default |
| `--no-watch` (`set`) | Empty the nodes' `watch` cell; not together with `--watch` |
| `--short-name`, `--long-name` (`add`) | The node's names, at most 4 and 24 bytes (UTF-8) |
| `-y`/`--yes` (`add`, `set`) | Assume yes to the confirmation |
| `--discard-extra-content` (`add`, `set`) | Save even though the database holds content mesh does not keep (see [Content mesh does not keep](#content-mesh-does-not-keep)) |
| `--json` | Emit JSON instead of human text |

- `list` counts each fleet's active and archived nodes, and its active
  nodes that carry a watch value of their own; the nodes in no fleet come
  last, as `(none)`. A `fleet` cell that is not a fleet name is listed as it
  is, after a warning. With a `fleets.yaml` it also lists the file's fleets
  that have no node, says for each whether it is managed, where its names
  come from and its default watch level, and names the fleets the file does
  not define. A `fleets.yaml` that is not valid fails it with exit code `2`.
- `firmware` shows what each active node runs and which ones are behind: see
  [Firmware report](#firmware-report).
- `add` creates a row for a node you cannot connect to. The row is
  `observed`, so `mesh provision` leaves the node alone unless run with
  `--enroll`; role, region and everything else you did not give stay empty,
  not guessed. It is an active node from then on: `mesh status`, `mesh
  health` and `mesh network` report it, one that was never heard makes
  `mesh status` and `mesh health` exit `7`, as does an offline one for
  `mesh status` and a `crit` verdict for `mesh health`, unless it is watched
  as `quiet`, by `--watch quiet` or by its fleet; its names count as
  taken when `mesh provision` picks one. If `fleets.yaml` defines its fleet,
  without `manage: false`, `mesh peers` (also as the last step of `mesh
  provision`) handles it like every other row, so a device that already
  holds the node favorites it, and that favorite stays on the device. `add`
  warns about the exit codes (for a quiet node it says that there are none),
  and about the favorite where it applies, before it asks.
  A node that has a row, archived or not, is refused with exit code `4`.
  For a node you can connect to, use [`mesh adopt`](#mesh-adopt).
- `set` changes or empties the fleet, the watch value or both on every `NODE` named,
  and nothing else on the row; `last_updated_ts` stays as it was. It checks
  them all first: one that is not in the database (exit code `3`) or archived (exit
  code `5`) leaves every one unchanged. A node that already has the values
  is named (`Already so: ...`); when all do, nothing is asked or written.

With `--json`, each prints one document:

| Subcommand | Keys |
|---|---|
| `list` | `fleets_path` (`null` without a `fleets.yaml`), `fleets` (each `fleet`, `managed`, `names` (`pattern`, `manual`, or `null` when not managed), `watch` (the fleet's default), `active`, `archived`, `watch_set`: the count of `critical`, `normal` and `quiet`), `no_fleet` (only the last three). `managed`, `names` and `watch` are all `null` for a fleet the file does not define |
| `add` | `node_id`, `short_name`, `long_name`, `management`, `fleet`, `watch`, `discarded_extra_content` |
| `set` | `nodes` (each `node_id`, `fleet`, `watch`, `changed`), `discarded_extra_content` |
| `firmware` | `latest_version`, `latest_source` (`option` or `database`; both `null` when no fork version is known), `nodes` (each `node_id`, `short_name`, `long_name`, `fleet`, `build_env`, `firmware_version`, `origin` (`fork`, `upstream` or `unknown`), `bootloader_version`, `lora_ota` (`node`, `hub`, `none` or `unknown`), `behind` (`true`, `false`, or `null` for no verdict); other text that is not recorded is `""`) |

### Firmware report

`mesh fleet firmware` lists the build, version, bootloader and LoRaOTA
support (see **Firmware build** under [Device facts](#device-facts)) of every
active node, and which nodes are behind. It reads the database only: a
version is the one `mesh provision` or `mesh adopt` last read from the
device, or that you typed in, so a node flashed since then shows its old one.

- A version of the nightly fork is `X.Y.Z` and ten digits, the UTC date and
  time (`yyMMddHHmm`) of the commit it was built from: `2.8.4.2612262108`.
  A node is behind when that number is lower than the latest version's.
- An upstream version ends in a commit hash (`2.8.4.9634bd4`), which does not
  tell its age. It is shown as `upstream` and never compared with a fork one.
- Any other text, an empty cell and a bare `2.8.4` (which may be either one,
  cut short) are `unknown`, and not compared either.

The latest version is `--latest`, else the newest fork version of any active
node in the database, also one that `--fleet` leaves out. That one is only
the newest *you* have: when every node runs the same old build, none is
behind. A node that runs a newer version than `--latest` is not behind, and is
named in a warning, as the version given is then probably mistyped or out of
date.

mesh never contacts the fork's site. To find the latest version, open
<https://nightly.format.ovh/> (a third-party, unofficial site, which may
change) and find your board: the name of a file you download, and the address
of its link, hold the whole version (`firmware-BUILD-2.8.4.2612262108.uf2`).
Do not put a version together from the top of the page: it gives only `2.8.4`
and the time of the latest commit, which appears to be local time, not the UTC
of the version, so every node would show as behind. That commit may also not
be built yet for your board, or its build may have failed.

The exit code is `0` whatever the report says; `1` when it could not be
written.

### Watch levels

A node's level is its own `watch` cell, else its fleet's `watch` in
`fleets.yaml`, else `normal`:

| Level | `mesh status` exits `7` when the node is | `mesh health` |
|---|---|---|
| `critical` | stale, offline or unseen | not heard, silent hours, low battery, boots and one gateway only are `crit` where they would be `warn`, so they exit `7` |
| `normal` | offline or unseen | as described under [`mesh health`](#mesh-health) |
| `quiet` | never | shown with its verdict, which never changes the exit code; not counted in other nodes' importance |

The thresholds are the same for every level. A failed source, an entry or
field that could not be read, and a failed history refresh exit `7` whatever
the level, also when they concern a quiet node. When a reported node is
`critical` or `quiet`, each node in the `--json` of both commands has its
level as `watch`, and `mesh health NODE` names it in the first line.

## `mesh ota`

```bash
mesh ota inspect firmware-ota-seed.zip
mesh ota inspect firmware-ota-seed.zip --json
```

LoRaOTA updates a node's firmware over LoRa. It starts from a *seed package*:
the `...-ota-seed.zip` that the seed-ota button of the nightly fork's
(third-party) site signs in the browser. A node accepts the update from its
neighbour only when one of the node's own admin keys signed it, and a transfer
takes many hours, so check the package first.

`inspect FILE` reads the package and the database. It is offline and changes
nothing: it flashes nothing, contacts no node and no website, and never asks
for or reads a private key. Nothing is recorded, as the file says nothing of what a node runs. It prints:

- the file's name and SHA-256, the names of the files inside, and the size of
  the firmware image;
- that the checksums match: the ZIP's own, the firmware's CRC16 (against the
  init packet and `manifest.json`) and the signed manifest's CRC32;
- the SHA-256 of the 192-byte signed manifest. Its fields are not documented,
  so mesh does not interpret them;
- who signed it: the `Keys` sheet refs and the fingerprint of the key, or
  `none of your admin keys`;
- which active nodes list that key as an admin key, in
  `authorized_admin_keys` or `unregistered_admin_keys`. The others would
  refuse the package. This is what the database last recorded, not what a
  node holds now.

| Exit code | When |
|---|---|
| `0` | An `admin_public` key in the `Keys` sheet signed it, and at least one active node lists that key as an admin key |
| `6` | Anything else, and the report says which: no key in the `Keys` sheet signed it; the signer is there, but no active node lists its key (a node's own key, which that sheet also holds, or one that only archived nodes list), so none would accept the package; or the key is only in a node's `unregistered_admin_keys`: that node would accept the package, but nobody has recorded whose key it is |
| `2` | `FILE` is no seed package, is damaged, or cannot be read. Nothing is printed on STDOUT |
| `4` | The database is missing or cannot be read |
| `1` | The report could not be written |

**What it does not prove.** A good signature says who signed the manifest, not
that the firmware is the version you want, is made for your board, or is
harmless: whoever signed trusted the site for that. mesh also does not check
that the manifest describes the firmware image beside it. The SHA-256 tells
whether two copies of a file are the same one. If the site or a person gives
you a hash of this very file, compare it; but signing uses random numbers, so
each press of the button makes a different file, and the hashes the site lists
for its ordinary downloads are of other files.

**After a good result** somebody flashes the package once, unchanged, on the
node that is to send it on; mesh does not flash. For Seeed solar nodes see what a user
reports about Bluetooth, and Seeed's advice against it, under
[Sending a firmware image to a neighbour](#sending-a-firmware-image-to-a-neighbour).
Then ask that node for `ver`, and plan the transfer with `mesh dm seed
--dry-run`.

The file is treated as untrusted: at most 4 MiB, exactly the three files such
a package has, a size limit for each, nothing written to disk. Only a ZIP laid
out as the site writes it is read. One that is encrypted, compressed or ZIP64,
or that holds data before, between or after its files, extra fields or
comments, is refused, as another program could find other files in it. So
give the file as the site saved it, not packed again. A symbolic link
is followed; anything but a regular file is refused.

`--json` prints `file`, `sha256`, `members`, `image_size`, `checksums_ok`
(always `true`: a package with a wrong one exits `2`), `manifest_sha256`,
`signed_by_known_key` (whether the signer is in the `Keys` sheet; exit code
`0` also needs `nodes` not to be empty), `signer_refs`, `signer_fingerprint` (`null` when no
recorded key signed it) and `nodes` (the active nodes that list the key, each `node_id`, `short_name`).

## `mesh dm`

```bash
mesh dm ask deadbe01 ver --gateway deadbe0a --dry-run   # an estimate; sends nothing
mesh dm ask deadbe01 ver --gateway deadbe0a --host 192.0.2.10 --transmit  # sends it, updates the row
mesh dm import deadbe01 ver reply.txt                # updates the row too
mesh dm import deadbe01 ota ota.txt                  # so does an installed image
mesh dm import deadbe01 directs -                    # paste, then Ctrl-D
mesh dm record deadbe01 --dry-run                    # what its last replies change in the row
mesh dm show deadbe01
mesh dm fixture deadbe01-20261228T200000Z --out ver.json
mesh dm listen --gateway deadbe0a --host 192.0.2.10  # receive replies; sends nothing
mesh dm seed deadbe01 deadbe02 --gateway deadbe0a --dry-run  # may it send on the image it holds?
mesh dm seed-status                                  # which transfers were started
mesh dm progress deadbe01                            # how far one is, and how long it still takes
mesh dm install deadbe02 --gateway deadbe0a --dry-run  # may it install what it received?
```

A node running the nightly fork answers admin commands sent to it as a private
message: `!ver`, `!ota`, `!directs`, `!help`. These commands keep such answers
and read them, estimate what asking would cost, and can ask. **Only
`--transmit`, with `ask`, `seed`, `seed-stop` or `install`, sends anything**, one command at
a time; only those and `listen` connect to a node.
You can also ask in the phone app, from an account whose key is one of the
node's admin keys, and paste what comes back.

**`listen --gateway NODE`** connects to a node of yours and stores the replies
it receives; see [Listening for replies](#listening-for-replies).

**`ask NODE COMMAND --gateway NODE --dry-run`** plans one command and prints a
report; see [Planning a command](#planning-a-command). With `--transmit` instead
it sends the command and waits for the reply; see [Sending a
command](#sending-a-command). None of its commands changes anything on the node.

**`seed NODE TARGET`, `seed-stop NODE` and `seed-status`** make a node send the
firmware image it holds to a neighbour over LoRa, end that, and show what was started.
**That takes a shared channel for hours to days**; read [Sending a firmware
image to a neighbour](#sending-a-firmware-image-to-a-neighbour) first.

**`progress NODE`** shows how far a transfer is and about how long it still takes, from the
stored answers alone; see [Following a transfer](#following-a-transfer).

**`install NODE`** makes a node install the image it received, and **reboots it**;
see [Installing a received image](#installing-a-received-image).

**`import NODE COMMAND FILE`** stores a reply. `NODE` is the node that sent it
(mesh cannot check that: the text does not say; it need not be in the
database), `COMMAND` is `ver`, `help`, `ota`, `directs`, `seed`, `seed-stop` or `install`,
with or without its `!`, and `FILE` holds the text, or is `-` for STDIN. Put the messages of one
reply in one file, in any order, and leave out what the app adds, such as
names and times. At most 16 KiB. With `--json` it prints `id`, `node_id`,
`command`, `parsed`, `recorded` (the facts of a `ver` or `ota` reply, when the row has them now, else
`null`), `changed` (the columns that changed), `not_recorded` (why not; see [What a reply changes in
the database](#what-a-reply-changes-in-the-database)) and `discarded_extra_content`.

**What mesh reads out of it.** The formats are documented nowhere and may
change with any build, so mesh knows only those that were captured or read in the
fork's source, each under an id:

| Parser | Fields |
|---|---|
| `ver/1` | `firmware_version`, `commit`, `build_env`, `bootloader_version`, `bootloader_address`, `softdevice_fwid`, `softdevice_version`, `uptime_minutes`, `reset_reason` (as the node words it) and the `ota_` fields below |
| `ota/1` | `ota_state` (`none`, `rx`: receiving, `verify`: checking, `ready`: a received image waits to be installed, `failed` or `installed`), `ota_version`, `ota_done` and `ota_total` (the two numbers of `277/277`), `ota_seedable` (whether the line ends in `seed`: the node can send that image on), `seed_duty_percent`. `OTA none` alone gives only the state. `node_phase`, unless the node is idle: `receiving`, `verifying`, `ready`, `failed` or `installing`. On a node that sends or sent an image: `seed_target` (the receiver's id), `seed_state` (see [the states](#sending-a-firmware-image-to-a-neighbour)), `seed_done` and `seed_total`. A build can add a mode suffix and flags to the lines about a transfer; mesh reads them and reports them as `seed_mode`, `seed_airtime_percent`, `seed_repeat` and `seed_flags` (a list), or as `seed_suffix`, the text, in another form. What they mean is not documented by the firmware's help. After an interruption: `resumes_seed`, `resumes_nodeinfo`, `resumes_rx`, `keys_restored` (counts) |
| `directs/1` | `neighbors` (each `node_id`, `short_name`, `snr`, `age` as written, such as `12h`, or `null` where the node writes `?`), `neighbor_count` (as the node states it), `pages`, `pages_received`, and `complete`: every page is there, with as many neighbours as stated. When the page headings end in a word such as `clk?`, `header_tokens` lists it as written, each different one once; what it means is documented nowhere |
| `help/1` | `commands`, without their arguments |
| `seed/1` | `answer` (as `result` in [the table of answers](#sending-a-firmware-image-to-a-neighbour)) and, where the answer has them, `seed_target`, `seed_airtime_percent` and the flags of `ota/1` |
| `seed-stop/1` | `answer`: `ok`, `none_running` or `not_supported` |
| `install/1` | `answer` (as `result` in [the table of answers](#installing-a-received-image)) |
| `seed-result/1` | What a node writes by itself when a transfer has ended, so after any command or none: `seed_target`, `seed_state`, `seed_done`, `seed_total` |

The first four were captured on version `2.8.4.2612262108`, all but `help/1` also on
`2.8.4.2612281054`. The states of an image in `ota/1` and the answers of the other four are complete by the fork's
source at commit `dc1a0f4`; not each was seen from a node. The names of the states of a transfer
are not in the part of the source that was read, so a node may use another one. A field the reply does not have is
missing. A line of any other form is listed under `unparsed`, never guessed at,
and a reply of an unknown format has `parser` `null` and all its lines there.
That is a normal result with exit code `0`; the text is stored all the same.
Two replies to the same command in one file are not read either, as mesh cannot
tell which one holds.

#### What a reply changes in the database

A `ver` reply states what a node runs, so `ask --transmit`, `listen` and `import` write its
`firmware_version`, `build_env` and `bootloader_version` to the node's row as soon as the reply is
stored, without asking. STDERR has a line for each cell that changes, with the `lora_ota` that
follows from a new build, and none when the row had it all:

```text
recorded: Hilltop firmware 2.8.4.2612262108 -> 2.8.4.2612281054
recorded: Hilltop firmware 2.8.4.2612281054 -> 2.8.4.2612262108 (older than before)
```

The second one is a node that went back to an older version: it says so itself, so that is recorded
too. `(only observed)` after the name marks a node mesh does not manage. A fact the reply does not
state leaves its cell as it is, and no key, name or other cell changes, `last_updated_ts` included.

**An `ota` reply** gives the `firmware_version` too, and only that, when its first line calls a whole
image `installed` (`OTA installed 2.8.4.2612281054 277/277 seed`). Any other state (`rx`, `verify`,
`ready`, `failed`) is about an image that does not run. `installed` is weaker than `ver`: the image
keeps that state when the node is flashed over USB later. So where the row or a later `ver` reply has
another version, the image must be newer than that one, and one of these must show that it was
installed after the other version was seen:

- it was built after that, by the time at the end of a fork version, or
- another `ota` reply stored since then had it as `rx`, `verify` or `ready`.

The other version was seen when the row was last updated, when mesh recorded it by itself, or when the
node answered to `ver`, whichever is latest. Without such a sign nothing is written,
`mesh db learned --differs` lists the image, and an answer to `ver` settles it. The images of a hub
(`LoRaOTA` `hub`) are for other boards and never count. A website that reports the recorded version
later than the node's answer settles it as well, for `--differs` and for `mesh next`.

mesh cannot see two cases, both with an image that arrived after the row was written: it was installed
and then replaced over USB before the node was asked again, or its install failed and the node calls it
`installed` all the same. The row then has the version of the image until `ver` or `mesh adopt`
corrects it.

**The other replies change nothing.** `OK installing` only says that an install began, `verified` at
the end of a transfer is about an image, and `directs` lists other nodes with values the database has
no column for.

A reply is left out, with a line `not recorded (...)` that says why, when:

| `not_recorded` | The reason |
|---|---|
| `not_read` | It is no `ver` reply that `ver/1` reads. |
| `image_in_doubt` | An `ota` reply calls an image installed, but the database or the last `ver` reply has another version, and that one is newer or cannot be compared, or nothing shows that the image was installed after it was seen. `mesh db learned --differs` lists it. Ask for `ver`. |
| `hub_image` | An `ota` reply of a hub: its images are for other boards. |
| `image_left_over` | The same, and the node had that image installed already when it answered to `ver` that it runs another version. There is nothing to do. |
| `partly_read` | mesh cannot read every line of it. `mesh dm record NODE` takes the lines it can read. |
| `not_in_database`, `archived` | The node has no row, or an archived one. |
| `wrong_key` | It came under another key than the one recorded for the node now, so the recorded key was replaced meanwhile. (`ask` and `listen` do not even store a reply whose key is wrong when it comes in.) The key is not stored with the reply, so `mesh dm record` and `mesh next` cannot tell this later. |
| `no_key` | `listen` only: the node has no recorded key, so nothing shows that it sent the reply. If you trust it, run `mesh dm record NODE`; it says so again. |
| `future_dated` | It is dated in the future, so the clock was or is wrong. |
| `not_newest` | A newer reply that states these facts is stored. |
| `row_is_newer` | The row's `last_updated_ts` is not older than the reply: `mesh provision` or `mesh adopt` read the node since. Or mesh recorded a later value since, for example from loranet.pl (see `mesh db learned`). |
| `no_database`, `database_busy`, `database_error` | There is no database, another `mesh` command kept it locked for 5 s, or it cannot be read or saved, for example because it holds [content mesh does not keep](#content-mesh-does-not-keep). |
| `turned_off` | You turned recording off; no line is printed for that. |

`listen` stores every reply it has before it records one. If Ctrl-C or a signal stops it while it
records, it names `mesh dm record NODE` for each reply that may not be in the database yet.

None of these changes the exit code: the reply is stored. `--json` of `ask` and `import` has the
reason as `not_recorded`, else `null`, and STDERR has no line when the row had the same facts anyway.
mesh cannot tell how old a pasted reply is: an old one puts old facts in the row, so import a reply
when you get it, or with `--no-record`.

**To switch it off**, give `--no-record`, or set `MESHPROVISION_NO_AUTO_RECORD=1` in the environment
or in `.env`; `--record` turns it on for one run then. `--record` and `--yes` from older scripts are
still accepted; nothing is asked any more.

**`record NODE`** does the same later, offline, from the newest stored `ver` reply of NODE and a later
`ota` reply about an installed image: after `--no-record`, or when the database was busy. **`--dry-run`** prints the lines as
`would record: ...` and writes nothing. `--discard-extra-content` is that of the other commands that
[write the database](#content-mesh-does-not-keep). `--json` prints `id` (of the newest reply that counts), `node_id`,
`dry_run`, `stated` (what the replies state), `changed` (the columns that differ) and
`discarded_extra_content`. It says so when nothing proves that NODE sent the reply (`no_key`) or mesh
cannot read all of it (`partly_read`), and writes what it can read. What it cannot do is an error here, with the exit codes below.

An `ota` reply names no build. When it comes from a node whose row has none, or one without LoRaOTA,
STDERR has a `note:` that says so, and `mesh db learned --differs` lists the second. So does the
result of a transfer, which only such a node sends. Ask for `ver` to record the build.

**`show NODE`** prints the stored replies of a node, the oldest first: the id,
the text as it came (control characters escaped) and what mesh reads out of it
now, so a newer mesh may read more out of an old reply. `--json` prints
`node_id`, `replies` (each `id`, `command` (`null` for a reply `listen`
received), `stored_at`, `parts`: the raw text,
and `parsed`: `parser`, `fields`, `unparsed`) and `unusable`, the number of
damaged files left out. Without `--json`, the last lines say whether the database has what the replies
state about the firmware: `not in the database: ...` for each cell that `mesh dm record NODE` would
write. It writes nothing itself, and works without a database.

**`fixture ID --out FILE`** writes a copy to share, for example with a bug
report: a JSON file with `command`, `parser` and `parts`. Node ids become
`deadbe01` (the node that replied), `deadbe02` and so on, the same one
everywhere, also where the decimal number or the last four digits stand. Names
in the database, archived nodes included, become `N01`, `N02` and so on. So
does every word in a line with a node id, whether or not mesh knows the
format, except numbers, also with a unit (`14.3`, `2d`): a neighbour's name
goes, and so do words such as `snr`. Only the lines about a transfer that mesh knows
keep their words, but not those of a mode suffix. Text of 40 or more characters that looks
like a key (base64 or hex) becomes `[key]`. **Read the result before you share
it**: in a line without an id, a name the database does not have stays, as
does one of only digits; so may places, messages, and keys that are shorter or
split up. `FILE` is created owner-only; an existing one
is never replaced.

The replies are in `dm/replies/` in the [cache
directory](configuration.md#environment-variables), one owner-only file each:
the newest 50 of a node and 1000 in all. They stay under the id you gave;
`mesh db renumber` does not move them, and `mesh dm show OLD` still shows them.

| Exit code | When |
|---|---|
| `0` | Stored, shown or written, whether or not the format is known; `ask --dry-run`: allowed; `ask`, `seed`, `seed-stop` or `install` with `--transmit`: a reply came; `listen`: ran to its end, also without a reply |
| `1` | The result could not be written to STDERR or STDOUT |
| `2` | `FILE` cannot be read, or is empty or too long; no reply has that `ID`; `--out` exists or cannot be created; the cache directory is not safe to use; a usage error, such as `--record` or `--discard-extra-content` for another command than `ver`, or `--record` with `ask` without `--transmit`; `record`: no stored reply states what NODE runs, or its row was updated later; `ask` without exactly one of `--dry-run` and `--transmit`, or with `--transmit` on a system without file locks, before anything is read, or with a template that is not valid |
| `3` | The reply could not be stored (`listen` stops then; `ask` prints the reply first); `seed-status`: the notes cannot be read; `record`: the node is not in the database |
| `4` | `record`, `fixture`, `ask` or `listen`: the database is missing or cannot be read (`ask` and `listen`: when they start); `record`: it is locked or cannot be written |
| `5` | `record`: the node is archived; `seed` or `install` with `--transmit`: no terminal to confirm on; `ask`, `seed`, `seed-stop`, `install`: a rule refuses the command (the report is printed first), the gateway cannot be reached, the connection was lost or made again before or while the command was sent, or no reply came; `listen`: the gateway cannot be reached, is another node than `--gateway`, or the connection was down for a minute (what was received is stored) |
| `130` | `seed` or `install`: the name typed was not the one asked for; nothing was sent. `listen` and `--transmit`: stopped by Ctrl-C, SIGTERM or SIGHUP; what was received is stored |

### Listening for replies

```bash
mesh dm listen --gateway deadbe0a --host 192.0.2.10              # 10 minutes
mesh -v dm listen --gateway deadbe0a --host 192.0.2.10 --for 1h  # says why a packet is ignored
```

`mesh dm listen` connects to a node of yours, the gateway, and stores the
replies that other nodes send to it. **It sends nothing over the mesh**: to
the gateway itself go only the request for its configuration, a keepalive
every 5 minutes and the goodbye. (The gateway's own firmware goes on
acknowledging and relaying as always.) The command itself has to be sent by
other means.

| Option | Meaning |
|---|---|
| `--gateway` NODE | Required. The node to connect to, which the replies are sent to. When another node answers, the run stops with exit code `5`. |
| `--for` TIME | How long to listen: a whole number with `s`, `m` or `h`, at most `1h` (default `10m`). Counts from when the connection is up. |
| `--record` / `--no-record` | Whether a `ver` reply updates the node's row. On by default (see [What a reply changes in the database](#what-a-reply-changes-in-the-database)). |

The transport options are those of [`mesh provision`](#mesh-provision),
normally `--host` to a meshtasticd.

A packet is stored when it is a text message, PKI-encrypted, to the gateway,
from a node in the database (an archived one too), and received since the
command was started. Every other one is only counted, under the first of these reasons that
applies: not text (or not readable by the gateway), not PKI-encrypted, not to
the gateway, not from a database node, encrypted with another key than the recorded one,
without a receive time, received before listening began. A node without a recorded key is not
judged by its key. With `mesh -v`, a line on STDERR names the sender and the
reason of each; its text is never printed. After connecting, the gateway may
replay the positions and telemetry it holds, so many packets that are not text
are normal.

Messages of one node are stored as one reply until it has been quiet for 20 s,
or listening ends. mesh does not know what was asked, so the reply's `command`
is `null` (`show` prints `(unsolicited)`), and a format counts as known only
when every line of the reply fits it. Two replies within 20 s become one, which
is then not read; ask one thing at a time. The other way round, the pages of one
long reply that come more than 20 s apart over a slow or long path are stored
as several replies; nothing is lost. The [result a node sends by itself](#sending-a-firmware-image-to-a-neighbour) when a transfer
has ended is recognised, shown and written to the transfer's note. A person's message is stored too: `listen` stores
any private text from a database node, as a reply of unknown format if it is
none. The store keeps the newest 50 of a node, so a person who writes a lot
there pushes out its older replies, those stored with `import` included. Each stored reply gets a line on STDERR with the
node, the parser that knew it, the time and its id, and the run ends with a
summary. What a `ver` reply states [updates the node's row](#what-a-reply-changes-in-the-database).
The database is locked for that one save only, not while mesh listens, and one that is busy or
broken does not end the run.

**Before you use it:**

- The receive time is by the gateway's clock. If that is behind this
  computer's, new replies are ignored as received before listening began (`-v`
  shows by how much); if it is ahead, old ones may be stored.
- What the gateway delivers to mesh it does not deliver again: messages that
  waited in it for the phone app, also ones mesh ignores, will not appear
  there. That is so for every `mesh` command that connects. (Read in the
  source of firmware 2.8.4.)
- In that source a node serves one TCP client at a time and disconnects the
  previous one. So connecting may cut off another program (the phone app over
  the network, a monitor), and that one's reconnecting may cut off mesh. The
  library then reconnects by itself, and the two may take turns; replies can be
  lost meanwhile. Do not run both. The summary warns when the connection was
  made again, and how often, also when the run ends with exit code `0`: "no
  reply" then does not mean that none came.
- Not tried on a real gateway yet: how a meshtasticd really behaves with
  several clients, whether it delivers waiting texts on connect, and whether a
  text reaches a client while another one is connected.

### Planning a command

```bash
mesh dm ask deadbe01 ver --gateway deadbe0a --dry-run
mesh dm ask deadbe01 directs --gateway deadbe0a --dry-run --json
```

`mesh dm ask` works out whether a command to NODE would be allowed, and what it
would cost the relays on the way. With **`--dry-run`** it stops there: it reads
the template (the plain one, not the fleet's), the database, NODE's local health
history and the airtime journal, opens no connection, sends nothing, and writes
nothing to the cache directory. With **`--transmit`** it applies the same rules
and then [sends the command](#sending-a-command). Exactly one of the two is
needed; otherwise it stops with exit code `2` before anything is read.

| Option | Meaning |
|---|---|
| `--gateway` NODE | Required. The database node whose radio sends the command. Checks that the asked node's recorded admin keys include its key. With `--transmit`, mesh connects to it, and refuses another one. |
| `--dry-run` | Estimate only; nothing is opened and nothing is sent. |
| `--transmit` | Send the command over the radio, once, and wait for the reply. |
| `--record` / `--no-record` | With `--transmit`, for `ver`: whether the reply updates NODE's row. On by default (see [Recording the reply](#recording-the-reply)). |
| `--yes`, `-y` | No effect; accepted for older scripts. |
| `--discard-extra-content` | Save what the reply states even though the database holds content mesh does not keep (see [Content mesh does not keep](#content-mesh-does-not-keep)). |
| `--json` | Emit JSON instead of text. |

The transport options, used with `--transmit` only, are those of
[`mesh provision`](#mesh-provision), normally `--host` to a meshtasticd.

**The cost.** The model, its limits and the reasons are those of
[`mesh remote`](#mesh-remote): an estimate, not a measurement. A command is one
request of at most 54 B, and the answer is charged as the largest one really
captured, with 48 B a packet for everything but the text:

| Command | Packets charged | Text charged for each | Packets assumed at most |
|---|---|---|---|
| `ver` | 1 | 176 B | 1 |
| `help` | 1 | 109 B | 1 |
| `ota` | 1 | 118 B | 1 |
| `directs` | 3 | 151 B | 3 |
| `seed` | 1 | 207 B | 1 |
| `seed-stop` | 1 | 207 B | 1 |
| `install` | 1 | 61 B | 1 |

They come from `*-tiny-router*` builds of two versions, `2.8.4.2612262108` and
`2.8.4.2612281054`. The answers to `!seed` and `!seed stop` are shorter than charged, but
the result of a transfer may come right after one, so those are charged as the longest text a
packet holds. `install` is charged as the longest answer in the fork's source.
`directs` answers in pages, as many as the node's direct neighbours need: two
came for eight neighbours, the first with six. The node decides how many, and
the relays pay for each, so three are always charged, also when fewer come: a
charge is made before sending and never lowered. That three are enough is an
assumption: a node with more than about 18 neighbours would send more. Then
`--transmit` adds a second charge once the wait is over, and says so: for the
pages the node states, whether or not they came, but at most 3 more, so 6 in all.
A node that states hundreds must not use up the hour for all others; if it
really sends more than six, the relays paid more than the journal says. The second
charge may bring the hour over the 36 s, and holds back later commands. If it
cannot be written, that is a warning and the reply is kept.
The longest text captured is not the longest possible: a node both sending and
receiving an image may answer `ota` with more. The report also shows
the cost of the largest answer assumed, the last column in packets of 255 B. On `LONG_FAST` a `ver` costs each relay
2.55 s. The deadline shown is for the first packet of the answer.

**One budget.** All commands of a rolling hour, to any node and through any
gateway, share one budget of 36 s for each relay, because they share the relays.
What `--transmit` sent is kept in the airtime journal, `dm/airtime.json` in the
cache directory; without one, nothing counts as spent, so deleting it also
forgets what was spent. A command you send from the phone app is
not counted. A journal that is there but cannot be read refuses the command,
as what was spent is then unknown. An entry dated in the future (the clock was
set back) counts until an hour after its date, and the refusal says so. In both
cases you can delete the file once an hour has passed since the last command.

**Refusals.** Exit code 5, with the report still printed, all at once:

| Code | When |
|---|---|
| `not_in_database` | NODE is not in the database. |
| `archived` | NODE is archived. |
| `not_template_managed` | NODE's `management` is `observed`. |
| `not_a_fork_build` | NODE's recorded firmware version is not one of the nightly fork (`X.Y.Z.` and ten digits), or none is recorded. Upstream firmware would show the command to a person as a message. If it does run the fork, record that first, with `mesh dm import NODE ver FILE --record` or `mesh adopt`. |
| `no_lora_ota` | `ota`, `seed` and `install`: NODE's recorded build has no LoRaOTA, or no build is recorded. |
| `target_key_unknown` | The database records no public key for NODE. The command is encrypted to it; `mesh adopt` or `mesh provision` records it. |
| `target_is_node` | `seed`: TARGET is NODE. |
| `target_not_in_database` | `seed`: TARGET is not in the database, or is archived. |
| `target_no_lora_ota` | `seed`: TARGET's recorded build is not a `*-tiny-router*` one, or none is recorded. |
| `build_mismatch` | `seed`: the recorded builds of NODE and TARGET differ. An image fits one build only. |
| `same_version` | `seed`: both nodes run the same recorded version, so mesh takes it that there is nothing to send. It cannot see whether NODE holds a newer image than it runs, and refuses then too. |
| `seed_active` | `seed`: a transfer started earlier is not known to be over, from this node or another, or the notes cannot be read. |
| `no_fresh_ota_reply` | `install`: no answer of NODE to `!ota` is stored, the newest one is over 60 minutes old, from before the last install mesh sent to NODE or before NODE answered `NOT READY` or `ALREADY installed` to one, or dated in the future (the refusal names the file to delete), or another one came after you confirmed. |
| `not_ready_to_install` | `install`: NODE's newest stored `!ota` answer does not say `ready` with every part there (`277/277`), or mesh cannot read it, or a later stored `!ver` answer names another state, such as `installed`. |
| `install_recent` | `install`: NODE was asked to install under 10 minutes ago, or the notes of that cannot be read. |
| `region_not_modelled` | The template's region is not `EU_868`. |
| `preset_not_modelled` | The template runs no modem preset, or one the model lacks. |
| `override_duty_cycle` | The template sets `lora.override_duty_cycle: true`. |
| `gateway_is_destination` | `--gateway` names NODE. |
| `gateway_not_in_database` | The gateway is not an active database node. |
| `gateway_key_unknown` | The database records no public key for the gateway. |
| `gateway_not_authorized` | NODE's recorded admin keys do not include the gateway's key. |
| `destination_busy` | NODE reported transmitting above 5 % of its last hour, within the last day. Not for `seed-stop`. |
| `over_polite_share` | The command alone costs one relay more than 36 s (`directs` on `LONG_SLOW`). Not for `seed-stop`. |
| `budget_spent` | With the commands of the last hour it would (not for `seed-stop`), or the journal cannot be read. |
| `too_soon` | The last command to NODE was under 60 s ago. |

**Notes.** These never change the exit code:

| Code | When |
|---|---|
| `path_unknown` | Whenever there is an estimate: the link counts shown, and that more than the path may pay. |
| `gateway_assumed` | The gateway's firmware version does not parse; 5 transmissions are assumed. |
| `admin_key_fallback` | NODE runs a version below 2.8: it answers only once it has heard the gateway's node info. |
| `two_frequency_slots` | `LONG_MODERATE` or `LONG_SLOW`: the gateway reaches NODE only on its own frequency slot. |
| `busy_unknown` | No air-utilization reading for NODE from the last day (`mesh health` refreshes it). |
| `answer_not_seen` | NODE's build is not a `*-tiny-router*` one, or not recorded: no other was seen to answer yet. |
| `page_count_unknown` | `directs`: how many pages will come is not known. |
| `image_older` | `seed` and `install`: the image is older than what the node that gets it runs now, so this is a downgrade, or may be one when the node holds a newer image as installed. Both versions are shown, with where mesh has them from and how old that is. A warning, also before the question of `--transmit`. See [An older image](#an-older-image). |
| `image_same` | `seed` and `install`: the image is the version that node runs already, or may run by an image it holds as installed, so there is nothing to gain. |
| `image_age_unknown` | `seed` and `install`: the two versions cannot be compared. Says which one is missing, and how to get it. |
| `seed_airtime` | `seed`, always: what the transfer costs beyond the command, and how to end it. |
| `target_not_listed` | `seed`: NODE's newest stored answer to `directs` is at most 24 h old, has all its neighbours, and TARGET is not one of them. NODE refuses such a TARGET (`NOT DIRECT`). The list can be out of date, so mesh only warns, also before the question of `--transmit`, and names the command that gets a new one. Without such an answer it says nothing. |
| `target_is_gateway` | `seed`: TARGET is the gateway itself. Allowed, but it is busy receiving while it serves mesh. |
| `install_reboots` | `install`, when a complete copy waits: its version, and what installing it does and risks. |
| `largest_replies_over_share` | It fits, but would not with the largest answer assumed. |
| `worst_case_over_share` | It fits, but would not at contention window 8 on every link. |

**JSON.** `--json` prints `dry_run` (`false` with `--transmit`, which adds [more
keys](#sending-a-command)), `sent` (`false` in a dry run),
`node`, `command`, `verdict` (`allowed` or `refused`; `allowed` means only that
the offline rules pass), `refusals` and `notes` (lists of `{code, message}`),
`firmware` (`recorded`, `build_env`), `gateway` (`node`, `authorization`,
`unanswered_attempts`), `destination_air_util_tx` (`percent`, `age_seconds`, or
`null`), `requests` (one: `text`, `request_bytes`, `reply_bytes`: a size for
each packet charged, `max_reply_packets`) and `estimate`: `null` when the region
or preset is outside the model, else `region`, `preset`, `slot_ms`,
`cad_symbols`, `timings` (`links`, `deadline_typical`, `deadline_worst_case`),
`ledger` and `ledger_worst_case` (with the keys `mesh remote` lists) and
`spent_seconds`, what the journal charges one relay for the last hour, `null`
when it cannot be read.

### Sending a command

```bash
mesh dm ask deadbe01 ver --gateway deadbe0a --host 192.0.2.10 --transmit
mesh dm ask deadbe01 help --gateway deadbe0a --host 192.0.2.10 --transmit --json
```

**This puts real packets on a radio channel you share with others.** The command
goes out from the gateway's radio, relays repeat it, and so does the reply. Try
`--dry-run` first, and use it on your own nodes.

What happens, in this order:

1. Every refusal of [Planning a command](#planning-a-command) applies first.
   When one does, nothing is opened.
2. mesh connects to the gateway and compares it with the database. A mismatch
   only refuses the command: it changes no database row, contact or key. The
   plan is made again with the gateway's own region, preset and hop limit in
   place of the template's.
3. The estimated relay cost is written to the airtime journal. It is never taken
   back, also when no reply comes or you stop the run. When it cannot be
   written, nothing is sent. Nor is anything sent when the connection was lost or
   made again since step 2, because another node may answer then: exit code `5`,
   and STDERR says whether the command was charged already.
4. The gateway gets one text message, exactly `!ver`, `!help`, `!ota` or
   `!directs`, to be encrypted
   to NODE's recorded key, with the gateway's own hop limit. **mesh never sends it
   a second time.** The gateway's firmware repeats a message nobody acknowledged
   by itself, which the estimate includes.
5. mesh waits for the reply: at most the longest deadline of the estimate, and
   once a part has come, until NODE has been quiet for 8 s. A `directs` reply
   says how many pages it has: mesh stops as soon as all are there, and while one
   is missing it waits until no new page has come for 20 s, but ends at most 60 s
   past the deadline, however many pages the node announces. Then it stores the reply, for `mesh dm show`, disconnects, and
   prints it. A `ver` reply then [updates NODE's row](#recording-the-reply).

These refusals come after connecting, in addition to the ones above. Exit code
`5`, nothing sent and nothing charged:

| Code | When |
|---|---|
| `wrong_gateway` | The connected node is not `--gateway`. |
| `gateway_key_mismatch` | The gateway's public key is not the recorded one, or it reports none. |
| `target_unknown_to_gateway` | NODE is not in the gateway's node list. |
| `target_key_mismatch` | The gateway holds another public key for NODE than the recorded one, or none. |
| `gateway_queue_full` | The gateway has no room for another packet to send. |
| `journal_not_written` | The airtime journal cannot be written or locked. |

**What counts as the reply:** text messages from NODE to the gateway,
PKI-encrypted, whose key is the recorded one, that came after the command. The
receive time is by the gateway's clock and may be up to 2 s before the
command's; if that clock is further behind, a real reply is ignored. A message
the gateway delivers a second time, with the same packet id, counts once, and so
does a page of `directs` that comes again word for word. Texts
from NODE that do not count are reported with their number and the reason. A person at
NODE who writes to the gateway meanwhile is taken for the reply too. The text is
kept as it came and printed with control characters escaped; the formats belong
to the fork, may change with any build, and one mesh does not know is no error.

**JSON.** The keys of a dry run, with `dry_run` `false`, and:

| Key | Value |
|---|---|
| `sent` | Whether the command was handed to the connection to the gateway. |
| `outcome` | `reply`; `no_reply`; `nak`: no reply, and the mesh reported an error; `not_sent`: refused. |
| `nak` | The name of that error, such as `PKI_FAILED` or `MAX_RETRANSMIT` (no acknowledgement), else `null`. It can be set with a reply too. Only the gateway's own errors, except `MAX_RETRANSMIT`, end the wait early. |
| `reply_id` | The id of the stored reply, or `null`. |
| `parts` | The raw text of each message. |
| `missing_pages` | For `directs`, the numbers of the pages that did not come, `[]` when all did; `null` when the reply is not one with pages. |
| `parsed` | As in `mesh dm show`, or `null` without a reply. |
| `recorded` | The facts a `ver` reply states, when NODE's row has them now, else `null`. |
| `changed` | The columns that changed. |
| `not_recorded` | Why a `ver` reply was not recorded (see [the reasons](#what-a-reply-changes-in-the-database)), else `null`. |
| `discarded_extra_content` | What `--discard-extra-content` let the save delete (`places`, `backup`), or `null`. |

Exit code `0` when a reply came, whether or not mesh knows its format, and also
when pages of it are missing: STDERR names them, and what came is stored. `5` when
the command was refused or no reply came. When the connection is lost before or
while the command is sent, or on Ctrl-C, there is no document; STDERR says whether
the command was charged, and whether it was sent or may have been. If the reply
cannot be stored, it is printed all the same, with exit code `3`.

#### Recording the reply

A `ver` reply updates NODE's row as described under [What a reply changes in the
database](#what-a-reply-changes-in-the-database). Only a reply that counts (from NODE, under its
recorded key) is used. The database is locked only once the reply is there. If another `mesh` command
holds it just then, or it cannot be saved, the reply is printed and stored all the same, the exit code
is that of the reply, and STDERR says `not recorded (database busy); run mesh dm record NODE`. Do not
ask again: that command needs no radio.

`--record` without `--transmit` or for another command is a usage error (exit code `2`).

**Before you use it:**

- A node serves one TCP client at a time, so connecting may disconnect the phone
  app or a monitor from the gateway, and that one's reconnecting may take the
  reply. See [Listening for replies](#listening-for-replies), also for messages
  that waited for the phone app.
- "Sent", and `sent` in the JSON, only mean that mesh handed the command to its
  connection. If that broke at the same moment, the gateway never got it. The
  warning that the connection "was made again meanwhile" is the sign of that, or
  of a reply that went to another program. The command stays charged.
- It needs file locks (POSIX `fcntl`), so that two runs cannot both send what the
  journal allows once. On a system without them, such as Windows, `--transmit`
  stops with exit code `2`; `--dry-run` works.
- "No reply" does not mean that NODE did nothing: the command, or only its
  answer, may have been lost. The recorded admin keys may also be out of date;
  a node ignores a sender it does not know as an admin.
- `ver`, `ota` and `directs` were sent and answered through a real gateway over
  TCP, to a direct neighbour; `help` was only tested against a stand-in. That the gateway's firmware
  refuses to send, and does not fall back to the channel's encryption, when it
  cannot encrypt to the recorded key was read in the source of firmware 2.8.4,
  not tried; the fork may differ.

### Sending a firmware image to a neighbour

```bash
mesh dm seed deadbe01 deadbe02 --gateway deadbe0a --dry-run                      # is it allowed?
mesh dm seed deadbe01 deadbe02 --gateway deadbe0a --host 192.0.2.10 --transmit   # asks, then sends
mesh dm seed-status                                                              # what mesh noted
mesh dm seed-stop deadbe01 --gateway deadbe0a --host 192.0.2.10 --transmit       # end it
```

> **Warning: this occupies a shared radio channel for hours to days.** After
> `!seed` the node NODE transmits 2 % of the time, 72 s in every hour, until
> TARGET has the whole image or somebody stops it. That is twice what mesh
> allows its own commands (36 s per hour). It goes on when mesh has ended and
> your computer is off. Use it between two nodes of your own, one transfer at a
> time, and stop it when you no longer need it.

`mesh dm seed NODE TARGET` makes NODE, on a build of the nightly fork with
LoRaOTA (`*-tiny-router*`), send the image it holds to TARGET over LoRa. That is
usually the one it runs, but may be a newer one it received and did not install;
its `!ota` answer names the version. mesh
sends one private message, `!seed !deadbe02`; `mesh dm seed-stop NODE` sends
`!seed stop`. The two nodes do the rest. **Nothing is installed**: TARGET only
keeps the image, until you [install it](#installing-a-received-image).

This is a narrow exception to two rules of mesh. The airtime policy: the
transfer's own airtime is not in the airtime journal and does not count
against the 36 s; only the command and its answer do. And that a remote node's
firmware is updated on a site visit: that stays true of the firmware's own
remote administration (`AdminMessage`), which mesh does not use for it.

**What you need, which mesh cannot check:**

- TARGET must be a **direct neighbour** of NODE, without a relay between them.
  `mesh dm ask NODE directs` lists NODE's.
- NODE needs an image it can send on: its `!ota` answer ends the first line in
  `seed`. A node gets one by receiving it over LoRa, or by being flashed once
  with a *seed package* signed with an admin key. mesh never flashes; see
  [`mesh ota`](#mesh-ota) to check a package first.
- TARGET accepts the image only when one of its admin keys signed it.
- **Seeed SenseCAP Solar nodes:** the seed package is made to be flashed over
  Bluetooth (DFU), but Seeed advises against Bluetooth updates on that
  board. So to *start* from such a node, somebody has to put the package on it
  once, at their own risk. A user reports that this works over Bluetooth with the
  nRF DFU app, while the update built into the Meshtastic app fails on
  these nodes. That is one report, not a guarantee, and it does not take back
  Seeed's advice; whether it works over USB was not tried.
  Such a node can receive an image without it. A package is for one build, so a
  node of another board cannot stand in.

**The question.** With `--transmit`, once no rule refuses the command and before
anything is opened, mesh states the cost and asks you to type TARGET's short
name exactly, capitals included. When it has none, when the name has characters one
cannot see or type, or when NODE has the same name, it asks for the id with its
`!`. Any other answer, and Ctrl-D, stops with exit code `130`. STDIN and STDERR
must both be a terminal: otherwise the exit code is `5`, also with `--interactive`.
There is no `--yes`, and no option, variable or pipe answers. `seed-stop` asks
nothing.

**Rules.** Those of [Planning a command](#planning-a-command), and for `seed`
also the ones there that name TARGET. The options are `--gateway`, `--dry-run`,
`--transmit`, `--json` and the transport options, as for `ask`, and the command
is charged and sent [the same way](#sending-a-command): once, after the same
checks of the gateway. TARGET may be an observed node. A hub (`*-ota-hub`) is refused as
TARGET, as it cannot be updated this way, and as NODE for a node of another
build: use the hub's own page or the phone app.

**An older image** than what TARGET runs now is warned of: see [below](#an-older-image).

**The answer.** mesh stores and prints whatever comes. `result` in `--json` says what it means:

| NODE answers | `result` | What mesh does |
|---|---|---|
| `OK seeding !deadbe02 at 2% airtime; result follows. !ota shows progress` | `ok` | Marks the note as confirmed. |
| `ALREADY seeding !deadbe02` | `already` | The same transfer runs already. No error: the note is written, or renewed, and marked as confirmed. Its result goes to the node that started it, if that was done with `!seed`: ask for `ota` to see how it ends. |
| `NO IMAGE to seed (needs a ready or installed one, see !ota)` | `no_image` | Takes the note back. |
| `BUSY (another transfer or seed running, see !ota)` | `busy` | Keeps the note: NODE sends, receives, checks or installs another image, so mesh starts no transfer before an `!ota` answer of NODE shows that none runs. |
| `NOT DIRECT !deadbe02 (see !directs)` | `not_direct` | Takes the note back. TARGET must be a direct neighbour of NODE: ask NODE for `directs`. |
| `BAD ID !deadbe02` | `bad_id` | Takes the note back. |
| `NO PACKAGE #2 (see !ota for #n, or a unique sha8 prefix)` | `no_image` | Takes the note back. Only a hub answers so. |
| `LoRaOTA not running`, `LoRaOTA not supported on this build` (also to `seed-stop`) | `not_supported` | `seed`: takes the note back. `seed-stop`: removes the note. NODE sends no image. |
| `OK seed stopped` (`seed-stop`) | `ok` | Removes the note. |
| `NO seed running` (`seed-stop`) | `none_running` | Removes the note. |
| anything else, or an answer that names another TARGET | `unknown` | Says that it does not know what that means; the note stays. |

An `OK` answer may have flags before `at 2% airtime`, and another share; it is read as `ok` too.

Without an answer `result` is `null`. When the gateway itself
reports that it did not send the command, mesh says that. `--json` has the keys
of [`ask --transmit`](#sending-a-command) besides, and `seed_target` (for `seed`). The exit
code is `0` for any answer, so a script has to read `result`.

**The result.** "result follows" is a private message that NODE sends by itself to the gateway
once the transfer has ended: `OTA seed !deadbe02 verified 277/277`, with the state and the
parts TARGET confirmed. After `seed-stop` none comes. It is not repeated when nobody
listens: run `mesh dm listen` about then, or ask `!ota`, which shows the last state too. You can also paste
it from the phone app into `mesh dm import NODE seed -`. The states:

| State | Meaning |
|---|---|
| `idle`, `starting`, `sending` | Not over. |
| `sent` | All parts were sent. In a result: TARGET did not confirm the whole image. |
| `verified` | TARGET has the whole image and checked it. |
| `failed`, `aborted`, `timeout`, `refused`, `no-image`, `stopped`, `busy` | Over, without the whole image at TARGET. |

**The note.** `seed` writes who sends to whom, and NODE's recorded version, to `dm/seeds.json` in the cache
directory before the command goes out. While the note stands, every other
`seed` is refused (`seed_active`), from whichever node. It ends when a later
stored `!ota` answer of NODE names a state for TARGET in which it is over, and that version;
when NODE's result is stored; or when `seed-stop` is answered with `OK seed stopped`, `NO seed
running` or that NODE has no LoRa updates. The note of a NODE that was busy ends with the first later `!ota`
answer that shows no transfer. An answer that names another version may
show the line of an earlier transfer, so it ends nothing: if NODE holds another
version than the database records, only `seed-stop` clears the note. The end is
written to the note, so it stays known when mesh deletes old replies. When the command was certainly not sent, or NODE declined it for another reason than `busy`, the note is taken back;
when nobody can tell, it stays. If it can no longer be cleared, because the
node is gone or answers in another form, delete the file.

`mesh dm seed-status` prints each note with its time (UTC), whether the node
confirmed it, whether and in which state it ended, and the last stored
`!ota` answer of the sender, marked when it is from before the transfer. It is offline and shows only what mesh noted:
nothing of a transfer started from the phone app, nor what a node does now. When that answer
says that the transfer sends at another share of airtime than the usual 2 %, a line says so.
Another gives the time left, as in [`mesh dm progress`](#following-a-transfer).
`--json` prints `seeds`, each with `node_id`, `target_id`, `asked_at`, `version`, `confirmed`,
`finished_at`, `state` (in which it ended), `last_ota` (an entry as in `mesh dm show`) and
`estimate` (as in `mesh dm progress`), the last four or `null`. A
file that cannot be read is an error, exit code `3`.

The hour's 36 s do not hold `seed-stop` back, since it ends far more airtime than
it costs, and neither does a busy NODE (`destination_busy`), though a very busy
one may drop its answer. It is charged like any command, so it can hold back the ones after it.
The 60 s after the last command to NODE apply. If you cannot wait, send `!seed
stop` from the phone app; the note then stays until `seed-stop` is answered. A
journal that cannot be read refuses it too, as it could not be charged.

The answers `OK seeding`, `ALREADY seeding`, `OK seed stopped` and `NO seed running` came from a
real node; the others were read in the fork's source. `mesh dm seed` itself was not tried on a
real node yet, and `seed-stop` only on one that sent nothing.

### An older image

`mesh dm seed` compares the image NODE holds with what TARGET runs now, and warns when the image
is older:

```text
warning: this is a downgrade: the image !deadbe01 holds is 2.8.4.2612262108 (its answer to !ota, 3 h ago), older than what !deadbe02 runs now, 2.8.4.2612281054 (the database, updated 2 d ago).
```

The same sentence is in the plan of `--dry-run` (`image_older`) and in the hint after it. It is a
warning, not a refusal: you may want to go back. With `--transmit` it comes before the question,
and TARGET's name still has to be typed. The versions come from what is stored; no node is asked:

- **The image**: NODE's newest stored answer to `ota` (or to `ver`, when a later one names the
  image). Without one mesh takes it to be what NODE runs, and says so.
  An answer whose line does not end in `seed` names no image that NODE can send.
- **What TARGET runs**: TARGET's row, or its own answer to `ver` if that is newer than the row's
  `last_updated_ts` and than a version mesh recorded by itself since, as in [`mesh
  next`](#mesh-next). `installed` in a later answer to `ota` counts
  too when something shows that the image was installed after the other version was seen, as for
  [recording](#mesh-dm): it tells the state of the image, which can stay when a node is updated in
  another way. Otherwise mesh goes by the other version and says that the sources disagree. If the image
  sent is older than that `installed` one, the warning says `this may be a downgrade`.

So look at the ages: an old answer may no longer be true. Two builds of the nightly fork are
compared by the time at the end of the version, any others by the first three numbers. When a
version is missing or that does not tell, mesh says so and how to get it. For TARGET that is `mesh dm import TARGET ver FILE`, from an
answer you got in the phone app, or `mesh adopt`: `mesh dm ask` is refused while no fork version
is recorded. When both are the same it says that there
is nothing to gain.

### Following a transfer

```bash
mesh dm progress deadbe01          # the node that sends, or the one that receives
mesh dm progress deadbe01 --json
```

`mesh dm progress NODE` is offline: it reads the stored answers and the notes of `seed`, asks no
node and changes nothing. It shows

- what NODE last said to `!ota`: the image it holds or receives, and the one it sends, each with
  its state, the parts so far and the share in percent, rounded down;
- a line when it sends at another share of airtime than the usual 2 %;
- the time left, or why there is no estimate and how to get one;
- for a transfer started with `mesh dm seed`, both ends: the parts the receiver confirmed, as the
  sender counts them, and the parts stored on the receiver. Each comes from that node's own
  answer, so they can be of different times. The age stands beside each.

A transfer started from the phone app has no note: then only NODE's own side is shown. The
[recipe](cookbook.md#3-watching-a-transfer) has the output.

**The estimate** needs two answers of the same node to `ota`, 10 minutes or more apart, with at
least 5 new parts between them; until then it says that it is not enough yet. It is the parts
gained between the first and the newest answer that count, divided by the time between them, so:

- It counts from the newest answer, whose age it states. What happened since, mesh does not know.
- Answers from before the transfer was noted, before a stop, before the count went down, about
  another image, receiver or number of parts, or from when the node sent at another share of
  airtime do not count. When some were left out, it says so.
- `starting` and a count of 0 are no base for a rate. A receiver keeps its parts between two
  transfers, and the sender only learns how many while it starts, so that jump is no speed.
- When two answers are more than 6 h apart it says so: a pause, or a stop and a new start from
  the phone app at the same share of airtime, would not show between them.
- Without a new part for 30 minutes or more before the newest answer it gives no time and says
  that the transfer may have stalled. A slower transfer gets longer: at a share of airtime under
  2 % that much more (2 h at 0.5 %), and at least three times what a part took before. After less
  than that it says that it cannot tell.
- The time of an answer is when mesh stored it. For one pasted with `mesh dm import` that is
  later than the node sent it, so import it at once.
- An answer dated more than 5 minutes in the future does not count, and a warning tells how many.
  The clock was wrong when it was stored.
- `mesh dm seed` answered with `ALREADY` renews the note, so the estimate starts anew.

**When to ask again.** It suggests about a tenth of the whole transfer, or what is left if that is
shorter, but at least 15 minutes and at most 6 h, and an hour while no rate is known (longer at a share of airtime under 2 %). Every
question costs airtime. mesh refuses one within 60 s of the last command to the same node.

**JSON.** `--json` prints `node_id`, `holds`, `sends`, `transfer`, `newest_unread` (whether the
newest answer to `!ota` is of a form mesh cannot read), `unusable` (damaged files left out) and `future_dated` (replies of the nodes
shown, left out for their date).

| Key | Holds |
|---|---|
| `holds` | `null` without an answer, else `stored_at`, `age_seconds`, `state`, `version`, `done`, `total`, `percent`, `estimate` |
| `sends` | The same with `target_id` and `airtime_percent` (`null` when the node names none); `null` when it last named no transfer |
| `transfer` | `null` without a note, else `node_id`, `target_id`, `asked_at`, `finished_at`, `state` (in which it ended), `sender` (as `sends`), `receiver` (as `holds`), each `null` when nothing was stored since, and `receiver_holds_other_image` |
| `estimate` | `basis`, `samples` (the answers it rests on), `parts_per_hour`, `seconds_left` (from the newest answer on), `ask_again_seconds` (the same), `span_seconds`, `widest_gap_seconds`, `still_seconds` (without a new part), `new_parts` (gained between the first and the newest), `cut_off_by` (`restart`, `other_image`, `other_airtime` or `null`) |

`basis` is `rate`, or why there is none: `one_sample`, `no_count` (the newest answer
has none to go by), `too_close`, `too_few_parts`, `no_progress`, `stalled`, `all_parts` (the check
follows) or `not_running`.

The exit code is `0`, also when nothing is known. Notes that cannot be read are a warning here.

### Installing a received image

```bash
mesh dm ask deadbe02 ota --gateway deadbe0a --host 192.0.2.10 --transmit   # does it say ready?
mesh dm install deadbe02 --gateway deadbe0a --dry-run                      # is it allowed?
mesh dm install deadbe02 --gateway deadbe0a --host 192.0.2.10 --transmit   # asks, then sends
mesh dm ask deadbe02 ver --gateway deadbe0a --host 192.0.2.10 --transmit   # a minute later
```

> **Warning: this replaces the firmware of a node and reboots it.** NODE cannot
> be reached for about a minute. If the install fails, it may stay silent until
> somebody goes there with a USB cable. Do it first with a node on your desk.

`mesh dm install NODE` sends one private message, `!install`, to a node on a build
of the nightly fork with LoRaOTA. The node then installs the image it received
over LoRa (see [above](#sending-a-firmware-image-to-a-neighbour)).

**A narrow exception.** "Firmware updates are a site visit" is a rule of mesh
and stays true of the firmware's own remote administration (`AdminMessage`), which
mesh never uses for it. Only this command departs from it: for an image the node
checked and holds complete, by its own word, and for one node at a time that a
person names.

**What it needs.** NODE's answer to `!ota`, stored in the last 60 minutes by `ask`,
`listen` or `import`. The newest one counts. It must say `ready`, with every part
there (`OTA ready ... 277/277`). `installed` means that nothing waits. An answer
from before the last `mesh dm install` on NODE does not count, since that may have used the
image up, nor does one that a later `!ver` answer contradicts. When it is
missing, old or says something else, the command is refused, and the refusal names the
`mesh dm ask` that gets a new one. mesh cannot tell how old a pasted answer is, so do
not `import` an old one for this. The other rules are those of [Planning a
command](#planning-a-command), 60 s after the last command to NODE included, so wait
a minute after asking.

**An older image.** When the image that waits is older than what NODE runs now, mesh warns that
this is a downgrade, in `--dry-run` and before the question. What runs is what NODE's row says, or
its newest answer to `ver` if that is newer. It is a warning, as [for `seed`](#an-older-image), not
a refusal. `mesh next` does not name such an install.

**The question.** With `--transmit`, once no rule refuses the command and before
anything is opened or charged, mesh shows that answer in full with its age, says
what the install does, and asks you to type NODE's short name exactly, capitals included. When
that cannot be typed, or the gateway has the same name, it asks for the id with
its `!`. Any other answer, and Ctrl-D, stops with exit code `130`. STDIN and STDERR must both be
a terminal: otherwise the exit code is `5`, also with `--interactive`. There is no `--yes`,
and no option, variable or pipe answers. If another `!ota` answer is stored
before the command goes out, nothing is sent.

**Afterwards.** The command is charged and sent as [`ask`](#sending-a-command) does it:
once, after the same checks of the gateway. `--json` has the keys of `ask --transmit` and
`result`, by what NODE answers:

| NODE answers | `result` | What it means |
|---|---|---|
| `OK installing, rebooting in a few seconds` | `ok` | NODE has begun, no more than that. |
| `ALREADY installed (running this image)` | `already_installed` | Nothing to do. Ask for `ver` to record what it runs. |
| `NOT READY (image incomplete or unverified, see !ota)` | `not_ready` | Nothing is installed. Ask for `ota`. |
| `BUSY (transfer or seed running, see !ota)` | `busy` | Nothing is installed. |
| `LoRaOTA not running`, `LoRaOTA not supported on this build`, `NOT HERE: a LoRaOTA hub only stores packages for other boards` | `not_supported` | Nothing is installed, and NODE cannot do it by itself. |
| anything else | `unknown` | mesh says that it does not know what that means. |

Without an answer it is `null`. The exit code is `0` for any answer, so a script has to read
`result`. **mesh does not connect again and does not check the result.** After `OK
installing`, wait about a minute, then ask for `ver`: the answer names the version that runs,
and mesh writes it to the database, which `install` itself never changes.

**The note.** mesh notes when it asked in `dm/installs.json` in the cache directory, before the
command goes out, and refuses another install on NODE for 10 minutes
(`install_recent`), also when no answer came. The note is taken back when the
command was certainly not sent or NODE declined it, and an earlier one comes back. An install sent from the phone app is not noted.

One node on a desk was updated by `!install` sent by hand: it answered in a second and was
back about 30 s later, with the same id and key. `mesh dm install` itself was not
tried on a real node yet.

## `mesh probe`

```bash
mesh probe deadbe01 --gateway deadbe0a --host 192.0.2.10
mesh probe deadbe01 --gateway deadbe0a --host 192.0.2.10 --transmit
mesh probe deadbe01 deadbe02 --gateway deadbe0a --host 192.0.2.10 --transmit
mesh probe --fleet town --gateway deadbe0a
```

Asks NODE over the radio who it is, where it is and how it does, through the node that is
connected (the gateway), and writes the answers to NODE's row in the database. NODE can be any
Meshtastic node in the database, also a friend's: these are the questions the phone app asks, not
admin commands, and none of NODE's settings is changed. With `--no-record` it only shows what differs.
The answer to `!ver` is stored in the cache too, as for `mesh dm ask`.

Without `--transmit` it is a dry run: it shows each request and what all of them cost, and
contacts nothing. With `--transmit` it sends them at once, without a question.

| Option | Meaning |
|---|---|
| `--gateway NODE_ID` | The node whose radio asks; it must be the one that is connected. Required, unless [`MESHPROVISION_GATEWAY`](configuration.md#environment-variables) names it |
| `--fleet NAME` | Ask the nodes of this [fleet](configuration.md#fleets-fleetsyaml) instead of named ones, see [Several nodes](#several-nodes). Repeatable |
| `--max-nodes N` | Refuse to ask more nodes than this at once. The default is 5 |
| `--dry-run` | Only show the plan. That is also what happens without `--transmit` |
| `--transmit` | Connect to the gateway and send the requests |
| `--no-position` | Do not ask for the position |
| `--no-telemetry` | Do not ask for the battery and radio metrics |
| `--trace` | Also ask for the route there and back |
| `--ver`, `--no-ver` | Ask, or do not ask, a nightly fork build for its version with `!ver`. Without either it is asked when the recorded build has LoRaOTA and [the rules for `mesh dm ask`](#planning-a-command) allow it. With `--ver` a rule against `!ver` refuses the probe of one node; of [several](#several-nodes), only the nodes that can answer it are asked for it |
| `--force-node-info` | Ask for node info also when NODE will probably not answer it, see [Node info once in 12 hours](#node-info-once-in-12-hours) |
| `--wait SECONDS` | How long to wait for each answer at most, 1 to 600. The default is the longest deadline of the estimate |
| `--record`, `--no-record` | Whether the answers go to the database. They do by default, also with `MESHPROVISION_NO_AUTO_RECORD=1`: that is for what mesh records by itself, and here you ask for it |
| `-y`, `--yes` | No effect: nothing is asked |
| `--json` | Emit JSON |

It takes the same connection options as `mesh provision`: `--port`, `--host`, `--ble-address`,
`--ble-scan`, `--interface`, `--timeout` (for connecting, not for the answers) and
`--ble-scan-timeout`. Without one of the first five, and with the gateway that
`MESHPROVISION_GATEWAY` names, it connects as `MESHPROVISION_GATEWAY_HOST`,
`MESHPROVISION_GATEWAY_PORT` or `MESHPROVISION_GATEWAY_BLE_ADDRESS` says. With these in your `.env`
file, `mesh probe deadbe01` is all you type. Only `mesh probe` reads them; `mesh next` goes by the first
to suggest a probe.

**What is sent.** At most one packet for each line, to NODE only, with the gateway's own hop limit.
mesh waits for one answer before it sends the next request and never sends one again; the gateway's
firmware repeats a packet nobody acknowledged by itself, which the estimate includes.

| Request | `kind` | Port | Encrypted with | What it carries |
|---|---|---|---|---|
| node info | `node_info` | `NODEINFO_APP` | the channel's key | The gateway's own node info (id, names, hardware, role, public key), as NODE stores what it gets |
| position | `position` | `POSITION_APP` | the channel's key | The time, not the gateway's position |
| telemetry | `telemetry` | `TELEMETRY_APP` | NODE's key | The gateway's own battery level, voltage, channel utilization, air utilization and uptime, as NODE stores what it gets |
| route | `trace` | `TRACEROUTE_APP` | the channel's key | Nothing; relays add themselves |
| version | `version` | `TEXT_MESSAGE_APP` | NODE's key | `!ver` |

The firmware never encrypts node info, position and route to one node's key, so whoever has the
channel's key can read those requests and answers. If the gateway does not know NODE's key,
telemetry goes out under the channel's key too, and `!ver` is not asked. If the gateway knows a key of
NODE and the database does not, the plan says the channel's key for telemetry, but the gateway's
firmware encrypts it to NODE by itself.

**The cost** counts as for `mesh dm ask`: all requests and answers together are written to the same
airtime journal before the first is sent, and stay there. [The same refusals](#planning-a-command)
apply, those [after connecting](#sending-a-command) included, with these differences:

- `not_a_fork_build`, `not_template_managed`, `gateway_not_authorized` and `target_key_unknown` are
  only about `!ver`. They refuse the probe of one node with `--ver`. Without it, or with several nodes,
  `!ver` is left out, with the note `version_left_out`, which gives the reason.
- `target_unknown_to_gateway` is about `!ver` too, and is treated the same way.
- `target_key_mismatch`: the gateway holds another key for NODE than the
  recorded one. Nothing is sent.
- `nothing_to_ask`: what you want of NODE is left out, so no request remains.
- The note `node_info_left_out` says why node info is not asked for, see [below](#node-info-once-in-12-hours).
- The note `key_not_checked` says that the database has no key of NODE, so nothing shows that an
  answer is its own.

### Several nodes

Name several nodes, or a fleet. mesh asks one after the other over one connection, 30 s apart, so that
the relays can send what they hold. A node named twice is asked once, and mesh says so. An answer that comes during the
pause still counts for the node before it.

Before anything is sent, all of them must be allowed. Nothing goes out when

- a node is not in the database (exit code `3`, with the closest one), or there are more than
  `--max-nodes` (exit code `2`);
- a rule refuses one of the nodes you named, such as an archived one, the gateway itself or one that
  got a command less than 60 s ago;
- all of them together, with the commands of the last hour, would cost a relay more than 36 s
  (`budget_spent`). mesh says how many of them fit now. By the estimate that is 4 nodes an hour on
  `LONG_FAST`, 15 on `MEDIUM_FAST` and 48 on `SHORT_FAST`. This is checked again with the settings
  of the connected gateway.

Of a fleet, archived nodes and the gateway are left out and named. So is any node with nothing left
to ask.

With `--ver`, `!ver` goes only to the nodes that can answer it. For each of the others, such as one that
is not template-managed or runs no fork build, a note names the node and the reason, and it is still
asked for the rest. A fork build without LoRaOTA is asked for it
too, though none was seen to answer yet. What is left out costs no airtime. The run is refused only when nothing is left to ask
any node. This also holds for a `--fleet` with one node.

Each node is checked and charged to the airtime journal just before it is asked. If the gateway
holds another key for one node, or the node got a command from
another run meanwhile, only that node is left out. If it has no key for a node, `!ver` is left out for
that node. A key conflict in an answer stops the requests to that node, and the
others are still asked. Anything else, such as a lost connection or a gateway that has used up its own airtime
(`DUTY_CYCLE_LIMIT`), ends the run; mesh says which nodes were not
asked, and they are not charged. If the connection is lost just after a node was charged, mesh says that its charge stays.

The answers are printed and written to the database at the end, in one save. A table then lists for
each node what it answered, whether `!ver` was left out, what was written and its exit code. After Ctrl-C the nodes that were
finished are recorded; those of the node that was being asked are only shown.

### Node info once in 12 hours

A node sends its node info to the same asker at most once in 12 h. mesh therefore keeps in the cache
directory (`learn/asked.json`) when each gateway asked each node, whether the node got the request,
whether it answered and which database took it. It keeps no key and nothing the node said. Until the
12 h are over, `mesh probe` leaves node info out, asks for the rest, and says so:

- `answered at 09:12 (recorded)`: the row has it already. `not recorded in this database` means that
  you used `--no-record`, another database, or that it could not be written.
- `asked 3 h ago, unanswered; the node may stay silent until 21:12`: the node showed that it
  got the request and sent no answer. Up to firmware 2.8.3 any request the node gets begins the 12 h
  again, from 2.8.4 only an answer, and that can be lost. A 2.8.4 node that was only silent because it had sent
  its node info to somebody else, or because the channel was busy, answers again sooner.

A request that nothing shows the node got does not count, so you can ask again. `--force-node-info` asks all the
same, for example after the node restarted, which makes it forget whom it answered. On firmware up to 2.8.3 a forced request that is not answered makes the node stay
silent for 12 h more. mesh does not count that: it goes by the last answer, so it may ask in vain once more.

### What the answers mean

**What counts as an answer:** a packet from NODE that names the request. Packets that name one but
come from another node, are of another kind, cannot be read or came before are ignored and counted.
An answer that comes late still counts while mesh waits for a later one.

| `outcome` | Meaning |
|---|---|
| `answered` | The answer came |
| `no_answer` | None came in time. That is not an error of NODE, see below |
| `refused` | An error came instead. From NODE, `NO_RESPONSE` means that it has nothing to share, such as no position. From the gateway, for example `RATE_LIMIT_EXCEEDED`, it means that it did not send the request |
| `other_key` | An answer came under, or names, another key than the recorded one. Its contents are not shown, and nothing more is sent |
| `not_sent` | The request was not sent; `reason` says why |

| `trust` | What shows that the answer is NODE's own |
|---|---|
| `key` | It was encrypted with the recorded key |
| `signed` | It has a signature that the gateway checked against the recorded key |
| `channel` | Only the channel's key, so anybody who has that could have sent it; or the database has no key of NODE |

`channel` is normal for node info, position and route. A route is never signed, and NODE signs the
other two only with firmware 2.8 and a signature policy other than Compatible, which is the default. The
gateway checks a signature against the key it holds itself, so `signed` is only said when it held the
recorded key before the first request.

**What is written to the database.** Once the gateway is disconnected, in one save:

| Column | From | With `trust` |
|---|---|---|
| `short_name`, `long_name`, `hw_model`, `role` | node info | any |
| `gps_lat`, `gps_lon`, `gps_alt` | position | any |
| `firmware_version`, `build_env`, `bootloader_version` | `!ver` | `key`, the only one it comes with |
| NODE's public key, only when the database has none | node info | any, if the gateway had the same key for NODE before the probe |

You ran the command to ask this one node, so its answers also replace what you typed by hand. Each
change is a line `recorded: ... old -> new (probe, time, proof)`, and `mesh db learned` keeps it. There
is no question and no preview of the changes: the dry run cannot know the answers. You can look first
with `--transmit --no-record`, but **node info is answered once**: a node sends it to the same asker
at most once in 12 h. So the next probe can bring position and telemetry again after minutes, but
names, hardware model and role only after 12 h. Type those you want into the database yourself, or run
without `--no-record` at once. The answers are not kept for later, except the one to `!ver`, which
`mesh dm record` writes. The same goes for answers that a busy database did not take. Never written: id, region, channel, PIN, admin keys, `management`,
`fleet`, `watch`, `notes`, `firmware_type` and `archived_at`. Battery and the other metrics have no
column. A coordinate that NODE rounds is stored as it came, the middle of the area, because its digits
show how large that is; the line says `within about 700 m`. `last_updated_ts` is set only together with an answer to `!ver`, as only that says what NODE runs.

**`channel` is weak proof.** Anybody with the channel's key could send such an answer while mesh waits
for it, and change the names, the role or the position in your row. `mesh provision` gives a
template-managed node its recorded names, so look at the `recorded:` lines, or use `--no-record` on a
channel you share with strangers.

Nothing at all is written, and `not_recorded` says why, when:

| `not_recorded` | Meaning |
|---|---|
| `turned_off` | `--no-record` |
| `wrong_key` | An answer came with another key than the recorded one; or the recorded key was changed while NODE was asked; or the database has no key of NODE, and its node info names another one than the gateway has, or the recorded key of another node |
| `archived`, `not_in_database` | The row was archived or deleted while NODE was asked |
| `database_busy`, `database_error`, `no_database` | The database is locked, damaged, holds content mesh does not keep, or is gone. The answers are printed all the same and the exit code stays |
| `interrupted` | You pressed Ctrl-C. While mesh waited for answers, nothing was written. While it was written, see `mesh db learned` |

One value is left out, and the others are written, for these reasons in `left_out`:

| `reason` | Meaning |
|---|---|
| `not_valid` | A name over 4 or 24 bytes, or with control or invisible characters (a joiner between two emoji is fine) or code points that are no characters; a position at 0, 0 |
| `coarser_than_recorded` | NODE rounds its position, and the recorded one is more exact. It stays when it lies within the rounding, or when NODE's position is not at least 5 minutes later than the recorded one. An empty cell is filled with a rounded position too |
| `too_coarse` | NODE rounds its position to more than 20 km (fewer than 10 bits). That fills no empty cell either |
| `changed_since` | The cell was changed while NODE was asked |
| `row_is_newer` | `mesh provision`, `mesh adopt` or a later answer of NODE updated it after this answer came; or NODE says that its position is from before the recorded one was written |
| `future_dated` | This computer's clock was set back meanwhile |
| `partly_read`, `not_newest` | As for [a reply to `ver`](#what-a-reply-changes-in-the-database) |
| `key_not_confirmed` | NODE names a key, the database has none, and the gateway did not have one for NODE before the probe. Connect to NODE and run `mesh adopt` |
| `key_in_use` | The Keys sheet has that key for another owner, or a private key of NODE |
| `key_is_weak` | The key is on the list of known bad keys, or not random |
| `key_of_admin` | The template or a row names NODE as an admin, so filing the key would give it that right |

A first key confirmed that way is what the mesh says, not proof of who owns NODE: `mesh adopt` over a
cable is. A recorded key is never replaced.

**No answer is common.** Firmware 2.8 stays silent when it sent its node info to the same asker in the
last 12 h, or to anybody in the last 30 minutes (longer on a big mesh). Only in the second case, and only
from firmware 2.8.4, does it help to ask again soon, with `--force-node-info`: before that, the first request began the 12 h. It sends a position at most every 3 minutes, whoever asks. mesh says when NODE
got the request all the same. `NO_CHANNEL` and `PKI_UNKNOWN_PUBKEY` from NODE mean that it could not
decrypt the request. A gateway passes on one route request in 30 s.

`no answer and no acknowledgement` means that nothing came back for that request. mesh then says once for
the node what that may mean:

- Nothing came back for any request: it is out of range or too many hops away, it is asleep or off, the
  channel was busy, or it lacks the gateway's channel or key. `mesh db scan` shows when the gateway last
  heard it, and sends nothing.
- The same, but the gateway had heard it by radio in the 2 h before: it is probably in range, and may not
  answer requests. mesh reads that from the node list the gateway sends when mesh connects.
- It confirmed or answered another request: it is in range, and that one packet was probably lost.
- The connection to the gateway was lost meanwhile: a missing answer then says nothing about the node.

It says none of this when a packet came that it could not use: the line `Ignored packet(s)` tells why.

**JSON.** A dry run prints `dry_run`, `sent`, `node`, `gateway` (`node`, `unanswered_attempts`),
`hop_limit`, `verdict` (`allowed` or `refused`), `refusals`, `notes` (each `code` and `message`; `version_left_out` says that `!ver` is not asked, and why), `requests` (`kind`, `port`,
`encryption`: `channel` or `node_key`, `request_bytes`, `reply_bytes`, `wait_seconds`) and
`estimate`, as in [Planning a command](#planning-a-command). With `--transmit` `dry_run` is `false`,
and there are:

| Key | Value |
|---|---|
| `sent` | Whether at least one request was handed to the gateway |
| `answers` | One for each planned request: `kind`, `outcome`, `reason`, `is_acknowledged` (NODE itself showed that it got the request), `trip_seconds`, `hops` (relays on the way back), `snr` of the last hop, `trust`, `values` |
| `ignored` | How many packets were ignored, by reason |
| `key_conflict` | `null`, or `answered_key_digest`, `reason`, `gateway_key_digest` (`null` when the gateway had none) and `key_of_node`. `reason` is `other_key`: an answer came with another key than the recorded one. Or, with none recorded, `gateway_disagrees`: the node info names another key than the gateway has; or `key_of_another_node`: it names the recorded key of `key_of_node` |
| `differs` | What the answers say that the row does not: `column`, `recorded`, `answered`, `kind`. A position differs beyond its own rounding, an altitude beyond 30 m |
| `reply_id` | The id of the stored answer to `!ver`, or `null` |
| `recorded` | What was written: `node_id`, `column`, `before`, `after`, `is_older` (an older firmware), `source` (`probe`), `observed_at`, `trust`. A first key is the column `key`, with its reference in `after` |
| `not_recorded` | Why nothing was written, else `null` |
| `left_out` | Each value left out: `column`, `recorded`, `answered` (a key as its digest), `reason` |

`differs` compares with the row as it was before the probe, whether or not it was written then.

`values` has for `node_info` the columns `long_name`, `short_name`, `hw_model` and `role`, those that
were stated, and `key_digest`; for `position` `latitude`, `longitude`, `altitude`, `precision_bits`
(`null` when not stated), `tolerance_m` (how far off the rounding makes it) and `position_at`; for `telemetry` `battery_percent`, `is_powered`, `voltage`,
`channel_utilization`, `air_util_tx` and `uptime_seconds`; for `trace` `towards` and `back`, lists of
`node` and `snr`; for `version` `texts` and `parsed`. Names come as the node sent them, cut to a
sane length: escape them before you print them.

With several nodes or `--fleet` the document is one for the whole run, also when only one node is left:

| Key | Value |
|---|---|
| `dry_run`, `sent`, `verdict` | As for one node, for all of them |
| `gateway` | The gateway's id |
| `refusals` | What refuses all of them together. What refuses one node is in its result |
| `pause_seconds`, `longest_seconds` | The time between two nodes, and how long the run takes if nobody answers |
| `airtime` | `relay_seconds` for all nodes, `spent_seconds` in the last hour and `budget_seconds` of an hour |
| `left_out_nodes` | The nodes of the fleet that are not asked: `node`, `code` (`archived`, `gateway` or `nothing_to_ask`), `reason` |
| `results` | One document for each node, in the order asked, as for one node. With `--transmit` each has also `exit_code`, and `not_asked`: why the node was not asked, else `null` |
| `exit_code` | Only with `--transmit`: the exit code of the run |

**Exit codes:** `0` when at least one request was answered, whether or not it could be recorded, and
after a dry run without a refusal.
`5` when a rule refuses the probe, the gateway cannot be reached, nothing was answered, or a key in an
answer contradicts the database or the gateway, also with `--no-record`. In that last case STDERR says
`KEY CONFLICT`, `key_conflict` is set and nothing is written: do not trust the answers. With a recorded
key see `mesh network keys`; without one, connect to NODE and run `mesh adopt`. `3` when NODE is not in the database, or the answer to `!ver`
could not be stored. `2` for wrong options, no gateway, or more nodes than `--max-nodes`. With several
nodes each has its own code, and the highest one is that of the run: `0` means that every node answered. On Ctrl-C (`130`) STDERR says how many requests went out. The answers that had come are printed, also
with `--json`, and not written; with several nodes, those of the finished ones are.

Node info, position, telemetry and `!ver` were asked and answered through a real gateway; the route was
only tested against a stand-in, and so were several nodes in one run. Limits and signatures were read in the firmware source, not tried.

## `mesh template`

```bash
mesh template validate
mesh --template-path ./candidate.yaml template validate --json
```

`validate` checks the configured template file — a key given twice in
one mapping (refused, naming both lines: YAML would silently keep the
last), name pattern byte limits, namespace capacity, `admin_nodes` shape
and count, forbidden key-material fields — with no database and no device connection at all.
`mesh db verify` already runs the same checks as part of validating a
database, but deliberately *degrades* a template failure to a warning
there (verifying a database has to keep working even with a broken
template); `mesh template validate` is the fast, standalone way to check
"is my template valid" on its own, and lets a template failure be the
command's own real, non-degraded result. Uses whichever template path
`--template-path`/`MESHPROVISION_TEMPLATE_PATH`/`.env` resolves to —
there is no separate override specific to this command.

A [`fleets.yaml`](configuration.md#fleets-fleetsyaml) in the template's
directory is validated too: the file itself, then the template with each
fleet's settings over it. The first error ends the command, naming the file
and the fleet.

`--json` prints `template_path`, `admin_nodes` (the refs, in order),
`short_name_pattern`, `long_name_pattern` and `warnings`, a list of
`{code, message, field}` objects for the template's non-fatal warnings
(also printed to STDERR). Their codes: `unknown_option` (a module option
that names no known module; nothing is written for it),
`option_has_no_switch` (a module option for a module without an on/off
switch), `capacity_below_floor` (a name pattern yields fewer names than
`name_min_capacity`), `long_name_near_limit` (the long name pattern
renders within 4 bytes of the firmware's limit), `role_never_announces`
(`CLIENT_HIDDEN`, which sends no periodic node info), `preset_deprecated`
(`LONG_SLOW`) and `duty_cycle_overridden` (`lora.override_duty_cycle` in
a region with a duty-cycle limit). `fleets_path` is the fleets file, `null`
when there is none, and `fleets` a list with, for each fleet, `fleet`,
`managed`, `names`, `watch`, `short_name_pattern`, `long_name_pattern` (both
`null` unless `names` is `pattern`) and `warnings`: only those the template
alone does not give. A template or fleet that fails validation prints no
document; the error goes to STDERR with a non-zero exit code (2 for most
template errors, more than three `admin_nodes` and a newer `version`
included).

## `mesh remote`

```bash
mesh remote diff --dry-run deadbe01
mesh remote diff --dry-run deadbe01 --gateway deadbe0a --section lora --json
```

`mesh remote diff --dry-run NODE` works out what a read-only diff of NODE
through the mesh would cost, and whether this version's offline rules would
allow it. It sends nothing. It reads the template, the database (and, like
every command that opens the database except `mesh next`, refreshes the known-good
copy beside it) and NODE's local health history (kept by `mesh health`). It opens no
radio, serial, Bluetooth or network connection. This version has no live
remote read and no remote write; without `--dry-run` the command stops with
exit code 2 before reading anything.

A planning estimate from worst-case arithmetic calibrated in a simulator, not a measurement.
The timings and airtimes come from the LoRa time-on-air formula, the
firmware's backoff and retransmit rules, and reply sizes seen in simulator
runs of real firmware; none of it has been checked on hardware.

| Option | Meaning |
|---|---|
| `--dry-run` | Required. Estimate only; nothing is sent. |
| `--gateway` NODE | The database node whose radio would send the requests. Checks that NODE's recorded admin keys include its key. Nothing connects to it. |
| `--section` NAME | Plan only this section; repeatable. Required on `LONG_MODERATE` and `LONG_SLOW`. Default: every section the template sets. |
| `--json` | Emit JSON instead of text. |

**What it plans.** One request for NODE's metadata (its firmware version),
then one per section the template sets: the owner (names), the `device`,
`position`, `power`, `lora` and `security` configuration, the primary
channel's settings (channel 0 only, never the channel list), and each
module the template configures or switches on or off. The template's own
defaults count: `device`, `lora` and `security` are always planned.
`--section` plans only the named sections; the metadata request is always
first. `security` is planned only for firmware 2.8.0 and later, because
older firmware sends the node's private key in that reply; a node not in
the database gets no finding about it, as it is refused anyway. Reply
sizes come from a simulator run for the sections it read, and are taken as
the largest possible packet (255 B) for every other section. `security`'s
is estimated: that run's reply (firmware 2.7.26) less the 34 B private
key, which 2.8 leaves out, plus 2 B for 2.8's signature policy, 142 B.

**Why a read is not free.** Every request and every reply is sent again by
each relay that hears it with hops left: on a first contact that is every
rebroadcasting node within the hop limit, not only the nodes on the path;
once a node on firmware 2.8 has learnt a next hop, only that relay. Each
spends its legal airtime, 10 % of each hour on `EU_868`, which its firmware
enforces over a rolling hour, and those relays are often other people's
nodes. The command charges one relay the time on air of every request and
reply, raised by the chance of a spurious retransmission, and compares it
with a polite share of 36 s per rolling hour (10 % of the relay's 360 s).
The share is a policy of this tool, not a legal or safety limit. The cost
is judged at contention window 7, the largest window of a link below SNR
10 dB, and shown at window 8 (strong links, SNR 10 to 15 dB) as the worst
case, which never refuses on its own. On `LONG_FAST` a full diff of the example template
fits once per rolling hour that way, and would not at window 8; on
`LONG_MODERATE` and `LONG_SLOW` no full diff of the example template fits
at either window, so there a full diff is refused by policy and `--section`
is required. What one relay
pays does not depend on the path; how many relays pay is unknown offline.
The relays' radios are unknown too, so the command assumes the longer slot
of firmware 2.8 on an SX126x radio. The gateway's own airtime is shown but
not judged: it is your radio, and its firmware stops it at its own limit.

**Time.** The path is unknown offline, so each request's deadline, and
the longest a run could take if every request ran to its deadline, are
shown for every link count the template's hop limit allows (hop limit 3:
1 to 4 links), at windows 7 and 8. On `LONG_FAST` at 4 links, a
15-request diff could take up to about 24 minutes.

**The gateway.** The gateway is the radio that would send the requests,
and NODE checks the gateway's own key. Anyone holding that radio can
administer every node that lists the key, so keep the gateway like a
credential; revoking a lost gateway's key on remote nodes takes a site
visit. Nothing is checked live: the authorization shown is the database's
last-known record. Without `--gateway`, authorization is not checked and 5
transmissions are charged for each unanswered request (the count on
firmware 2.8; 3 below).

**Refusals.** Exit code 5, with the report still printed:

| Code | When |
|---|---|
| `not_in_database` | NODE is not in the database. |
| `archived` | NODE is archived. |
| `not_template_managed` | NODE's `management` is `observed`. |
| `firmware_unknown` | The database records no parseable firmware version for NODE. |
| `firmware_too_old` | NODE's recorded firmware is below 2.7.0. |
| `region_not_modelled` | The template's region is not `EU_868`. |
| `preset_not_modelled` | The template runs no modem preset, or one the model lacks. |
| `override_duty_cycle` | The template sets `lora.override_duty_cycle: true`. |
| `section_not_in_template` | A `--section` names something the template does not set. |
| `full_diff_on_slow_preset` | A full diff on `LONG_MODERATE` or `LONG_SLOW` (refused by policy, see above). |
| `security_below_2_8` | `--section security` on firmware below 2.8.0 or of an unknown version. |
| `gateway_is_destination` | `--gateway` names NODE. |
| `gateway_not_in_database` | The gateway is not an active database node. |
| `gateway_key_unknown` | The database records no public key for the gateway. |
| `gateway_not_authorized` | NODE's recorded admin keys do not include the gateway's key. |
| `destination_busy` | NODE reported transmitting above 5 % of its last hour (half the duty limit) in the last 24 hours: near its limit its firmware drops its own replies, wasting every relay's airtime on the requests. |
| `over_polite_share` | One relay's airtime, judged at window 7, is over the polite share. |

**Notes.** These never change the exit code:

| Code | When |
|---|---|
| `path_unknown` | Whenever there is an estimate: the link counts shown, and that more than the path may pay. |
| `gateway_assumed` | No `--gateway`, or the gateway's firmware version does not parse. |
| `security_skipped` | A full diff on firmware below 2.8.0 or of an unknown version leaves `security` out. |
| `admin_key_fallback` | NODE runs 2.7: it answers only once it has heard the gateway's node info. |
| `two_frequency_slots` | `LONG_MODERATE` or `LONG_SLOW`: the gateway reaches NODE only on its own frequency slot. |
| `busy_unknown` | No air-utilization reading for NODE from the last day (`mesh health` refreshes it). |
| `largest_replies_over_share` | It fits, but would not if every reply were 255 B. |
| `worst_case_over_share` | It fits, but would not at window 8 on every link. |
| `never_written` | Which of the sections read remote work never writes; every difference is fixed over a local link with `mesh provision`. |

**JSON.** `--json` prints `dry_run` (always `true`), `node`, `verdict`
(`allowed` or `refused`; `allowed` means only that the offline rules pass,
since this version cannot run the read), `refusals` and `notes` (lists of
`{code, message}`), `full_diff`, `firmware` (`recorded`, `version`,
`security_read`), `gateway` (`node`, `authorization`,
`unanswered_attempts`), `destination_air_util_tx` (`percent`,
`age_seconds`, or `null`), `requests` (`section`, `kind`, `reply_bytes`,
`reply_size`: `measured`, `estimated` or `maximum`) and `estimate`.
`estimate` is `null` when the region or preset is outside the model.
Otherwise it holds `region`, `preset`, `slot_ms`, `cad_symbols`, `settle`
(`quiet_seconds`, `min_seconds`, `max_seconds`), `timings` (`links`,
`deadline_typical`, `deadline_worst_case`, `longest_run_typical`,
`longest_run_worst_case`), `ledger` (judged, at window 7) and
`ledger_worst_case` (window 8), each with `cw`, `window_seconds`,
`budget_seconds`, `spurious_factor`, `gateway_seconds`,
`gateway_unanswered_seconds`, `relay_seconds`,
`relay_largest_replies_seconds`, `destination_seconds`, `fits` and
`per_window`. Seconds are rounded to 3 decimals.

## Running from cron

`mesh status` and `mesh health` never write to a device and suit a schedule. In the database they
only [record a newer firmware version or a missing hardware
model](#what-the-websites-change-in-the-database); with `--no-record` not even that. `mesh
provision`, `mesh adopt` and the other commands that write do not. A crontab line needs:

- **A working directory and the script's path.** cron starts in your
  home directory with a minimal `PATH`. `cd` into the directory you run
  `mesh` from, where `.env` is found and the default relative paths
  (`data/nodes_db.ods`, `config/template.yaml`) resolve, and call `mesh`
  by its full path (`.venv/bin/mesh` in a source checkout,
  `$HOME/.local/bin/mesh` for `pipx`). `--env-file`, `--db-path` and
  `--template-path` with absolute paths work too; relative paths inside
  `.env` still resolve against the working directory. Run it as the user
  you run `mesh` as by hand, so both share the cache directory: the HTTP
  cache, the `mesh health` histories and the rate-limit cool-down below.
- **Output.** STDOUT carries only the report or the `--json` document;
  logging, warnings and errors go to STDERR (see the output contract at
  the top). Without a terminal, tables are 80 columns wide, so long
  cells such as names and roles are cut short (in `mesh status`, the
  short name -- or, for a node without one, its node id -- and the
  status never are, nor the node id where it has its own column, so
  each row stays identifiable, but the long name and most readings
  are): set
  `COLUMNS=200` for a
  table you keep in a log, and use `--json` for anything a script reads.
  No prompt can wait for an answer, as stdin is not a TTY. `--watch` is
  for a terminal; cron runs each command once.
- **Exit codes.** cron ignores them and mails whatever a command prints.
  `mesh status` exits `7` for an offline or unseen database node, a
  failed source, or a source entry or field it could not read (with
  `--no-fail-on-offline`, only for the source problems),
  `mesh health` for a `crit` verdict, an unseen database node, or a
  failed source or history refresh; both exit `0` otherwise. A node's
  [watch level](#watch-levels) can add its stale state, or take the node
  out. `2` (a
  configuration error, for example no `MESHPROVISION_CONTACT`) and `4`
  (the database could not be read) mean no report was made; see
  [Exit codes](#exit-codes). A command that would have to ask something
  exits `5` instead (`NonInteractiveError`; its hint names the option
  that answers it, often `--yes`). Append `|| echo "... exited $?"` to be
  mailed about a non-zero exit.
- **Rate limits and caching.** A host that answered HTTP 429 is not
  asked again by any `mesh` process using the same cache directory for
  the `Retry-After` time it gave (10 minutes without one, at most a day);
  a scheduled run in that time lists the source as failed and exits `7`.
  A run within the cache TTL (`MESHPROVISION_CACHE_TTL`, 300 s by default)
  of another makes no request for what that one fetched, so a `mesh
  health` a few minutes after a `mesh status` reuses its downloads.
  `mesh health` refreshes a node's history at most once every 10 minutes.
  The loranet.pl dump is about 13 MB per download.

For example, `mesh status --json` every half hour into a file, and the
`mesh health` table two minutes later into a log:

```cron
# m  h  dom mon dow  command
*/30 *  *   *   *    cd "$HOME/meshprovision" && .venv/bin/mesh status --json > "$HOME/mesh-status.json" || echo "mesh status exited $?"
2,32 *  *   *   *    cd "$HOME/meshprovision" && COLUMNS=200 .venv/bin/mesh --no-hints health >> "$HOME/mesh-health.log" || echo "mesh health exited $?"
```

Both write a report even when they exit `7`. STDERR is not redirected,
so cron mails warnings and errors along with the exit line. `--no-hints` or
`MESHPROVISION_NO_HINTS=1` keeps the [next steps](#next-steps-hints) out of that mail.

## Output encoding

On a STDOUT whose encoding cannot hold every character (a `LANG` with
ISO-8859-2, say), human output prints `?` for a character it cannot encode,
and `--json` writes every non-ASCII character as a `\uNNNN` escape: the same
document, in ASCII. A UTF-8 STDOUT is unaffected.

## Exit codes

| Code | Meaning |
|---|---|
| 0 | OK |
| 1 | ERROR (unexpected) |
| 2 | CONFIG |
| 3 | DATASOURCE |
| 4 | DB |
| 5 | PROVISIONING |
| 6 | CRYPTO |
| 7 | STATUS_DEGRADED |
| 130 | INTERRUPTED |

(From `meshprovision.errors.ExitCode`.)

Answering no when `mesh provision`, `mesh adopt`, `mesh db forget`, `mesh
db renumber`, `mesh db restore`, `mesh fleet add` or `mesh fleet set` asks to confirm prints `Aborted.` and
exits 130 as well, with nothing changed in the database.

Exit code 130 (`INTERRUPTED`) also covers SIGTERM (`kill`) and SIGHUP (a
dropped SSH session) while `mesh provision`, `mesh admin bootstrap`,
`mesh peers`, `mesh dm listen`, `mesh probe --transmit` or `mesh dm ask`, `seed`, `seed-stop` or `install` with `--transmit` has a device connected: they act like Ctrl-C, so an
open settings transaction is still committed, a pending keypair is still
reported and the connection is closed, and the command prints
`Interrupted by SIGTERM.` (or `SIGHUP`). A second signal ends the process at
once, except a SIGHUP within 2 seconds of the first signal: a dropped SSH
session delivers SIGHUP twice, and the second must not cut the cleanup
short. Under `nohup`, SIGHUP stays ignored.

Exit code 2 (`CONFIG`) also covers command-line usage errors, which
click reports with a `Usage:` line: an unknown option, a missing
argument, or a node that is neither an id nor the [short name](#how-a-node-is-named) of exactly one node (`mesh status --node`,
`mesh fleet set`, `mesh dm`, `mesh probe`). Where only an id is taken, that is any name
(`mesh adopt --node-id`, `mesh fleet add`, both ids of `mesh db renumber`, `mesh dm seed`, `seed-stop` and `install`, `mesh db forget`). It also covers `mesh remote diff` without `--dry-run`, and `mesh dm ask`, `seed`, `seed-stop` and `install` without exactly one of `--dry-run` and `--transmit`, which stop before reading anything.

Exit code 6 (`CRYPTO`) is also what `mesh ota inspect` ends with unless a key
in the `Keys` sheet signed the package and an active node lists it as an admin
key; exit code 2 when the file is no such package or is damaged.

Exit code 4 (`DB`) also covers "another mesh command is running": a
write command that could not acquire the database's write lock within
`MESHPROVISION_LOCK_TIMEOUT` raises `DatabaseLockedError`, distinct from
the `AtomicWriteError` raised on a filesystem failure
(read-only filesystem, missing parent) while creating the lock file
itself — both share exit code 4, since the message text is the intended
disambiguation channel between them, not the exit code.

Exit code 3 (`DATASOURCE`) also covers a node id that is not in the
database for `mesh db forget`, `mesh db renumber`, `mesh fleet set`, `mesh dm record` and `mesh probe` (`NodeNotFoundError`),
not exit code 4: the database was read fine, the node is not in it.

Exit code 5 (`PROVISIONING`) also covers `NonInteractiveError`: a run
without a terminal, or with `--non-interactive`, reached a prompt (a
confirmation, the contact address of `mesh init`, a choice between
devices). Its hint names the option that answers the prompt; a
scheduled run must pass it (see [Running from cron](#running-from-cron)).
`mesh dm seed --transmit` and `mesh dm install --transmit` have no such option: they need a person at a terminal.

Exit code 5 (`PROVISIONING`) also covers `NodeRenumberedError`: `mesh
provision`/`mesh adopt` met a database node under the id firmware >= 2.8
derived from its key (run the `mesh db renumber` command it names). It
also covers two `mesh adopt`/`--enroll` refusals: `NodeNotEnrolledError`
(a `management=observed` node touched by `mesh provision` without
`--enroll`) and `AdoptionRefusedError` (a
`management=template` node re-adopted without `--force`) — again
disambiguated by message text, not exit code. `mesh adopt --from-backup`
adds `NodeIdentityError` to this same code: its node id could not be
resolved at all, or resolved ambiguously without `--force` (see
[Adopting from a config backup](#mesh-adopt) above). It is also the exit code of a refusal by `mesh remote diff --dry-run`
or `mesh dm ask`, `seed`, `seed-stop` or `install` with `--dry-run`, which print their report first, and of
`mesh probe` when a rule refuses it, nothing was answered or an answer has another key than the recorded one.

Exit codes 2 and 4 of [`mesh next`](#mesh-next) mean that a file of the setup does not load; its list is printed
all the same. It also exits 2, without a list, for a fleet that is not known and a cache directory that is not safe to use.

Exit code 2 (`CONFIG`) also covers `mesh adopt --from-backup`'s
`BackupParseError`: an unreadable path, a file matching none of the
three supported backup shapes, a structurally invalid one, or two
backup files that disagree about which node they describe.
