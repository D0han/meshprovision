# Cookbook

Part of the meshprovision docs — see the [README](../README.md).

The usual jobs, step by step. Every flag is in [Commands](commands.md); when
something goes wrong, see [When it fails](#when-it-fails).

**How to read it.** Run the commands from the directory that holds `.env`, in the
order shown. The nodes are invented: `deadbe0a` is an admin node that also serves as
the gateway (short name BASE), `deadbe01` is Hilltop (HILL), `deadbe02` is Old mill (MILL). Replace

- `/dev/ttyACM0` with your port, or use another [link](#provision-a-new-node);
- `192.0.2.10` with your gateway's address, or drop `--host` for a gateway on USB;
- anything in `<ANGLE BRACKETS>`.

A node is named by its **id**, 8 hex digits, or by its **short name** if only one node has it. This
shows both:

```bash
mesh db list
```

The output below was printed by these commands against simulated devices; `...`
marks what was left out. Most commands end with `Next:` and the command that usually
follows, with your own nodes filled in. The recipes use ids; the commands mesh suggests use the short
name [where that is safe](commands.md#how-a-node-is-named). `mesh dm seed`, `seed-stop`, `install`,
`mesh db forget` and `mesh db renumber` take ids only.

| I want to | Recipe |
|---|---|
| know what to do now | [What do I do now?](#what-do-i-do-now) |
| start from nothing | [First-time setup](#first-time-setup) |
| set up a new node | [Provision a new node](#provision-a-new-node) |
| record a node that already works, without changing it | [Adopt a deployed node](#adopt-a-deployed-node) |
| let one node administer the others | [Register an admin node](#register-an-admin-node) |
| group nodes and watch some more closely | [Organise nodes in fleets](#organise-nodes-in-fleets) |
| know what is online, also from cron | [Check the network](#check-the-network) |
| find copied keys and nodes that changed id | [Check keys and moved ids](#check-keys-and-moved-ids) |
| know what firmware runs where | [Record firmware versions](#record-firmware-versions) |
| compare the database with what the gateway has heard | [Keep the database current](#keep-the-database-current) |
| ask a node over the radio who and where it is | [Ask a node over the radio](#ask-a-node-over-the-radio) |
| update a node over LoRa | [Update over LoRa](#update-over-lora) |
| undo a mistake in the database, retire a node | [Back up, restore, forget](#back-up-restore-forget) |

## What do I do now?

*Any time: after a break, or when you are not sure what is still open.*

```bash
mesh next
```

```text
What to do now, by what is stored here; no node was asked.
  Stored: newest answer of a node 30 min ago (deadbe02); no health history; database changed 2 h ago.
  To refresh that: `mesh health` (from the web), or `mesh dm ask NODE ota --gateway GW --transmit` (over the radio).
1. deadbe02 holds all of 2.8.4.2612262108. Installing it reboots the node. See first whether that is allowed:
      mesh dm install deadbe02 --gateway deadbe0a --dry-run
```

The most urgent comes first: the setup, then firmware transfers and installs, critical nodes,
nodes behind, fleets, admin keys. It asks nobody and changes nothing, so refresh what is stored
first if it is old:

```bash
mesh health
mesh next --all
```

`Nothing to do.` means: by what is stored. When that is over a day old, the line says so. What each item means: [`mesh next`](commands.md#mesh-next).

## First-time setup

*Once, in a new directory. No device needed.*

```bash
mesh init
```

It asks before it creates each file, and for a contact address: lorastats.pl bans
clients that send none or a made-up one, so give your real one.

Now edit `config/template.yaml`: `lora.region`, the name patterns, and `admin_nodes`
(for example `[ADMIN1]`, or leave it empty). Then check it:

```bash
mesh template validate
mesh db verify
```

```text
error: 1 problem(s) (error):
error:   Keys.ADMIN1: Template admin_nodes entry 'ADMIN1' does not resolve to a 'ADMIN1_pub' row in the Keys sheet.
Next:
  - Admin ADMIN1 has no key yet. Connect its own device and see what registering it would do.
      mesh admin bootstrap --ref ADMIN1 --dry-run
```

That error is expected when you listed an admin:
[register it](#register-an-admin-node) next. With an empty `admin_nodes`, go on to
[provision a node](#provision-a-new-node).

## Register an admin node

*Once for every label in `admin_nodes`, before you provision other nodes. An admin
node may administer every node provisioned after it.*

Connect the admin's own device:

```bash
mesh admin bootstrap --ref ADMIN1 --port /dev/ttyACM0 --dry-run
mesh admin bootstrap --ref ADMIN1 --port /dev/ttyACM0
mesh admin list
mesh db verify
```

The second command provisions the device from the template and asks first:

```text
Apply this plan to !deadbe0a over serial /dev/ttyACM0? [y/N]: y
...
Device public key: sha256:6236b9f5
Database updated: data/nodes_db.ods
...
Next:
  - Check that every admin label has its key now:
      mesh db verify
```

`mesh db verify` then warns that `ADMIN1_pub shares its public key with deadbe0a_pub
(alias for the same node)`. That is as it should be: one key under two names.

Do you only have the admin's **public** key? Register that instead; no device needed:

```bash
mesh admin import ADMIN1=<BASE64>
```

More: [the admin-key model](security.md#the-admin-key-model).

## Provision a new node

*A factory-fresh node, or one whose settings should follow the template again.*

First look, then write. Without the names, mesh takes them from the template's
patterns. Settings per group of nodes come later, with
[fleets](#organise-nodes-in-fleets).

```bash
mesh provision --port /dev/ttyACM0 --short-name HILL --long-name Hilltop --dry-run
mesh provision --port /dev/ttyACM0 --short-name HILL --long-name Hilltop
```

The dry run writes nothing and lists every change:

```text
owner.short_name: 'be01' -> 'HILL'
owner.long_name: 'Meshtastic be01' -> 'Hilltop'
...
lora.region: UNSET -> EU_868
...
security.admin_key: authorize [ADMIN1_pub]
...
!deadbe01 FACTORY (not in database; factory default names; no admin keys)
...
Next:
  - Apply this plan to the device; it asks first unless --yes is given:
      mesh provision --port /dev/ttyACM0 --short-name HILL --long-name Hilltop
```

Read the warnings too: a node that gets a new key cannot be reached by nodes that still
hold its old one. The real run asks, reboots the device, reads every setting back, and
adds your other nodes to its contacts:

```text
Apply this plan to !deadbe01 over serial /dev/ttyACM0? [y/N]: y
Waiting for the device to reboot; do not unplug or swap it...
...
owner.short_name: confirmed -- confirmed
...
Database updated: data/nodes_db.ods
Syncing peer contacts and favorites (template: sync_peers)...
!deadbe0a: add contact + favorite
Peers synced: 1 node(s) updated.
```

**Other links.** Only the option that names the device changes:

```bash
mesh provision --dry-run                                  # the only USB device, or choose from a list
mesh provision --ble-scan --dry-run                       # look for Bluetooth nodes
mesh provision --ble-address AA:BB:CC:DD:EE:FF --dry-run  # a Bluetooth node you know
mesh provision --host 192.0.2.20 --dry-run                # over the network
```

**After adding a node**, tell the older ones about it. Connect each of them; without
`--apply` it only shows what is missing:

```bash
mesh peers --port /dev/ttyACM0
mesh peers --port /dev/ttyACM0 --apply
```

```text
!deadbe01: add contact + favorite
1 node(s) need changes; re-run with --apply to write them.
```

## Adopt a deployed node

*A node that already works as it is. mesh reads it into the database and writes nothing
to it.*

```bash
mesh adopt --port /dev/ttyACM0 --dry-run
mesh adopt --port /dev/ttyACM0
```

```text
Record !deadbe02's current state in the database? [y/N]: y
Recorded !deadbe02 as observed.
Next:
  - It is in no fleet. Put it in one:
      mesh fleet set MILL --fleet <FLEET>
```

`observed` means that `mesh provision` leaves it alone. To put it under the template
later, look at the plan with `--enroll` first:

```bash
mesh provision --port /dev/ttyACM0 --enroll --dry-run
mesh provision --port /dev/ttyACM0 --enroll
```

## Organise nodes in fleets

*When nodes need different names, settings or attention.* Create
`config/fleets.yaml` beside the template. This one covers the usual kinds:

```yaml
version: 1
fleets:
  hilltops:                 # stationary: each node is named after its place
    names: manual
    watch: critical         # structural nodes: a stale one is an alarm
    set:
      device: {role: ROUTER_LATE}
  mobile:                   # carried: named after the owner
    names: manual
  sensors:                  # named after their use, numbered by mesh
    set:
      short_name_pattern: "SE{n}{n}"
      long_name_pattern: "Sensor {n}{n}"
  friends:                  # other people's nodes: mesh only watches them
    manage: false
    watch: quiet
```

```bash
mesh template validate
```

```text
Template OK: config/template.yaml
Fleets OK: config/fleets.yaml (hilltops, mobile, sensors, friends)
```

**Nodes you already have** join by their id:

```bash
mesh fleet set deadbe01 deadbe02 --fleet hilltops
```

That changes the database, not the device: run `mesh provision` on a node to apply its
new fleet's settings (with `--enroll` for an adopted one).

**A new node** joins when you provision it. With `names: manual` you give the name; with
patterns mesh takes the next free number:

```bash
mesh provision --port /dev/ttyACM0 --fleet mobile --short-name ALIC --long-name Alice-Mobile --dry-run
mesh provision --host 192.0.2.20 --fleet sensors --dry-run
```

```text
owner.short_name: 'be05' -> 'SE00'
owner.long_name: 'Meshtastic be05' -> 'Sensor 00'
```

**A friend's node**, which you cannot connect to, is added by its id:

```bash
mesh fleet add cafe0001 --short-name BOBM --long-name Bob-Mobile --fleet friends
```

```text
!cafe0001 is watched as quiet: it never changes the exit code of mesh status or mesh health.
Add !cafe0001 to fleet friends, as an observed node? [y/N]: y
Added !cafe0001 to fleet friends.
```

**A single node** can be watched differently from its fleet:

```bash
mesh fleet set deadbe0a --watch critical
mesh fleet list
```

| Watch level | Use it for | `mesh status` exits `7` when the node is |
|---|---|---|
| `critical` | nodes others depend on | stale, offline or never heard |
| `normal` | everything else | offline or never heard |
| `quiet` | friends' nodes, nodes often switched off | never |

More: [Provisioning by fleet](commands.md#provisioning-by-fleet).

## Check the network

*Any time; it reads loranet.pl and lorastats.pl and changes nothing on a node.*

```bash
mesh status
mesh status --fleet hilltops
mesh health
mesh health deadbe02
```

`status` says when each node was last heard, `health` what looks wrong with it and how
much others depend on it. For one node:

```text
!deadbe02  MILL  Old mill  role CLIENT  lorastats region PL  fleet hilltops  watch critical
Verdict: CRIT
  - crit: not heard for 40 h (expected every 3h, its role's default)
...
Next:
  - deadbe02 is watched as critical and was not heard lately. If it is off on purpose, watch it less closely:
      mesh fleet set MILL --watch quiet
```

**In a script or cron**, the exit code is the alarm: `0` all is well, `7` a node needs
attention or a source failed, `2` or `4` no report was made (setup or database). Use
`--json` for anything a program reads:

```cron
*/30 *  *   *   *    cd "$HOME/meshprovision" && .venv/bin/mesh --no-hints status --json > "$HOME/mesh-status.json" || echo "mesh status exited $?"
```

More: [Running from cron](commands.md#running-from-cron).

**Who carries your traffic**, for a whole region:

```bash
mesh network relays --region PL    # relays you depend on but do not own
mesh network impact --region PL    # who depends on your nodes
mesh network graph --region PL     # single points of failure
```

## Check keys and moved ids

*Now and then, and after a firmware 2.8 upgrade.*

```bash
mesh network keys --region PL
```

```text
Our nodes: 1 of 3 advertised a key; no finding involves them.
CRITICAL  clone (outsiders)  sha256:5cc7e745  2 nodes heard at the same time: c1000001 Cl1, c2000002
Cl2; their direct messages can be read by each other (CVE-2025-52464)
```

The line `Our nodes` is the one to read first; `outsiders` are not yours. If a finding
names one of yours, see [Duplicate keys](security.md#duplicate-cloned-keys). The exit
code is `6` only for a critical finding about one of your nodes.

**A copy may sit in a neighbouring region.** Leave out `--region` for all the regions
your nodes are in (mesh learns them from one `mesh status`), or name several:

```bash
mesh network keys
mesh network keys --region PL --region Zachód
```

With data from two or more, what shows only when they are compared is listed under
`Across regions:`.

**A node vanished after an upgrade to firmware 2.8?** That firmware derives the id from
the key, so the node came back under a new one. After `mesh network keys`:

```bash
mesh db renumber
mesh db renumber deadbe01
```

```text
!deadbe01 HILL: now !81c14927 on firmware 2.8; run `mesh db renumber deadbe01` (!81c14927 last heard 2026-12-29 11:26:16, PL)
...
Renumbered !deadbe01 to !81c14927.
```

The first command only lists. The second asks first: say yes only for the same device.

## Record firmware versions

*To see which nodes are behind.*

```bash
mesh fleet firmware
```

```text
 Node     Short Fleet    Build                       Version          Origin  loader OTA     Behind
...
 deadbe01 HILL  hilltops seeed_solar-tiny-router-gps 2.8.4.2612262108 fork    2.6.3  node    no
```

`provision` and `adopt` record the version of the node they connect to. A node on the
nightly fork can also be asked over the radio, through your gateway (what that needs is
[below](#before-the-first-command)):

```bash
mesh dm ask deadbe01 ver --gateway deadbe0a --host 192.0.2.10 --dry-run
mesh dm ask deadbe01 ver --gateway deadbe0a --host 192.0.2.10 --transmit
```

```text
!deadbe01 replied to !ver with 1 message(s):
...
    FW 2.8.4.2612281054 @b91ac37 seeed_solar-tiny-router-gps
...
recorded: Hilltop firmware 2.8.4.2612262108 -> 2.8.4.2612281054
```

The answer goes to the node's row by itself. `--no-record` leaves the database alone; `mesh dm
record` writes the stored answer later:

```bash
mesh dm record deadbe01 --dry-run
mesh dm record deadbe01
```

An answer to `ota` that calls a newer image `installed` updates the version as well, when the image is
newer than what mesh last knew of the node or was seen on its way since. `mesh dm show`
says at its end whether the database has it:

```bash
mesh dm show deadbe01
```

```text
    OTA installed 2.8.4.2612281054 277/277 seed
...
The database has what Hilltop answered about its firmware.
```

`mesh status`, `mesh health` and `mesh network` do the same with what loranet.pl says, unless the
node answered later. To see what mesh changed by itself, and where a website has another name, role
or region than the database:

```bash
mesh db learned
mesh db learned --differs
```

```text
2026-12-29 23:48  Hilltop (deadbe01) firmware 2.8.3.2611010000 -> 2.8.4.2612281054 (loranet 22:48)
...
2026-12-29 23:48  Hilltop (deadbe01) role: the database has ROUTER, but CLIENT was seen (loranet 22:48)
```

To compare the database with what your gateway has heard, see [Keep the database
current](#keep-the-database-current).

Asked in the phone app instead? Save the answer to a file and import it:

```bash
mesh dm import deadbe01 ver reply.txt
```

## Keep the database current

*mesh takes over newer facts whenever it gets some. This is how to give it some.*

From the web, for all your nodes:

```bash
mesh status
```

From your gateway: connect to it and compare its list of nodes with the database. That sends nothing
over the radio. First only look:

```bash
mesh db scan --host 192.0.2.10 --dry-run
```

```text
deadbe0a has 2 node(s) in its list, itself included; 2 of them in the database:
...
would record: Base station firmware 2.8.3.2611010000 -> 2.8.4.2612281054 (device 04:09)
would record: Hilltop hardware (empty) -> RAK4631 (gateway deadbe0a 03:09)
```

Then without `--dry-run`:

```bash
mesh db scan --host 192.0.2.10
```

```text
recorded: Base station firmware 2.8.3.2611010000 -> 2.8.4.2612281054 (device 04:09)
recorded: Hilltop hardware (empty) -> RAK4631 (gateway deadbe0a 03:09)
```

A list has no firmware version of other nodes. Ask the node for that, as in [Record firmware
versions](#record-firmware-versions). What was changed, and what differs and is yours to decide:

```bash
mesh db learned
mesh db learned --differs
```

`mesh next` reminds you when mesh noted no news of your nodes for 14 days. `--no-record`, or
`MESHPROVISION_NO_AUTO_RECORD=1` for every command, leaves the database alone.

## Ask a node over the radio

*Ask a node what it is, and update the database. Who is it, where is it, and how is its battery? Any Meshtastic node in the database can be asked,
also a friend's. Your gateway sends the questions.*

First look at what would be sent, and what it costs the relays on the way. This contacts nothing:

```bash
mesh probe deadbe01 --gateway deadbe0a --host 192.0.2.10
```

```text
Dry run of a probe of !deadbe01: nothing was sent and no radio was contacted.
...
Verdict: allowed offline (every rule that can be checked without the gateway passes)
...
Requests, one packet each, sent to !deadbe01 only, one after the other (sizes are upper bounds):
  node info NODEINFO_APP     the channel's key  205 B, answer 220 B, up to 91 s
  position  POSITION_APP     the channel's key  105 B, answer 170 B, up to 87 s
  telemetry TELEMETRY_APP    the node's key      80 B, answer 85 B, up to 83 s
...
```

Then send it. It takes a few minutes at most:

```bash
mesh probe deadbe01 --gateway deadbe0a --host 192.0.2.10 --transmit
```

```text
...
node info: short name HILL, long name Hilltop, hardware RAK4631, role CLIENT
position: 50.12346, 20.12346, 300 m
telemetry: battery 87 %, 4.05 V, up for 2 h
recorded: Old hill (only observed) long name Old hill -> Hilltop (probe 14:28, channel key only)
Next:
  - See what mesh changed, and when:
      mesh db learned
```

The answers go to the node's row in the database, also over what you typed there. To see them first and
change nothing, add `--no-record`:

```bash
mesh probe deadbe01 --gateway deadbe0a --host 192.0.2.10 --transmit --no-record
```

Then type the names you want to keep into the database yourself: a node sends its node info to the same
asker once in 12 h. mesh knows that, so a second probe leaves node info out and asks for the rest.
`--force-node-info` asks for it all the same, for example after the node restarted.

To type less, put the gateway in your `.env` file:

```text
MESHPROVISION_GATEWAY=deadbe0a
MESHPROVISION_GATEWAY_HOST=192.0.2.10
```

Then this is enough:

```bash
mesh probe deadbe01
```

`not recorded: ...` names a value that was left out, and why: for example a position that the node
rounds, when the database has a more exact one. `--trace` asks for the route too; `--no-position` and `--no-telemetry`
leave a question out. A node often does not answer everything: firmware 2.8 also stays silent for 30
minutes after it sent its node info to anybody. `channel key only` under `Proof` is normal for a position. Wait at least 60 s before you ask again, or mesh refuses with `too_soon`.

`KEY CONFLICT` and exit code `5` mean that an answer came with another key than the recorded one, or,
with none recorded, than the gateway has, or with another node's. Nothing is written then. Do not trust it, and see [Check keys and moved ids](#check-keys-and-moved-ids).

### Refresh every node of a fleet politely

*One connection, one node after the other with a pause in between, and never more than an hour's
share of airtime.*

Look first. This shows every node and what all of them cost together, and sends nothing:

```bash
mesh probe --fleet town --gateway deadbe0a --host 192.0.2.10
```

```text
Dry run of a probe of 3 node(s): nothing was sent and no radio was contacted.
...
Verdict: allowed offline (every rule that can be checked without the gateway passes)
Nodes, one after the other through !deadbe0a, 30 s apart, each request sent once:
  !deadbe02  7.94 s  node info, position, telemetry
  !deadbe01  7.94 s  node info, position, telemetry
  !deadbe03  7.94 s  node info, position, telemetry
Not asked:
  !deadbe0a: it is the gateway
All together: 23.83 s of airtime for each relay of 36.00 s an hour; the last hour's commands: 0.00 s
It takes 14 min at most, if nobody answers.
```

Then the same with `--transmit`:

```bash
mesh probe --fleet town --gateway deadbe0a --host 192.0.2.10 --transmit
```

```text
...
recorded: Old hill (only observed) long name Old hill -> Hilltop (probe 13:37, channel key only)

  Node                  Answered                         Written       Exit code
 ────────────────────────────────────────────────────────────────────────────────
  Mill (deadbe02)       node info, position, telemetry   3 change(s)   0
  Old hill (deadbe01)   node info, position, telemetry   1 change(s)   0
  Tower (deadbe03)      nothing                          -             5
```

With `--ver` the nodes that can answer `!ver` are asked for their firmware version too. For the others
a note says why not, and they are asked for the rest.

A fleet over 5 nodes needs `--max-nodes`. One that costs more than the hour has left is refused, and
mesh says how many of them fit now. Name those, and the others an hour later:

```bash
mesh probe deadbe01 deadbe02 deadbe03 deadbe04 --gateway deadbe0a --host 192.0.2.10 --transmit
```

You can press Ctrl-C at any time: the nodes that were done are recorded, and mesh names the others.
The exit code is `5` when one node did not answer. That is common, and nothing is lost; the hint at the end names
the command for those nodes. `mesh next` names nodes whose row lacks something they could tell.

## Update over LoRa

*For nodes on the nightly fork with LoRaOTA (`*-tiny-router*` builds). One node sends
the image it holds to a direct neighbour; then the neighbour installs it.*

> **Try it first with a node on your desk.** Sending an image occupies a shared radio
> channel for hours to days. Installing reboots the node, and if it fails somebody has
> to go there with a USB cable. `mesh dm seed` and `mesh dm install` were not tried on
> a real node with mesh yet.

### Before the first command

- The gateway is a node of yours on USB or the network. Both it and the node you ask
  are in the database, and the node has the gateway's key as an admin key.
- `--dry-run` sends nothing and says whether the command is allowed. `--transmit` sends
  it: `ask` and `seed-stop` at once, `seed` and `install` after you typed a name.
- The nodes that send and receive the image need the **same build**, and it must be
  recorded: step 1 does that, and `mesh fleet firmware` shows it.
- An adopted node has to be under the template first: `mesh provision --enroll`.
- **Wait 60 s between two commands to the same node.** mesh refuses an earlier one
  (`too_soon`). That is why each command below stands alone.
- mesh takes over the gateway's network connection, so the phone app may drop off.

### 1. Get the image onto the first node

Check the package:

```bash
mesh ota inspect package.zip
```

```text
Checksums: all match (ZIP, firmware CRC16, signed manifest CRC32)
...
Signed by: ADMIN1_pub (sha256:d19bf3f0)
Active nodes that list this key: 2 of 3
  deadbe01 HILL
  deadbe02 MILL
```

The receiving node must be in that list, or it will not accept the image. mesh does not
flash: put the package on the first node with a DFU tool, after reading [what is known
about Bluetooth updates](troubleshooting.md#general). Then ask both nodes what they run, which updates the database:

```bash
mesh dm ask deadbe01 ver --gateway deadbe0a --host 192.0.2.10 --transmit
```

```bash
mesh dm ask deadbe02 ver --gateway deadbe0a --host 192.0.2.10 --transmit
```

Wait 60 s, then ask the sender what it holds:

```bash
mesh dm ask deadbe01 ota --gateway deadbe0a --host 192.0.2.10 --transmit
```

```text
    OTA installed 2.8.4.2612281054 277/277 seed
```

That line must end in `seed`: the node has an image it can send on. Wait 60 s, then ask
which nodes it hears directly. The receiver must be one of them:

```bash
mesh dm ask deadbe01 directs --gateway deadbe0a --host 192.0.2.10 --transmit
```

```text
    DIR 1/1 n=3
    !deadbe02 MILL 14.3 4m
```

### 2. Send it to the neighbour

Wait 60 s after the last question to the sender.

```bash
mesh dm seed deadbe01 deadbe02 --gateway deadbe0a --host 192.0.2.10 --dry-run
mesh dm seed deadbe01 deadbe02 --gateway deadbe0a --host 192.0.2.10 --transmit
```

The second states the cost and waits for the receiver's short name, typed at a
terminal. No option answers that for you:

```text
warning: !deadbe01 (HILL) is to send the firmware image it holds to !deadbe02 (MILL) over the radio.
...
Type MILL to start it, anything else to stop: MILL
```

Is there a line like this one above the question? Then the image is older than what the
receiver runs now:

```text
warning: this is a downgrade: the image !deadbe01 holds is 2.8.4.2612262108 (its answer to !ota, 3 h ago), older than what !deadbe02 runs now, 2.8.4.2612281054 (the database, updated 2 d ago).
```

mesh does not refuse it, so stop here unless you want to go back: type anything but the name.
The dry run warns too.

The sender answers at once, and works on alone from then on:

```text
    OK seeding !deadbe02 at 2% airtime; result follows. !ota shows progress
```

`ALREADY seeding !deadbe02` means that this transfer runs already: nothing is wrong. After
`NOT DIRECT`, `NO IMAGE` or `BUSY` nothing was started, and mesh says what to ask next. For
`NOT DIRECT`: the receiver must be in the sender's `directs` list. After `BUSY` mesh starts no
transfer until the sender's answer to `ota` shows that none runs.

### 3. Watching a transfer

Both nodes count the parts, and two answers of the same node give the time left. So ask the
sender once soon after the start:

```bash
mesh dm ask deadbe01 ota --gateway deadbe0a --host 192.0.2.10 --transmit
```

```text
    seed !deadbe02 sending 3/277
...
Next:
  - deadbe01 has sent 3 of 277 parts (1 %), not enough yet for a time left. Ask again in about 1 h:
      mesh dm ask deadbe01 ota --gateway deadbe0a --host 192.0.2.10 --transmit
```

Ask it again some hours later, as every question costs airtime. The hint says when a third one
is worth it, and never sooner than after 15 minutes:

```bash
mesh dm ask deadbe01 ota --gateway deadbe0a --host 192.0.2.10 --transmit
```

```text
    seed !deadbe02 sending 48/277
...
Next:
  - deadbe01 has sent 48 of 277 parts (17 %), about 25 h more at 9.0 parts per hour. Ask again in about 3 h:
      mesh dm ask deadbe01 ota --gateway deadbe0a --host 192.0.2.10 --transmit
```

The receiver has its own count. It is another node, so there is no need to wait 60 s first:

```bash
mesh dm ask deadbe02 ota --gateway deadbe0a --host 192.0.2.10 --transmit
```

`progress` puts both ends together. It reads the stored answers and sends nothing, so run it as
often as you like:

```bash
mesh dm progress deadbe01
```

```text
!deadbe01, by its last answer to !ota, stored 2026-12-29 19:00:00 UTC, 1 min ago:
  image it holds: 2.8.4.2612281054, installed, 277 of 277 parts (100 %)
  image it sends to !deadbe02: sending, 48 of 277 parts (17 %)
    About 25 h left at the newest answer, 1 min ago, at 9.0 parts per hour: by 2 answers over 5 h.
Transfer !deadbe01 -> !deadbe02, asked for 2026-12-29 13:45:00 UTC; not known to be over:
  sender !deadbe01: 48 of 277 parts (17 %) confirmed, stored 2026-12-29 19:00:00 UTC, 1 min ago
  receiver !deadbe02: 49 of 277 parts (17 %) there, stored 2026-12-29 19:00:36 UTC, 1 min ago
    No estimate: a rate needs two answers that count parts, and there is one. Ask again in about 1 h: `mesh dm ask deadbe02 ota --gateway GW --transmit`.
```

The time left is a guess from the parts so far: [what it leaves
out](commands.md#following-a-transfer). Every transfer mesh noted, with the same estimate:

```bash
mesh dm seed-status
```

#### When it is done

It is done when that line says `verified`:

```text
    seed !deadbe02 verified 277/277
...
Next:
  - !deadbe02 has the whole image. Before it can be installed there, it has to say so itself. See whether you may ask it, and install it after that:
      mesh dm ask MILL ota --gateway deadbe0a --dry-run
```

The "result" that follows is a private message the sender writes to the gateway at the end. mesh
gets it only while it listens:

```bash
mesh dm listen --gateway deadbe0a --host 192.0.2.10 --for 1h
```

```text
!deadbe01: seed-result/1, 1 message(s), 14:02:11 UTC, stored as deadbe01-20261229T140211Z
  Its transfer to !deadbe02 ended: verified, 277 of 277 parts confirmed.
```

To end it early:

```bash
mesh dm seed-stop deadbe01 --gateway deadbe0a --host 192.0.2.10 --transmit
```

```text
    OK seed stopped
```

### 4. Install and check

The receiver has to say `ready` itself, at most an hour before the install:

```bash
mesh dm ask deadbe02 ota --gateway deadbe0a --host 192.0.2.10 --transmit
```

```text
    OTA ready 2.8.4.2612281054 277/277 seed
```

Wait 60 s, then install. This one asks for the name too:

```bash
mesh dm install deadbe02 --gateway deadbe0a --host 192.0.2.10 --dry-run
mesh dm install deadbe02 --gateway deadbe0a --host 192.0.2.10 --transmit
```

```text
warning: !deadbe02 (MILL) is to install the firmware image it holds, and reboot.
...
Type MILL to install it, anything else to stop: MILL
...
    OK installing, rebooting in a few seconds
...
!deadbe02 answered that it installs the image and reboots. mesh does not see whether that works.
```

`OK installing` only means that it began. (`ALREADY installed` means that nothing is left to
do, `NOT READY` that the image is not complete: ask for `ota` again.) After another minute,
ask what runs now:

```bash
mesh dm ask deadbe02 ver --gateway deadbe0a --host 192.0.2.10 --transmit
mesh fleet firmware
```

The new version in the answer is the proof. More: [Sending a firmware
image](commands.md#sending-a-firmware-image-to-a-neighbour), [Installing a received
image](commands.md#installing-a-received-image).

### Read answers later, or only listen

```bash
mesh dm show deadbe01
mesh dm listen --gateway deadbe0a --host 192.0.2.10 --for 10m
```

`show` reads the stored answers. `listen` stores what nodes send to the gateway, for
example after you asked in the phone app, and sends nothing over the mesh.

## Back up, restore, forget

mesh makes a backup before every change that a command makes to the database. Your own
edits it cannot see, so before you edit the spreadsheet by hand:

```bash
mesh db backup
```

After the edit, always:

```bash
mesh db verify
```

**A wrong edit, or a wrong command?** Go back to the backup from before it. The list
shows the newest first, with the time in UTC:

```bash
mesh db backup --list
mesh db restore <BACKUP>
```

It asks first, and backs up the present file too. Everything recorded after that backup
is gone from the database, not only the mistake.

**The file no longer loads?** Only then use the known-good copy:

```text
data/nodes_db.ods is not a readable ODF spreadsheet: File is not a zip file
Hint: A known-good copy from 2026-12-29T10:37:16Z is available. Run: mesh db restore --known-good
```

```bash
mesh db restore --known-good
```

That copy is not an undo: every command that reads the database renews it (only `mesh next`
does not), so a
mistake that still loads is in it too.

**A node is gone for good?** Archive it. Reports leave it out; its row and keys stay:

```bash
mesh db forget deadbe05
```

No command takes that back: clear the `archived_at` cell of its row in the `Nodes` sheet.

## When it fails

| It says | Do this |
|---|---|
| `Node database not found` | You are in another directory, or setup is not done: `cd` to the one with `.env`, or run `mesh init`. |
| `MESHPROVISION_CONTACT is not set` | Put your own e-mail address or URL in `.env`. |
| `Cannot parse node id: 'Hilltop'` | Use the id, or the whole short name; the long name does not count. The message names the closest node; `mesh db list` shows them all. |
| `There is no config/fleets.yaml` | A fleet needs that file: [create it](#organise-nodes-in-fleets), or leave out `--fleet`. |
| `too_soon` from a `mesh dm` command | Less than 60 s since the last command to that node: wait, then run it again. |
| `target_no_lora_ota` or `build_mismatch` from `mesh dm seed` | Ask both nodes `ver` with `mesh dm ask`, which records what they run; they need the same build. |
| `Multiple serial candidates found` | Add `--port` with one of the ports it lists. |
| `was recorded by mesh adopt and is not yet under template management` | Look at `mesh provision --enroll --dry-run`, then run it without `--dry-run`. |
| `mesh status` exits `7` | A node was not heard, or a source failed: `mesh health` says which and why. |
| `NOT DIRECT` from `mesh dm seed` | The sender does not hear the receiver directly. Wait 60 s, ask the sender `directs`, and choose a receiver from that list. |
| No estimate from `mesh dm progress` | It needs two answers of the same node to `ota`, some time apart, and tells what is missing. |
| `no_fresh_ota_reply` from `mesh dm install` | Ask the node `ota` again, wait a minute, then install. |
| No reply to `mesh dm ask` | The question or the answer may be lost. Wait a minute, check with `mesh status` that the node is heard, then ask once more. |

Permission denied on a port, Bluetooth pairing, an unreachable host and more:
[Troubleshooting](troubleshooting.md).
