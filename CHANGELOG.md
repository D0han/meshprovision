# Changelog

All notable changes to this project will be documented in this file.

The format is based on [Keep a Changelog](https://keepachangelog.com/en/1.1.0/),
and this project adheres to [Semantic Versioning](https://semver.org/spec/v2.0.0.html).

## [Unreleased]

### Added

- A node of the database can be named by its short name wherever a command took its id: `mesh dm show
  HILL`, `mesh probe HILL --gateway BASE`. mesh says on STDERR which node that is. What reads as an id
  stays an id. A name that two rows have, archived ones included, or that only an archived row has is
  refused with exit code 2 and the ids. A node that may not be in the database yet (`mesh fleet add`, the
  new id of `mesh db renumber`, `mesh adopt --node-id`) is still named by its id only, and so is every node
  of `mesh dm seed`, `seed-stop` and `install`, which are about firmware, and the node of `mesh db forget`,
  which no command takes back.
- `mesh dm import`, `show`, `progress` and `listen`, `mesh remote diff`, `mesh status --node`, `mesh health` and
  `mesh network impact` say on STDERR when an id is not in the database but a node comes close. A short name such as
  `be01` reads as an id, so a reply could be stored under a node that does not exist without a word.
- The commands that `mesh next` and the `Next:` lines suggest name a node by its short name, if no other
  row has it, it does not read as an id and it needs no quotes; otherwise by the id as before. A node you
  typed as an id stays as you typed it. `--json` keeps the ids.
- `mesh probe NODE --gateway GW` asks a node over the radio, through the connected gateway, for its
  node info, position and telemetry, with `--trace` for the route, and `!ver` of a build with LoRaOTA.
  Any node in the database can be asked. Without `--transmit` it only shows the requests and their
  airtime, which counts against the same budget as `mesh dm`. It shows the answers and what proves that
  they are the node's own. An answer
  with another key than the recorded one is an alert with exit code 5. `--json`. Node info,
  position, telemetry and `!ver` were tried on real nodes, the route against a simulated gateway.
- `mesh probe` takes several nodes, or `--fleet NAME`. They are asked one after the other over one
  connection, 30 s apart. All must be allowed, and all together must fit into the hour's airtime, or
  nothing is sent; `--max-nodes` is 5 by default. The end is a table with each node's exit code, and the
  highest one is that of the run. After Ctrl-C the nodes that were done are recorded. With several nodes `--json` is
  one document with a list `results`. This was tested against a simulated gateway only.
- `mesh probe` of several nodes or a `--fleet` with `--ver` sends `!ver` only to the nodes that can answer it.
  For each of the others a note names the node and the reason, and it is asked for the rest. The run is
  refused only when nothing is left to ask. One node with `--ver` is refused as before.
- When nothing comes back from a node, `mesh probe` says once what that may mean, and whether the gateway
  had heard the node in the 2 hours before.
- `mesh probe` leaves node info out when this gateway asked the node in the last 12 hours and the
  node got that, because the firmware may not answer again. `--force-node-info` asks all the same;
  firmware up to 2.8.3 then begins the 12 hours again.
- `MESHPROVISION_GATEWAY`, with `MESHPROVISION_GATEWAY_HOST`, `_PORT` or `_BLE_ADDRESS`, saves typing the
  gateway and its address for `mesh probe`.
- `mesh next` names nodes that `mesh probe` could ask: their row lacks a name, the hardware model or the
  position, nothing ever confirmed it, or a connected device heard something else.
- `mesh probe` writes the answers to the node's database row: names, hardware model, role, position, and
  with `!ver` firmware version, build and bootloader version. They replace what you typed there, and
  each change is listed with its proof, also in `mesh db learned`. `--no-record` only shows them;
  `MESHPROVISION_NO_AUTO_RECORD=1` does not stop it. A rounded position never replaces a more exact one
  around it, a recorded key is never replaced, and with a key conflict nothing is written. A first key is
  recorded only when the gateway had the same one before; if the gateway has another one, or it is another
  node's, that is a key conflict too. `--json` has `recorded`, `not_recorded` and
  `left_out`. `mesh db learned --json` has the new key `proof`.
- **Behaviour change: `mesh status`, `mesh health` and `mesh network` now write to the database.**
  When loranet.pl or lorastats.pl has a newer firmware version of a node than its row, or a hardware
  model where the row has none, they record it and print a line `recorded: ...`; before, they only
  read the database. They make no further request. A website never replaces what the node itself
  said later, and a value without a time only fills an empty cell. A cell you corrected stays as it
  is until the website says something new, and another hardware model is only reported. Nothing is
  written while LibreOffice has the file open. Names, role and region are never written: one line
  says how many nodes differ. A busy or broken database changes neither the report nor the exit
  code. `--json` has the new keys `recorded`, `not_recorded` and `differs`; the others are as
  before. To keep these commands read-only, for example in cron, use `--no-record` or
  `MESHPROVISION_NO_AUTO_RECORD=1`, which switches off the recording of `mesh dm` too. See
  `docs/database.md`.
- `mesh db scan` connects to a device, such as your gateway, and compares the database with the list
  of nodes that device has heard. It sends nothing over the radio and writes nothing to the device.
  It records what the device runs itself, and the hardware model of a node it heard where the row has
  none. Other names, another role or model are shown and listed by `mesh db learned --differs`; another key
  than the recorded one, or one of our keys under another id, is a warning. `--dry-run` and
  `--no-record` write nothing; `--json`. `mesh next` has a new `kind` `database`: it names the
  command when mesh noted no news of your nodes for 14 days, and `stored` has the new key
  `compared_at`. `docs/database.md` has one table of what updates the database, and from where.
- **Behaviour change: an answer to `ota` updates the database too.** When it calls a whole image
  `installed` that is newer than the recorded version, and that was built after that version was seen
  or was on its way since, `mesh dm ask --transmit`, `listen` and `import`
  write that version to `firmware_version`, under the same rules as for `ver`; before, only a `ver`
  reply was recorded. It is left out when another version may run, as after flashing over
  USB (`image_in_doubt`, listed by `mesh db learned --differs`, or `image_left_over`), and for a hub
  (`hub_image`). An image that is only received, checked or ready, `OK installing`
  and the result of a transfer change nothing. `mesh dm record` and `mesh next` go by both kinds of
  reply, `--record` is accepted for `ota`, and `mesh dm show` says at its end what is not in the
  database. A node that answers to `ota` although its recorded build has no LoRaOTA is named in a
  `note:` and in `mesh db learned --differs`. `--no-record` and `MESHPROVISION_NO_AUTO_RECORD=1`
  switch it off.
- `mesh db learned` lists what mesh changed in the database by itself, from websites and from nodes'
  answers, with time and source; `--differs` lists where a website says something else and mesh does
  not write it. `--since`, `--json`; offline and read-only. `mesh next` names a website's
  version that was left out because the node answered later.
- **Behaviour change: the database follows what nodes answer.** A `ver` reply that `mesh dm ask
  --transmit`, `mesh dm listen` or `mesh dm import` stores now updates `firmware_version`,
  `build_env` and `bootloader_version` of the node's row by itself, without a question, and prints a
  line `recorded: ...` for each change. Before, that took `--record` and a confirmation. A reply is left
  out, and mesh says why, when it is not surely the node's own, cannot be read in full, is older than
  the row or another reply, or is dated in the future. A busy or broken database is no error: the reply
  is stored, and the new offline `mesh dm record NODE` (with `--dry-run`) writes it later. To switch it
  off use `--no-record` or `MESHPROVISION_NO_AUTO_RECORD=1`. `--record` and `--yes` are still accepted;
  `import --record` no longer exits `3`, `4` or `5` when the row cannot be written, so a script that needs
  to know reads the new key `not_recorded` in `--json` or runs `mesh dm record`. `mesh next` names that
  command for a stored reply that differs from its row. See `docs/database.md`.
- `mesh next` lists what to do now over the whole setup, the most urgent first, each with why and
  the command to copy: setup files that are missing or do not load, running and ended transfers,
  images that wait to be installed, critical nodes not heard lately, nodes behind, nodes in no fleet
  and admins without a key. It goes by what is stored, says how old that is, asks no node and no
  website and writes nothing, not even the known-good copy of the database. A command of `mesh dm` is
  named only when its own plan allows it. `--all`, `--fleet`, `--json`; exit code `0`, or that of the
  error when a file of the setup does not load.
- `mesh dm progress NODE` shows how far a firmware transfer is, from the stored answers and without
  the radio: the parts and percent at both ends and, from two answers to `!ota`, the parts per
  hour and about how long it still takes. It says how old the newest answer is, how many it rests
  on, and what it left out: answers from before a restart, about another image or from when the node
  sent at another share of airtime, and those dated in the future. It gives no time while the
  answers are too close, have fewer than 5 new parts between them or have no count yet. The hints after
  `mesh dm ask NODE ota` and `mesh dm seed-status` (with a new key `estimate` in `--json`) give the
  same estimate and say when to ask again. It replaces the one that counted from the `seed` command.
- `mesh dm seed` and `mesh dm install` warn of a downgrade: when the image is older than what the
  node that gets it runs now. The warning names both versions, where mesh has them from and how old
  that is. It is in `--dry-run`, in the hint after it and before the question, and is a note
  (`image_older`), not a refusal: the name still has to be typed. `image_same` says that there is
  nothing to gain, and `image_age_unknown` which version is missing and how to get it.
  When an answer to `ota` says `installed` for another version than the row or `ver`, and nothing shows
  that it was installed later, mesh goes by the row or `ver` and says that the sources disagree;
  `mesh next` then says to ask `ver`, and names no transfer to bring that node up to date before
  that or a later website report settles it. `mesh next` compares in the same way, says when
  no sender holds a newer image, and says how old what is stored is when that is over a day.
- `mesh dm seed` warns when the sending node's own list of direct neighbours, at most 24 h old,
  does not have the receiver, as the node then refuses (`NOT DIRECT`). It is a note
  (`target_not_listed`), not a refusal, in `--dry-run` and before the question.
- `mesh dm seed`, `seed-stop` and `install` know what the node answers, by the fork's source:
  `result` in `--json` is `ok`, `already`, `no_image`, `busy`, `not_direct`, `bad_id`,
  `none_running`, `already_installed`, `not_ready`, `not_supported` or `unknown` (see `docs/commands.md`). Only
  the `OK ...` text of the firmware, with flags or without, counts as started, stopped or
  installing. When the node declines, mesh says why, notes nothing and names what to ask next. Only
  after `BUSY` does the note stay, until an `!ota` answer shows that no transfer runs. An
  install is refused after `NOT READY` or `ALREADY installed` until a new `!ota` answer. The message a node sends by itself
  when a transfer has ended is recognised, by `mesh dm listen` too, and ends the transfer's
  note, as does a failed state in an answer to `!ota`. `mesh dm import` takes the answers to
  `seed`, `seed-stop` and `install`, and `seed-status --json` has the `state` a transfer ended in.
  A mode suffix and flags that a build adds to the lines about a transfer are read too, and a
  transfer at another share of airtime than the usual 2 % is reported as such. In JSON, the fields
  `node_ready`, `seed_percent` and `seed_times` are gone: `node_phase`, `seed_airtime_percent` and
  `seed_repeat` replace them.
- `mesh dm listen` ignores a message encrypted with another key than the one recorded for its
  sender, as `mesh dm ask` does, and counts it under that reason.
- A [cookbook](docs/cookbook.md): the usual jobs step by step, from first setup to a
  firmware update over LoRa, with real output. The README starts with "Which command do
  I use?". A test checks that every command shown there exists.
- Errors name what you probably meant: a node typed by its name, or an id that is not in
  the database, is answered with the closest nodes, and a mistyped `mesh dm ask` command
  with the closest command. Nothing is done to a guess. With several serial ports and
  nobody to ask, the message lists them, and empty `mesh db list`, `mesh fleet list` and
  `mesh status` say how to add a node. The main `dm`, `fleet` and `ota` commands have
  examples in `--help`, and `mesh admin bootstrap` ends with `Next:` too. Exit codes, STDOUT and
  `--json` are unchanged.
- Commands say what to do next: a block `Next:` at the end of STDERR with up to
  three commands to copy, built from what just happened and from the ids and options
  you typed. For example, `mesh dm ask NODE ota` leads to `mesh dm install NODE`
  only when mesh would allow it. STDOUT does not change, and with `--json` there are
  none. `mesh --no-hints ...` or `MESHPROVISION_NO_HINTS=1` switches them off (see
  `docs/commands.md`, Next steps). A bare `mesh` and `mesh --help` now end with where to
  start.
- `mesh dm install NODE --gateway NODE --transmit`: make a node of the nightly fork
  install the firmware image it received over LoRa (`!install`; see
  `docs/commands.md`, Installing a received image). **The node reboots**, and a failed
  install may need a site visit: a documented, narrow exception to "firmware updates
  are a site visit". It is refused unless NODE's newest stored answer to `!ota` is at most an
  hour old, was stored after the last install on NODE, and says `ready` with every
  part there, and for 10 minutes after that install. It shows that answer in full and asks you to type NODE's short name
  at a terminal, before anything is opened; no option, variable or pipe answers that. mesh does
  not check the result: ask for `ver` after a minute. `--dry-run` works too. Not yet
  tried on a real node with mesh. An older mesh counts these stored replies as unusable.
- `mesh dm seed NODE TARGET --gateway NODE --transmit`: make a node of the nightly
  fork send the firmware image it holds to a direct neighbour over LoRa (`!seed`; see
  `docs/commands.md`, Sending a firmware image to a neighbour). **The node then
  transmits 2 % of the time, 72 s per hour, for hours to days**: twice what mesh
  allows its own commands, as a documented exception. So it asks you to type the
  receiving node's short name at a terminal, before anything is opened; no
  option, variable or pipe answers that. It refuses nodes of different or
  unknown builds or without LoRaOTA, two nodes on the same version, and a second
  transfer while one is noted as running. It installs nothing. `mesh dm
  seed-stop NODE` ends a transfer (`!seed stop`), and the offline `mesh dm
  seed-status` shows the ones started. The command is sent, charged and answered
  as with `mesh dm ask`; both have `--dry-run` too. Neither the hour's airtime budget nor
  a busy node holds `seed-stop` back, but it is charged. An older mesh does not show these stored replies, and
  counts them as unusable.
- `mesh dm ask NODE ver|help|ota|directs --gateway NODE --transmit`: send the command over
  the gateway's radio and wait for the reply (see `docs/commands.md`, Sending a
  command). **This puts real packets on a shared radio channel.** After the
  offline rules, it connects to the gateway, normally with `--host`, and refuses
  when that is another node, when its key or the one it holds for NODE is not
  the recorded one, or when its own region or preset is outside the model. The
  airtime is charged to a journal before sending and never taken back; if that
  cannot be written, or the connection was made again after the checks, nothing
  is sent. Not available without POSIX file locks. The command is sent once,
  encrypted to NODE's recorded key, and never repeated by mesh. Only texts under
  that key count as the reply, which is stored for `mesh dm show`. Exit code 0
  when a reply came, else 5. `directs` is answered in pages: three are charged
  before sending and up to three further ones afterwards; mesh waits until all have come
  or none has for 20 s, at most 60 s past the deadline, and names the missing
  ones. All but `help` were tried on a real gateway.
- `mesh dm listen --gateway NODE [--for 10m]`: connect to a node of yours,
  normally with `--host`, and store the replies other nodes send to it (see
  `docs/commands.md`, Listening for replies). Only private, PKI-encrypted texts
  to the gateway from nodes in the database, received since it started, are
  stored; other packets are counted by reason, and named with `mesh -v`.
  Ctrl-C keeps what was received. The summary warns when the connection had to
  be made again, as another program may then have got the replies. It sends
  nothing over the mesh. A reply it
  stores has no `command` (`null` in `mesh dm show --json`); an older mesh
  counts such a file as unusable and does not show it. Not yet tried on a real
  gateway.
- `mesh dm ask NODE ver|help|ota|directs --gateway NODE --dry-run`: an offline
  estimate of what an admin command to a node on the nightly fork would cost
  each relay, and whether it would be allowed (see `docs/commands.md`, Planning
  a command). Uses the model and rules of `mesh remote diff`, and also refuses
  a node not recorded as running the fork or without a recorded public key,
  `ota` for a build without LoRaOTA, a command under 60 s after the last one to
  that node, and more than 36 s of relay airtime for all commands of an hour. Exits 5 when refused; `--json`
  prints it as a document. It sends nothing.
- `mesh dm import`, `show` and `fixture`: keep the replies a node on the
  nightly fork gives to the admin commands `!ver`, `!ota`, `!directs` and
  `!help`, pasted from the phone app (see `docs/commands.md`, `mesh dm`). mesh
  reads their formats, for `!ota` also every state of an image and the lines about a
  transfer to or from another node (a plain `sending 5/277` was not read before), and for `!directs` both forms seen, and
  always keeps the raw text; a line or a reply it does not know is shown as such, not guessed at and no error.
  `fixture` writes a copy with node ids and known names replaced, to read before
  sharing. Offline: mesh sends and receives no message.
- `mesh ota inspect FILE`: check a signed LoRaOTA seed package (the
  `...-ota-seed.zip` of the nightly fork's site) before spending airtime on
  it (see `docs/commands.md`, `mesh ota`). It verifies the package's checksums
  and its signature against the public keys in the `Keys` sheet, and names the
  signer and the nodes that list that key. Exits 0 when a key in the sheet
  signed it that at least one active node lists as an admin key, 6 when not
  (the report says why), 2 when the file is no such package or is
  damaged; `--json` prints it as a document. Offline and read-only: it
  flashes nothing and never asks for or reads a private key.
- `mesh fleet firmware`: each active node's build, firmware version (the
  nightly fork's or upstream), bootloader and LoRaOTA support, and whether it
  is behind (see `docs/commands.md`, Firmware report). Only fork versions are
  compared, by the date and time they end in, with `--latest VERSION` or else
  the newest one in the database. `--fleet NAME` (repeatable) limits the
  report; `--json` prints it as a document. Database only: it contacts no
  node and no website, and exits 0 also when nodes are behind.
- Watch levels take effect (see `docs/commands.md`, Watch levels). A node's
  level is its `watch` cell, else its fleet's `watch` in `fleets.yaml`, else
  `normal`. `critical`: `mesh status` also exits 7 while the node is only
  stale, and in `mesh health` the warnings for silence, silent hours, low
  battery, boots and a single gateway are `crit`. `quiet`: the node is shown,
  but its state never changes the exit code of either command, and it does
  not count in other nodes' importance. Failed sources count as before. The
  nodes in the `--json` of both commands get a `watch` key when a reported
  node is critical or quiet. `mesh fleet set --no-watch` empties the cell,
  and the warning of `mesh fleet add` about exit codes follows the level.
  Without a watch value and a fleet nothing changes.
- `mesh status`, `mesh health` and `mesh db list` by fleet (see
  `docs/commands.md`, `mesh status`, Fleets). `--fleet NAME` (repeatable)
  limits them to a fleet's nodes; an unknown name is refused with exit code
  2, naming the known ones. When a shown node is in a fleet the tables get a
  `Fleet` column and the nodes in `mesh status --json` and `mesh health
  --json` a `fleet` key. A managed node's expected interval, and so when it
  is stale or offline, and its modem preset come from its own fleet's
  settings. A fleet that `fleets.yaml` does not define, or a missing or
  invalid file, is a warning in these commands. Without fleets nothing
  changes.
- `mesh provision` by fleet (see `docs/commands.md`, Provisioning by
  fleet). A node gets the template with the settings of its fleet in
  `fleets.yaml` over it: the fleet `--fleet` names, else its row's.
  `--fleet` is recorded when the run succeeds. New `--short-name` and
  `--long-name` name the node (4 and 24 bytes at most); a `names: manual`
  fleet needs them for a node without recorded names (exit code 5), and
  `--rename` leaves its names alone. A node of a `manage: false` fleet is
  refused (exit code 5), also with `--enroll`, and `mesh peers` and the
  `sync_peers` step no longer send it to other devices; a favorite they
  already have stays. An unknown fleet is refused with exit code 2: also a
  row's, when `fleets.yaml` is missing or does not define it, and `mesh
  peers` then warns of the node and does not send it. `mesh peers --apply`
  is refused on a device of a `manage: false` fleet, or of one defined
  nowhere (exit code 5). `mesh admin bootstrap` follows the row's fleet
  too. For a node in no fleet the plan is unchanged.
- `fleets.yaml`, an optional file beside the template that says what each
  fleet is (see `docs/configuration.md`, Fleets): whether mesh manages its
  nodes, whether their names come from the patterns or from you, their
  default watch level, and in `set` the template settings that differ.
  `admin_nodes`, `security` and `version` cannot be set per fleet. `mesh
  template validate` checks the file and the template of every fleet
  (`--json`: `fleets_path`, `fleets`), `mesh db verify` warns of a fleet the
  file does not define, of a template-managed node in a `manage: false`
  fleet and of a file that does not load, and `mesh fleet list` shows what
  the file says (`--json`: `fleets_path`, and `managed`, `names`, `watch`
  per fleet).
  Without the file, `mesh db verify` warns once if active nodes have a
  fleet, with their number and the expected path; nothing else changes in
  these commands. An example ships as
  `examples/fleets.example.yaml`.
- Fleets: a name that groups nodes, and a watch level per node, in new
  `fleet` and `watch` columns of the `Nodes` sheet (see `docs/commands.md`,
  `mesh fleet`). `mesh fleet list` counts each fleet's nodes, `mesh fleet
  add` creates an observed row for a node you cannot connect to (a
  friend's, say), and `mesh fleet set` changes the two values on any number
  of nodes; `mesh db list --json` has both. A cell that
  holds anything else is kept and reported (`unrecognized_value` in `mesh db
  verify`), and never stops the database from loading. An older database
  loads with the columns empty and the next save adds them; an older mesh
  reads a database that has them, but refuses to write it unless run with
  `--discard-extra-content`, which drops them.
- Firmware build facts (see `docs/commands.md`, Device facts). `mesh
  provision` and `mesh adopt` record the build name the device reports
  (`MyNodeInfo.pio_env`) and its bootloader version in new `build_env` and
  `bootloader_version` columns of the `Nodes` sheet, and keep them when a
  device reports none; a third new column, `lora_ota`, says what that
  build can do with firmware updates over LoRa (`node`, `hub` or `none`;
  derived, never typed). `mesh adopt` prints a `firmware build:` line;
  `--json` of both, and of `mesh db list`, has the three fields. An older
  database loads with the columns empty and the next save adds them. An
  older mesh reads a database that has them, but refuses to write it
  unless run with `--discard-extra-content`, which drops them.
- Docs: "My node changed id after upgrading to 2.8" in
  `docs/firmware-compatibility.md` (see it, move it, fix the template), with
  a pointer from `docs/troubleshooting.md` and the README's command table.
- `mesh status` and `mesh health` name a node the stored `mesh network` key
  data hears on its firmware 2.8 key-derived id, below the table (status)
  or the `Keys:` line (health): ``!OLD NAME: now !NEW on firmware 2.8; run
  `mesh db renumber OLD` ``, at most three, then how many more; a move that
  command would refuse says why instead (as `mesh db renumber` without
  arguments does). Read from what is stored, never fetched for it; exit
  codes unchanged. `--json` adds `renumber` (status: top level; health: in
  `keys`; each with `refused`, also in the list's `candidates`).
- `mesh db renumber` without arguments lists the nodes to renumber: our rows
  whose recorded key the stored `mesh network` key data heard on the id
  firmware 2.8 derives from it, each with the `mesh db renumber OLD` to run
  (or why the guards would refuse it), and says when the key data is
  missing, unreadable or over a week old (then `Nothing known to
  renumber`, not `Nothing to renumber.`). Offline, read-only; `--json`.
- `mesh db renumber OLD` without `NEW`: the new id is the one firmware 2.8
  derives from `OLD`'s recorded public key (or its pending keypair), so the
  id a node came back under after an upgrade need not be looked up by hand.
  The confirmation names that evidence; `--json` adds `derived_from`.
  Refused when `OLD` has no key to derive from, when its recorded key and
  pending keypair disagree, or when it is already at its key-derived id.
  An `OLD` with no row (often the new id, or a node already moved) names
  `mesh db list` and the list. `mesh db --help`, `mesh status --help` and
  `mesh health --help` say how a renumbered node is found.
- `mesh network keys` with two or more regions adds an `Across regions:` section
  (and `cross_region` in `--json`, each finding with the per-region fields
  and its `regions`): the regions' sightings pooled, so one key
  on ids in several regions is one finding naming every id and its regions,
  and an id heard with one key in one region and another in the next is a
  *key changed* finding.
- Mesh key check (see `docs/commands.md`, Mesh key check). `mesh provision`,
  `mesh admin bootstrap` and `mesh adopt` look the device's public key up in
  the key data `mesh network` stored for our regions and report a
  migration, a hand-over, an ambiguous case or a clone (another node id
  holding the key and heard at the same time). Before, only our own `Keys`
  sheet was compared, so a clone outside the fleet went unnoticed. New
  plan warning `mesh_key_elsewhere`; `--json` adds `mesh_key_check`; new
  `--no-fetch` on all three (unrelated to adopt's `--no-lookup`). `mesh
  health` adds a fleet `Keys:` line and `keys`/`key_notes` in `--json`;
  its exit code is unchanged. `mesh network keys` adds a coverage line
  (`coverage` and `stale` in `--json`).

- Device facts (firmware 2.8; see `docs/commands.md`, Device facts). The
  node's hardware id (`MyNodeInfo.device_id`) is recorded in a new
  `device_id` column of the `Nodes` sheet (an older database loads with
  it empty; the next save adds it; a column of the operator's own in that
  slot of an older database stays extra content, never read as
  `device_id`) and kept when a device reports none.
  It ties a node whose key changed, and so its id on firmware >= 2.8, to
  its row: `mesh provision` and `mesh adopt` refuse it like a renumbered
  node (exit code 5) and name `mesh db renumber OLD NEW --force`; one
  that holds the pending keypair of an interrupted key write is refused
  for that instead, and the hint leaves out `--force` (the keypair proves
  the key). A key match on other hardware says it may be a clone; a
  changed hardware id under the same node id is the new
  `device_id_changed` plan warning (an adopt warning too); the verify
  stops when the reconnect reaches other
  hardware; `mesh db verify` reports one hardware id on two active rows
  (`duplicate_device_id`). `--json` adds `plan.device_id` and adopt's
  `device_id`.
- The firmware's client notifications (typed refusals such as
  `LORA_REGION_REQUIRES_LICENSE` or `LOW_ENTROPY_KEY_RESTORE_REJECTED`
  from 2.8.3; untyped before) are printed during `mesh provision`,
  `mesh admin bootstrap` and `mesh adopt` (`device notification:` lines,
  before the plan and after the verify, and, without `--json`, once more
  as the run's closing list), scrubbed of key-shaped text, and added to
  `--json` as `device_notifications`: all of them in adopt's document and
  bootstrap's second document; `mesh provision --json` stays one document
  printed before anything is written, so it holds only those received
  before the plan, and the later ones are on STDERR only. A run keeps the
  first 100; any more are only counted, in one `... and N more device
  notification(s), not kept` warning (in adopt's `warnings`; on STDERR
  for provision and bootstrap, `--json` or not).
- Firmware 2.8's own region -> preset table (`FromRadio.region_presets`)
  is read: differences from this build's table are the new
  `region_table_mismatch` warning (`region_table_differences` in
  `--json`: `plan.region_table_differences` for `mesh provision`, top
  level in `mesh adopt`'s document), and a template region the device does not offer, or a preset
  its region does not run, is refused before anything is written.
- A template region the board's radio cannot tune is refused: 2.4 GHz on
  a sub-GHz-only board (`RAK4631`, `HELTEC_V3`, `HELTEC_WSL_V3`,
  `HELTEC_MESH_NODE_T114`, `T_ECHO`, `TBEAM`, `TRACKER_T1000_E`), sub-GHz
  on `BETAFPV_2400_TX`. Other boards are not checked.
- `--discard-extra-content` on every command that writes the database
  (`mesh provision`, `mesh admin bootstrap`, `mesh admin import`, `mesh
  adopt`, `mesh db forget`, `mesh db renumber`): instead of refusing a
  database holding content mesh does not keep, the command first copies the
  file as it is into its backup directory (pruning nothing), warns what its
  save will delete and where the copy is, and its save then deletes it.
  `--json` reports `discarded_extra_content` (`null`, or `places` and
  `backup`). The refusal's hint names the flag.
- `mesh remote diff --dry-run NODE`: an offline estimate of what reading a
  node's configuration over the mesh would cost and whether it would be
  allowed. It sends nothing and opens no device or network connection: it
  reads the template, the database and the node's local health history,
  and prints the planned requests, each request's deadline and the longest
  run for every link count the hop limit allows, the airtime the gateway,
  each relay and the node would spend in one rolling hour (judged at
  contention window 7, with window 8, strong links at SNR 10 to 15 dB, shown
  as the worst case), and the
  rules that refuse the read (exit code 5): a node not template-managed or
  below firmware 2.7.0, a full diff on `LONG_MODERATE`/`LONG_SLOW`,
  `--section security` below firmware 2.8.0 (a full diff leaves
  `security` out there, with a note), a gateway whose key the node does not
  list, a busy node, or one relay's cost over a polite share of 36 s per
  rolling hour. There is no live remote read and no remote write; without
  `--dry-run` the command exits 2 before reading anything.
- `mesh health` shows how an active template-managed node differs from its
  database row (short and long name and role from the node's newest node
  info, hardware model from `mesh status`'s sources), from data it already
  collects, with no request and no contact with the node: a count in the
  table caption, a list in the detail, `drift` in `--json` (also in `mesh
  status --json --detail full`). It ignores values heard more than 7 days
  ago or not more than 5 minutes after the row's last update, and rows
  `mesh adopt` records. It never changes the verdict or the exit code.
- `mesh provision` warns (`name_matches_active_row`) when a node it does
  not know (FOREIGN) has the short or long name of an active database row,
  naming the row; factory-default names are not compared. On firmware 2.8 a
  node that lost its key comes back under a new id with a new key, so only
  its names tie it to its row: the warning names the `mesh db renumber OLD
  NEW --force` to run instead of enrolling it as a second node, which left
  the old row, and any admin reference to its key, in place.
- `mesh provision` warns (`primary_name_moves_slot`) when the device's
  primary channel name puts a preset with two frequency slots
  (`LONG_MODERATE` or `LONG_SLOW` in `EU_868`) on the other slot than an
  unnamed primary does, so that the node and the preset's other nodes
  cannot hear each other, unless `lora.channel_num` (in the template, else
  on the device) picks a slot itself.
- `mesh network graph` adds loranet.pl's neighbour lists (what a node
  reported hearing) apart from the observed graph: only reports made in the
  window between two nodes the graph already has, as `loranet_neighbor`
  edge evidence. The observed measures are unchanged; what the lists change
  is reported separately (a cut vertex they bypass, our nodes' paths with
  them, `with_loranet` in `--json`), with one more "Not claimed" line. Same
  single loranet download as `relays`; `--no-fetch` and a failure as there.
- `mesh network relays` shows each attributed relay's device health from
  loranet.pl (a **Device** column: battery or `ext` for external power,
  voltage, uptime, channel utilization, with the metrics' age when over a
  day), notes `rebooted <1h ago`, `battery low` and `not in loranet`, and a
  `device` object per row in `--json`. One loranet download per run, through
  the HTTP cache `mesh status` uses; `--no-fetch` asks loranet nothing and
  says so; a failed download keeps the table and exits `7`.
- `mesh db renumber OLD NEW`: moves a node's database row to the id its
  firmware now reports. Firmware >= 2.8 derives a node's id from its public
  key (`crc32(public key)`), so a node upgraded from 2.7, or one whose key
  changed, comes back under a new id. Moves the row (noting the old id and
  the date in `notes`), its key rows, every admin key reference to them, its
  pending-keypair file and its region memo entry; the health history stays
  under the old id. `NEW` must be the id derived from the recorded public key
  (held by no other node row) or from a pending keypair, unless `--force`;
  `NEW` must be free (no row, key rows or pending keypair) and not
  reserved, and `OLD` not archived, always.
  `--yes`, `--json`.
- `mesh provision`, `mesh admin bootstrap` and `mesh adopt` recognise a
  database node that firmware >= 2.8 renumbered: when the id a device
  reports has no row but is the id derived from exactly one live row's
  recorded public key, or from the pending keypair an interrupted run left
  for a row that still exists (which the device holds), they refuse before
  writing anything (exit code 5) and name the `mesh db renumber OLD NEW`
  command to run first. Such a node used to be treated as FOREIGN (and
  `mesh adopt` recorded it under a second row). `mesh provision` recovers a
  pending keypair the device holds whose id has no row (an interrupted
  factory provisioning) for the new id; a node with a row of its own only
  ever uses its own pending keypair.
- `mesh network graph`: a relay graph of the region (direct, last-hop,
  first-hop, traceroute and neighbour-report edges, with their evidence;
  MQTT joins every gateway) for single points of failure, with the observed
  measure (nodes whose only first hop seen was one relay) and the inferred
  one (cut vertices toward MQTT, counting only nodes with at least 20
  receptions as cut off) labelled apart, our nodes' vertex-disjoint paths to
  MQTT next to their observed first hops, and what the graph does not claim
  printed every time. `--json` includes every edge for other graph tools.
- `mesh provision` warns (stderr, before the apply confirmation, without
  blocking) when the node about to be written and rebooted carried traffic
  others depend on: impact level `medium` or `high` in the last 24 hours of
  a region `mesh network` stored at most 48 hours ago. Offline (the store
  only), silent on `--dry-run`, for an empty plan or without recent data;
  `--yes`, `--json` and the prompt are unchanged.
- `mesh network impact [NODE]...`: what depends on our nodes, or on any node
  (ours or not), over `--days` (default 1): the region's relayed receptions it
  carried (only when its relay byte resolves to it; otherwise the output says
  what the byte resolves to), the origins and gateways that got at least half
  of their relayed receptions through it, the nodes it was the only first hop
  of, the packets only it relayed, the nodes it was mostly the only MQTT
  uplink for, and an impact level (`high`/`medium`/`low`). Without `NODE` it
  also sums up our nodes together (carried, possibly carried through
  ambiguous bytes, outsiders relying on us at 50 % and 80 %). Every share is
  of receptions at gateways by last hop, and is printed with that caveat.
- `mesh network relays`: the relays that carry our nodes' packets but are not
  ours, in the regions our nodes live in (or `--region`), over `--days`
  (default 1). Each relay byte is resolved to a node by comparing the SNR and
  RSSI its relayed receptions arrive with to each candidate's own direct
  receptions, labelled `high`, `medium` (also when learned `high` within the
  last week) or `ambiguous` (candidates named, never one node). Per relay: its
  share of our relayed receptions, which of our nodes use it as their only
  first hop, its share of the region's relayed traffic, the gateways relying
  on it, its last-seen time and identity gaps. `--all` lists every relay of the
  region, `--limit N` caps the rows, `--json` lists all.
- `mesh network keys`: a network-wide key scan of the lorastats regions our
  nodes live in (or `--region`). Every public key a node advertises in its
  unencrypted node info is recorded as a 64-bit digest (never the key) with
  the weak-key audit's verdict, and reported when it is one of our database
  keys on another id, another key on one of our ids, weak, shared by several
  ids (a clone heard at the same time, a hand-over, or a firmware 2.8 id
  migration) or changed. Our key on its derived id counts as a migration
  only when our node was heard before that id (in what is stored, the last
  30 days, whatever `--days`); when our node was not heard at all it stays
  critical, naming the `mesh db renumber` command in case it moved. Exit
  code 6 only for a critical finding involving one of our nodes. `--days`
  (1-30, default 30), `--region`, `--no-fetch`, `--refresh`, `--json`. The
  `mesh network` group fetches a region's raw packets at most once every 15
  minutes, from `since=` once fetched (about 0.6 MB per hour), and its node
  list at most hourly, and keeps hourly counts for 30 days in `network/` in
  the cache directory (bounded, atomic, owner-only). A fetch time stored
  while the clock was set ahead does not void those intervals: the next
  fetch replaces it. Two runs never fetch a region's raw packets at once:
  one that finds another fetching it says so and shows what is stored
  (`--json`: `refresh.busy`).
- `mesh status` marks a node that uplinks its own packets over MQTT with a
  trailing `@` after its Seen By counts (green within a day, dim up to 30
  days, none beyond); `--json` gains `self_uplink_seen`.

- `mesh status --expected-interval HOURS` (up to 48) sets every reported
  node's expected interval instead of learning it; `0.5` gives the fixed
  2 h / 24 h thresholds. For a template-managed node, `mesh status` takes the
  expected interval from the template's `device.node_info_broadcast_secs`
  (`MESHPROVISION_TEMPLATE_PATH`; a missing template is skipped silently, an
  unloadable one with one warning).
- `mesh status --detail {brief,default,full}`: `brief` shows only Node, Short,
  Status, Last seen, Batt, Seen By and Uptime; `full` adds each node's health
  over 7 days (verdict, packets per hour, gateways, direct share, hops,
  SNR, top relay), refreshing its `mesh health` history at most once every 10
  minutes (two lorastats requests per node). `default` is the full table,
  and the `--json` levels differ only in that `full` adds `health` keys and
  judges each node by its refreshed history.
- `mesh health [NODE]...`: per-node health from lorastats.pl's packet reports
  -- a verdict (`ok`/`warn`/`crit`/`unknown`) with its reasons, an importance
  (`high`/`medium`/`low`: MQTT gateway, only gateway or busiest relay of our
  other nodes, router role) and configuration suggestions (hop limit,
  telemetry and position intervals, role, router placement, relay
  concentration). Without `NODE` every active node gets a table row; with
  `NODE` each is reported in detail, with sample sizes and limits, and its
  MQTT gateway role is checked. `--days` (1-30), `--no-fetch`, `--refresh`,
  `--json`. Each node's history (hourly reception, gateway, hop, relay and SNR
  counts, telemetry, positions, boots) is kept for 30 days in `health/` in the
  cache directory (bounded, atomic, owner-only). Per node and refresh: two
  lorastats requests (three with `NODE`), at most once every 10 minutes (once
  a minute with `--refresh`), on top of what `mesh status` asks. A refresh
  time stored while the clock was set ahead does not void that interval: the
  next refresh replaces it.
- `MESHPROVISION_LORASTATS_REGIONS` (comma-separated) sets the lorastats
  regions `mesh status` queries; `--region` still overrides it.
- Without either, `mesh status` asks the regions lorastats.pl names in its own
  site navigation. lorastats.pl has no API for them and asks API clients not
  to scrape its HTML, so the one page (`/Nodes`) is requested only when no
  region is configured, at most once a week (cached in
  `lorastats_region_list.json`; `mesh status --refresh-regions` asks again;
  after a failed request, which is not retried, once a day), and only its
  links are read. If it cannot be read, the cached list is used; without one
  lorastats fails as a source, asking you to set the regions.
- `mesh status` learns which lorastats region each node lives in: the region
  that answered is remembered for 30 days in `lorastats_regions.json` in the
  cache directory and asked first, and lorastats.pl's region-free status
  endpoint is asked before trying every region, so a node lorastats does not
  know (HTTP 404) is not asked about in any region for an hour. Per node that
  is one request when the remembered region answers with a record heard in
  the last 24 hours, else at most one more than the number of regions.
  `--json` names the region each node was found in (`lorastats_region`).
- `mesh status` shows when the device last reported its metrics (new `Metrics`
  column, loranet's `lastDeviceMetrics`), so the age of `Batt`, `Volt`,
  `ChUtil` and `AirTx` is no longer guessed from `Last seen`. It also gains an
  `Uptime` column (time since lorastats' `LastBoot`; for a node that is not
  online only up to `Last seen`, in gray; `-` when unknown or when the
  device's own metrics show a newer reboot) and drops `Sources`. `Nbrs` is
  renamed `Seen By` and shows how many MQTT gateways relayed the node in the
  last 1 / 7 / 30 days (`x/y/z`) instead of one all-time count. `--json` adds
  `seen_by_counts`, `last_device_metrics` and `last_boot` per node.
- `mesh status` colors individual cells instead of whole rows: `Status` by
  availability, `Last seen`/`Timestamp`/`Metrics` and the readings by
  freshness (green, yellow, orange, red; gray when unknown), and suspicious
  or alarming values (low battery or voltage, high channel or transmit
  utilization, no gateway relaying the node, a recent reboot) in bold orange
  or red. A battery level of 0% or less is no reading and shows `-`.
- `mesh db verify` reports a `Keys` row whose `owner_node_id` is an existing
  node's id written in another case (`non_canonical_node_owner`, an error):
  such a row is never found as that node's key, so `mesh provision` refused
  the node as a CVE-2025-52464 key clone.
- `mesh peers`: gives the connected device every other active node of the
  database as a contact (with the public key the Keys sheet records) and
  marks it favorite, so routers and base stations always hold the whole
  fleet. Dry run by default, `--apply` writes and verifies after a reconnect
  (one that fails reports every node it tried to write unconfirmed, with the
  `--json` report), idempotent; a node the device holds under a different
  key is reported, never overwritten. A node whose recorded key fails the
  weak-key audit or is shared with another node is reported and never sent
  or favorited (`weak_key` in `--json`); a run that leaves only such
  reported nodes no longer says the peers are in sync. `--prune-archived`
  also unfavorites nodes archived in the database (`mesh db forget`) that
  the device still has favorited (`unfavorite` in `--json`); it never
  removes a node from the device, and `sync_peers` never prunes. The
  template switch `sync_peers` (on by default; set `false` to opt out) makes
  `mesh provision` do the same as its last step; a failure there is a
  warning.
- Single `mesh` console script (distribution `meshprovision`) with eleven
  subcommands/subcommand groups: `init`, `provision`, `status`, `health`,
  `network`, `remote`, `admin`, `db`, `adopt`, `template`, and `peers`.
- `mesh init`: creates whatever first-run artifacts (`.env`,
  `config/template.yaml`, `data/nodes_db.ods`) are still missing --
  prompts once for `MESHPROVISION_CONTACT`, the one setting with no
  default, unless `--contact` is given (ignored with a warning when a
  `.env` already exists); `--yes`/`--json` make it fully scriptable, and
  `--json` has the same keys whether or not anything was missing. Only
  ever creates what is missing, so it is safe to re-run.
  The database is always created empty (never copied from
  `data/nodes_db.example.ods`, which carries fake illustrative rows). Any
  `mesh` command run interactively now offers this same wizard whenever
  setup is incomplete, before the command it was actually asked to run
  gets a chance to fail with a "file not found" error; the offer never
  fires for a help-only invocation, for `mesh init` itself, or when
  `--non-interactive`/a non-TTY stdin applies. The two example files
  `mesh init` copies moved from `.env.example`/`config/template.example.yaml`
  into `src/meshprovision/examples/`, so they ship inside every
  `pip`/`pipx` install rather than only a source checkout.
- `mesh provision`: Serial/BLE/TCP transports with an explicit selection
  priority, FACTORY/PROVISIONED/FOREIGN detection, a pure change planner that
  makes `--dry-run` exact, drift repair, and transactional writes verified by
  read-back.
- `mesh status`: strictly read-only health reporting, merging loranet.pl's bulk
  `nodes.json` dump with per-node lorastats.pl queries; `rich` table and
  `--json` output, `--watch`, and configurable online/stale/offline thresholds.
- `mesh admin bootstrap | import | list`: admin-key custody for 0-3 inbound
  admin nodes, including pending cross-authorization reporting.
- `mesh admin import --dry-run`: preview a registration's outcome (weak-key
  audit result, duplicate-key collision, `--force` overwrite) without
  actually registering anything, matching `provision`/`adopt`/`admin
  bootstrap`'s existing `--dry-run` convention.
- `mesh db verify | backup`: schema, cross-reference and weak-key verification,
  plus timestamped backups with retention.
- `mesh db restore`: restore the database from a backup, holding the
  cross-process write lock for the whole operation (unlike `backup`, which is
  deliberately lock-free) and confirming the restored file actually loads
  before reporting success.
- `mesh db list`: offline counterpart to `mesh status` -- a plain dump of the
  `Nodes` sheet's own content, with no device connection or external data
  source involved. Like its table, "No nodes found." goes to STDERR.
- `mesh template validate`, in the `mesh template` subcommand group:
  validates the configured template file with no database or device
  needed, letting a template failure be the command's own real result
  rather than the degraded-to-a-warning treatment `mesh db verify`'s own
  template cross-check deliberately gives it.
- `mesh db forget`: archives (soft-deletes) a node via a new
  `archived_at` column -- the row (including `authorized_admin_keys` and
  `notes`) is never deleted, so audit history survives. An archived node
  is excluded from `mesh status`'s default report (an explicit `--node`
  request for it still wins) and refused outright by `mesh
  provision`/`mesh admin bootstrap`/`mesh adopt`, with no `--force`
  bypass. `mesh db list` shows an `Archived` column/field for every node
  either way.
- `mesh adopt`: strictly read-only inventory of an already-configured,
  already-deployed node -- connects like `mesh provision` but never writes
  to the device, and records live names, admin keys, firmware version,
  region, role, and BLE PIN as a new `management=observed` node. A new
  `management` column on the `Nodes` sheet (`template`/`observed`, default
  `template`) gates `mesh provision`/`mesh admin bootstrap`: touching an
  observed node now requires an explicit `--enroll`, checked before any
  admin-key resolution and before `--dry-run`'s early return. Every admin
  key the device reports now gets a real `Keys` sheet row: one already
  registered resolves to that ref, and one that isn't is auto-filed under
  a synthetic, content-addressed `observed-<fingerprint>` ref (`mesh
  admin import`/`mesh admin bootstrap` reject a human-chosen ref starting
  with `observed-`, and treat a collision against one as the rename it
  is, not a refusal) rather than left dangling on the now-legacy
  `unregistered_admin_keys` column. `mesh adopt` also records the node's
  own keypair (public half always, private half when the device exposes
  it), so `public_key_ref`/`private_key_ref` resolve. An unregistered key
  is still reported by fingerprint only by default; `--show-admin-keys`
  is the one deliberate exception, printing the `observed-*` ref
  alongside a paste-ready `mesh admin import` command to rename it. The
  same cloned key observed on two devices now collapses to one shared
  `observed-*` row both authorize, so `mesh db verify` gained a dedicated
  check (any `observed-*` ref shared by 2+ nodes) alongside its existing
  `unregistered_admin_keys`-based one for not-yet-re-adopted data.
  Re-adopting fully replaces `authorized_admin_keys` with current
  live reality (unlike `mesh provision`'s narrow-only rule for a
  template-managed row); re-adopting an already-`management=template` node
  is refused unless `--force`, with an explicit demotion warning.
- `mesh status` now shows each node's `management` mode (`template` or
  `observed`) -- a new `Mgmt` console column and a `management` key in
  `--json`'s per-node `database` object -- so a fleet mixing
  template-managed and adopted-but-not-yet-enrolled nodes is distinguishable
  without opening the `.ods` by hand.
- Hand-editable ODS database (`Nodes` + `Keys` sheets) written with odfpy
  directly: OpenFormula formulas for every derived column, dropdown content
  validation generated from the installed protobuf enums, a frozen header row,
  per-column header comments, and atomic writes with automatic backups.
- Canonical `NodeId` value object normalizing the four Meshtastic id forms, a
  `hw_model` -> chipset lookup, protobuf enum <-> name mapping, and a dedicated
  exception hierarchy rooted at `MeshprovisionError` with mapped exit codes.
- Pydantic template and settings models, with byte-accurate name-length
  validation (4-byte `short_name`, 24-byte `long_name`) and namespace-capacity
  computation, warning and exhaustion handling.
- TTL disk cache wrapping every outbound HTTP request, with TLS verification,
  timeouts, and retry with exponential backoff on 5xx/network errors only.
- `data/nodes_db.example.ods` plus the committed, deterministic generator
  `scripts/generate_example_db.py`, and `scripts/update_known_bad_keys.py`.
- Packaging, lint/type/test configuration, pre-commit hooks, a 3.11/3.12/3.13
  GitHub Actions CI matrix with a package-build check, a tag-triggered release
  workflow, and Dependabot for `pip` and `github-actions`.
- `all` extra (`pip install -e ".[all]"`), a self-referential alias for
  `[ble,dev]` together, for a one-shot full development install.
- `build` and `twine` added to the `dev` extra, so `pip install -e ".[dev]"`
  is now enough to run the packaging checks (`python -m build`,
  `twine check dist/*`) locally, matching the CI `package` job.
- Documentation covering installation, the template and `.ods` walkthroughs,
  every command, the security model, and Linux Mint troubleshooting: a
  landing-page README plus a `docs/` directory (see `### Changed` below).
- `-v`/`--verbose` (repeatable, global): `-v` raises this tool's own logs to
  `INFO`; `-vv` to `DEBUG`, additionally unmuting `meshtastic`/`httpx`;
  `-vvv` also unmutes `bleak`/`httpcore`/`urllib3`. An explicit
  `--log-level` still wins.
  Every connect (serial/BLE/TCP, including `mesh adopt`, which previously
  printed nothing at all between device selection and its report) now prints
  a `Connecting over ...` line and, while the connection is in flight, a
  `still connecting... Ns / Ms` heartbeat every 10 seconds -- always on, not
  gated behind `-v` -- so a stalled BLE connect (which can silently block for
  several minutes inside the `meshtastic`/`bleak` libraries' own re-scans and
  timeouts) is now visibly still alive rather than indistinguishable from a
  hang.
- `mesh adopt --from-backup PATH`: adopt a node from an exported Meshtastic
  app config backup instead of a live connection, for a node you own but
  can't currently reach -- no device interface is ever opened. Repeatable;
  accepts a `.cfg`/`.yaml` `DeviceProfile` (Radio Config -> Backup & Restore
  -> Export in the app, or `meshtastic --export-config`'s YAML), a node-db
  JSON export (Settings -> Export node database), or one of each -- format
  is auto-detected, and the two are complementary: a `.cfg` carries names,
  full config, the node's own keys, and any admin keys, but no node id, hw
  model, or firmware version; a node-db export carries exactly those three
  plus `myNodeNum`, but no private key, admin keys, region, or channel. A
  backup never asserts its own node id with authority, so it is resolved,
  in order, from an explicit `--node-id`, a `Keys` sheet public-key match,
  or a paired node-db export's `myNodeNum`; two of those disagreeing is a
  refusal (new `NodeIdentityError`) unless `--force` is passed (still
  refused when `--force` overrides the export's `myNodeNum` but the paired
  profile carries that export's own public key, so both files describe
  the export's node and its key would be filed under another id), and when
  none resolve anything, an unmatched loranet long-name lookup (skippable
  with `--no-lookup`) is offered only as a `--node-id` hint, never used to
  adopt. A `.cfg`'s `channel_url` is decoded and, only when its primary
  channel's PSK is the full 32-byte AES256 form, recorded as a new
  `<node_id>_psk` `Keys` sheet row (`--no-channel-psk` to skip) -- finally
  giving the `channel_psk_ref` derived column, present since the schema's
  first version but never before written, a writer; a `.cfg`'s
  `fixed_position`, when set, fills `gps_lat`/`gps_lon`/`gps_alt`. Both, like
  `hw_model`/`firmware_version`, are only ever added on re-adopt, never
  used to blank a value a previous adopt recorded. Because a `.cfg`/YAML
  backup is the one place `mesh adopt` ever sees a node's own private key
  without touching the device, its keypair is now also run through the
  weak-key audit (consistency check included) -- the live-device path has
  never done this, since the report only ever audited admin keys. New
  `meshprovision.provisioning.backup` module and `BackupParseError` exit
  code (2, `CONFIG`).
- A single, stable known-good safety copy of the database
  (`data/backups/nodes_db.known-good.ods`), refreshed by
  `meshprovision.db.atomic_writer.refresh_known_good` on *every*
  successful database load anywhere in the codebase -- not just a write,
  and not just through `mesh db backup`/`--retention`'s existing
  timestamped rotation, which it sits alongside without being part of
  (its name never matches that rotation's glob, so it's never pruned or
  listed by it). Best-effort: a refresh failure (full disk, a read-only
  backup directory) is logged and swallowed, never breaks the read it
  rode in on. `mesh status`/`mesh db list`/every other read-only command
  now write this small side-channel file on a changed database (a no-op
  `stat()` otherwise) -- the live database file itself is still never
  written by any of them. When a load fails outright (a hand-edit that
  breaks the schema, corrupts the ODF zip, or introduces a duplicate
  row), the resulting error's hint now names the known-good copy's
  timestamp and `mesh db restore --known-good`, a new flag that restores
  it without needing to know its path. `mesh db backup --list` also
  reports its timestamp when one exists.
- A template `is_unmessagable` field ("infrastructure node" -- a sensor or
  repeater that should never show up as a target for direct messages),
  written through the same `Node.setOwner()` admin message as
  `short_name`/`long_name`. `User.is_unmessagable` is a protobuf field on
  `meshtastic.protobuf.mesh_pb2.User`, not on `config.device`, so it has
  no section of its own -- it slots into the existing name-write (owner)
  phase instead, verified alongside `short_name`/`long_name`. Omitted or
  `null` (the default) leaves the device's current value untouched; there
  is no CLI override, unlike the names. A planned change is previewed like
  the names: an `owner.is_unmessagable: <current> -> <desired>` line in
  `mesh provision --dry-run`, `current_is_unmessagable`/
  `desired_is_unmessagable` under `name_change` in the `--json` plan, and
  an `owner: N field(s)` count (names included) in the plan summary. With
  `--no-reconnect` it is reported written but not read back, like the
  names: the meshtastic library never updates the in-memory user a
  non-reconnecting run re-reads, so the change could otherwise never be
  confirmed and the node would never be recorded.
- The `meshtastic` dependency now pins to a specific commit
  (`0a1835760c2437314a2d3544bbdd8b6fead559bc`) on `meshtastic/python`'s
  unreleased `master` branch instead of the PyPI release (`>=2.7.11`,
  still the latest tagged release) -- the only way to get
  `Config.SecurityConfig.packet_signature_policy`, a firmware 2.8
  protobuf field not in any tagged release yet. The commit carries
  protobufs v2.8.1, which name four more hardware models (T_CONNECT_PRO,
  AXIOMETA_GENESIS_MINI, MAKERFABS_NOMAD_TERMINAL, THINKNODE_MX) in
  `mesh adopt`, `mesh provision` and the database's hw_model list instead
  of leaving them blank. Re-evaluate once an
  official 2.8-compatible release lands. The pinned protobuf knowing the
  field says nothing about the connected device's firmware: see the
  firmware gate on the template field below.
- A template `security.packet_signature_policy` field: firmware 2.8's
  XEdDSA packet-signing policy control
  (`PACKET_SIGNATURE_POLICY_COMPATIBLE`/`_BALANCED`/`_STRICT`), validated
  and canonicalized against the installed protobuf's own enum, following
  the same pattern as `device.role`/`lora.region`/etc. Omitted or `null`
  (the default) leaves the device's current value untouched. Only planned
  when the device reports firmware 2.8 or newer: older firmware drops the
  unknown field, so the write could never be verified and the node would
  never be recorded. On firmware before 2.8, or an empty/unparseable
  firmware version, a change is skipped with a
  `field_unsupported_by_firmware` plan warning (shown by `--dry-run`, in
  the `--json` plan's `warnings`, and before a real run); a template value
  that already matches the device (e.g. `_COMPATIBLE`, the pre-2.8
  default) is a silent no-op.

### Changed

- `mesh db renumber` reads the template after the move and says definitively
  whether its `admin_nodes` names the old id (`Template PATH names OLD in
  admin_nodes: change it to NEW.`), or nothing when it does not; the
  general reminder remains only when there is no template or it does not
  load. The template is never edited. `--json` adds `template_admin_nodes`.
- A renumbered node keeps its `mesh health` history: `mesh db renumber`, and
  `mesh provision` when the database follows a firmware 2.8 renumber, move
  the history file to the new id after the save (`Health history moved to
  !NEW.`), so `mesh status --detail full` keeps its metrics, uptime and
  1d/7d/30d counts. Before, it stayed under the old id. A history the new id
  already has is kept (the old one is left, with a warning naming it), also
  one a `mesh health` or `mesh status` run writes at the same moment, and a
  history that cannot be read or written warns; the renumber stands either
  way.
  A cache directory owned by another user or writable by others is not
  touched (`The health history and region memo entry of !OLD were not
  moved to !NEW: ...`). `mesh db renumber --json` adds `health_history`.
- `mesh network` catches up on at most the last 24 hours of a region's raw
  packets (before: everything since the previous fetch, up to 30 days, in
  halving windows). A region's first fetch still asks for everything
  lorastats keeps (about a day); only an answer over the size cap is
  asked again for a shorter window (the last 24 hours, then half the
  window each time, down to about 3 hours). The keys view replaces its "N node(s) advertised a key
  (of M in lorastats' node list)" line with a coverage line saying no
  finding is not proof of clean, and says when a region's data is more than
  a week old. `mesh health` may now fetch raw packets for our regions whose
  key data is more than a week old (before: it never fetched raw packets).

- `mesh provision` and `mesh admin bootstrap` refuse a template whose
  `admin_nodes` keys all fail the weak-key audit (`WeakAdminKeysRefusedError`,
  exit code 5, `--dry-run` included), before writing anything: the run used
  to authorize none of them and remove the device's other admin keys. The
  message names each failing `Keys` reference and its finding, never key
  material. `--allow-weak-admin-key` lets the run proceed (never for an
  all-zero or small-order key); a list with at least one passing key is
  unchanged.
- Only the `Nodes` sheet's `notes` column is kept for the operator's own
  text. A comment you add to a cell (anywhere but mesh's own header-row
  column descriptions) and a value a merge hid inside mesh's own columns
  are now `extra_content` too: read commands warn, `mesh db verify`
  reports an error, and write commands refuse the database unless run with
  `--discard-extra-content`. A save deleted both before, without a word.
- [Firmware 2.8](docs/firmware-compatibility.md) is checked against the
  firmware source at release 2.8.3 and `develop` 1620563: the node-identity
  points are re-verified there, and it records what is new (a renumbered
  node announcing its new id at once on `develop`, the `AUTO` front-end
  mode default, hardware models the library does not name yet).
- A failed settings-transaction commit: the `unconfirmed` result and
  [`mesh provision`](docs/commands.md#mesh-provision) say that firmware 2.8
  saves an abandoned transaction by itself on the first admin message 60 s
  or more after its last write (no reboot), so on 2.8 wait 60 s and re-run
  instead of power-cycling; the power-cycle advice stays for older
  firmware.
- The refusal of a `lora.channel_num` above the preset's slot count on
  firmware 2.8 says what the firmware stores instead: 2.8.0 to 2.8.2 the
  slot the channel name picks, 2.8.3 and later 0 (the default slot).
- Node ids below 10 count as reserved, not below 4: firmware 2.8.3 raised
  `NUM_RESERVED` to 10 and refuses a key whose derived id is reserved
  (it draws another, also at boot, which renumbers the node). A fresh
  key `mesh provision` draws never derives such an id, and `mesh db
  renumber` refuses one as `NEW`. A backup file's node list still takes
  ids 4 to 9, which older firmware can hold.
- The `meshtastic` dependency now pins `meshtastic/python` commit
  `c02cc5523925a348e50e46151fb67511bd9be2a4` (2026-12-10, protobufs
  v2.8.3) instead of `0a18357` (protobufs v2.8.1). It names hardware models
  `NODARA`, `HELTEC_MESH_POCKET_V2` and `VIRTUAL_NODE` and serial mode
  `MODBUS`; no enum value was renamed or removed. An existing checkout must
  reinstall it: `pip install --force-reinstall --no-deps "meshtastic @
  git+https://github.com/meshtastic/python.git@c02cc5523925a348e50e46151fb67511bd9be2a4"`
  (see [Installation](docs/installation.md#updating));
  `tests/unit/test_pinned_meshtastic.py` now checks for `NODARA` (151).
- The template's `lora.tx_power` accepts up to 36 dBm (was 30), the
  maximum the v2.8.3 protobufs give and `NZ_865`'s region limit in the
  firmware since 2.7; a value above the region's limit still gets the
  `tx_power_limited_by_region` plan warning.
- `scripts/update_known_bad_keys.py` prints the blocklist file it compares
  against and the file it wrote, and its `--target` help and
  [Security](docs/security.md) say that its default never looks next to the
  database: with `mesh` installed by pipx, or a database directory with its
  own list, pass `--target <database directory>/known_bad_keys.txt`, or the
  merged keys land in a file `mesh` does not read.
- Help text: `mesh db backup --retention 0` is said to keep every
  backup; `mesh adopt --node-id` lists the id forms it takes instead of
  naming an internal function; `mesh db forget` no longer implies `mesh
  db list` can hide archived nodes; `mesh remote diff --section` lists
  its choices in the wrapped text instead of a 200-character line;
  `mesh status --help` says it needs `MESHPROVISION_CONTACT`, when it
  exits 7 and that `mesh db list` is the offline view; `mesh init`'s
  next steps and the README ask to check `lora.region` (`EU_868` for
  Poland, as shipped) rather than to edit it.
- pydantic is now required at 2.8 or later, the first that runs on
  Python 3.13; the source distribution includes `CONTRIBUTING.md`, which
  the README links; a `.devN` release tag is published as a GitHub
  pre-release like `aN`, `bN` and `rcN`.
- An invalid `MESHPROVISION_*` setting is now reported by its variable
  name and where it came from (the environment, which overrides `.env`,
  or the `.env` file by its path) instead of the internal field name and
  "environment/.env", with a hint to fix or unset it pointing at
  `docs/configuration.md#environment-variables` instead of `mesh init`,
  which cannot fix it. A malformed lorastats region is described in words
  instead of as a regular expression.
- `mesh network relays` shows a relay reporting a battery level above
  101 as on external power (`ext`), as `mesh status` and `mesh health`
  already did, instead of leaving the reading out.
- `mesh init --json` lists every path absolute (`present` mixed relative
  and absolute ones), and hints and examples give node ids as bare hex:
  an unquoted `!deadbe01` is bash history expansion.
- `mesh health` says when the database has no active nodes instead of
  printing an empty table, warns when a node it is asked about is not in
  the database, and no longer calls the interval of a node whose role is
  unknown "its role's node-info default".
- `mesh db restore` now says where it saved the database it replaced,
  and its `--json` document carries that path as `pre_restore_backup`.
- Messages on stderr are no longer wrapped at the console width, so a
  path or command in them stays whole for copying, and table columns
  holding node ids (`mesh db list`, `mesh health`, `mesh status`,
  `mesh admin list`, `mesh network`) are never cut to `dead…` when the
  output is piped; `mesh admin list` puts one id per line in its
  `Authorized on` and `Pending on` columns and, at 80 columns or more,
  wraps a long ref or fingerprint instead of cutting it. A `mesh health`
  table too wide for the terminal leaves out its metric columns, then
  `Every`, `Short`, `Batt` and `Last heard` (and below about 60 columns
  `Importance`), and wraps long words in `Reasons`, so its node,
  verdict, importance and reasons stay readable at 80 columns (`--json`
  and a wider `COLUMNS` show the rest); `mesh db list --help` says how
  to see all of its columns.
- A global option given after the subcommand (`mesh status --no-cache`)
  now says it is a global option and shows where it goes
  (`mesh --no-cache status`), instead of only "No such option".
- A template enum value mesh does not know (`lora.region`,
  `modem_preset`, `device.role`, ...) now lists every valid name, not
  the first eight starting with `UNSET`, and suggests the closest ones;
  `region: PL` (or `POLAND`, `POLSKA`) hints that Poland uses `EU_868`.
- A template with more than three `admin_nodes` is a template error,
  exit code 2 like every other one (it was 5), and a template whose
  `version` is newer than 1 is refused (exit code 2) instead of read
  with fields this release does not know.
- A missing database or template now hints at `mesh init` creating it at
  the path in use and at `--db-path`/`--template-path` (and their
  variables), not at copying repository files a pip or pipx install does
  not have. A non-interactive `mesh init` names `--yes --contact ADDRESS`
  or `--contact ADDRESS`, whichever it needs, instead of a generic hint.
- Runtime dependencies now declare lower bounds: protobuf 6.31 (an
  older one made every live configuration read fail), click 8.2, httpx
  0.25, pydantic 2.8, structlog 22.1, cryptography 38.0.4, rich 13.3.1,
  python-dotenv 0.21, platformdirs 2.6.2 and odfpy 1.4.1. The build
  backend is held below hatchling 2.
- `MESHPROVISION_CONTACT` (and `mesh init --contact`) must be an email
  address or an `http(s)://` URL, and a placeholder under a domain
  reserved for examples or tests (`example.com`, `example.org`,
  `example.net`, `*.example`, `*.test`, `*.invalid`, `localhost`) is
  refused with exit code 2 before any request: lorastats.pl bans IP
  addresses that send a dummy contact. So are a local-only domain
  (`*.local`, `*.internal`, `home.arpa`), text after an email domain
  (other than a `(comment)`; the hint asks for `Name <me@host>`), a
  single-label domain, a loopback, private or reserved IP address, and
  anything but printable ASCII (a non-ASCII name or domain made every
  lorastats request fail with a raw `UnicodeEncodeError`; the hint asks
  for punycode). The hint names where the value comes from: the `.env`
  file by its path, or the environment, which overrides `.env`.
  `--no-fetch` runs, which send nothing, do not check the contact, and
  `mesh init` warns about one set in the environment or `.env`.
  `docs/commands.md` no longer shows such an address.
- Firmware 2.8.2 checked against the firmware source: the node-identity
  behaviour meshprovision relies on is unchanged; documented what changed
  (signing policy meanings, key clamping, own-number drop, my_info re-send
  since 2.8.1, meshtasticd host admin keys).
- Updating an existing checkout: the pinned `meshtastic` commit keeps
  upstream's version string (2.7.11), so `pip install -e ".[dev]"` can
  leave the previous commit in place. Reinstall it with `pip install
  --force-reinstall --no-deps "meshtastic @ git+https://github.com/meshtastic/python.git@0a1835760c2437314a2d3544bbdd8b6fead559bc"`
  (see [Installation](docs/installation.md#updating)). A stale install
  names the new hardware models as unknown, and cannot open a database
  record that holds one.
- `mesh health` importance also counts how much a node's region relies on
  it: when `mesh network` stored the region at most 48 hours ago and the
  node's impact level there is `medium` or `high`, the importance level is
  the higher of that and the fleet level (the score stays the fleet points),
  and the detail says why (`fleet score 4: medium; region Zachód: high` and a
  reason line with the share carried and the nodes relying on it). A relay
  the whole region depends on was rated by our own nodes' use of it only.
  Read from the store only, never fetched. `--json` adds `fleet_level` and
  `network` to `importance`.
- `mesh provision` draws a fresh node key again (up to 16 times) when the
  node id firmware >= 2.8 would derive from it (`crc32(public key)`) is
  reserved (below 4, or the broadcast address), already another database
  row's, or the owner of a key row: such a node would renumber onto that id
  after the key write.
- `mesh provision` (and `mesh admin bootstrap`) refuses, before writing
  anything and on `--dry-run` too (exit code 5), a plan that would set the
  LoRa region of a firmware >= 2.8 device whose region is still `UNSET`:
  firmware 2.8 creates the node's key and changes its node id the moment a
  region is first set, in the middle of the run's writes. Set the region
  first (Meshtastic app, or `meshtastic --set lora.region <R>`), reconnect,
  and run it again. Older or unparseable firmware versions are unaffected,
  and so is an unlicensed device that already holds a key pair and the id
  derived from it, when the plan writes no new key (it keeps that id).
  `docs/firmware-compatibility.md` now records what firmware 2.8 does to
  node ids, each point labelled verified (read in the firmware source) or
  not, and that the `meshtastic` library is pinned to a commit.
- A template that does not set `position.fixed_position` leaves the device's
  own setting alone: it defaulted to `false`, so every `mesh provision` run
  planned `fixed_position: True -> False` on a node whose position was fixed
  with `meshtastic --setlat/--setlon/--setalt` (as the template docs advise)
  and the node stopped broadcasting it (the coordinates stay on the device,
  unused). Set `fixed_position: false` (as the example template does) to
  keep forcing it off.
- `mesh status` draws the Seen By counts of a node that uplinks itself
  (marked `@`) but no other gateway relayed in 30 days bold orange, not the
  bold red of a node nobody hears: `0/0/0@` is a node heard only through its
  own MQTT link, not an outage. Without a mark (or one over 30 days old)
  `0/0/0` stays red.
- `mesh status` exits `7` when a database node (not archived) is `unknown`:
  no source gives a last-seen time for it (none reports it, or none that
  does says when it was last seen). It exited `0`, though
  `--fail-on-offline` promised `7` for a node that cannot be reached, so a
  node that dropped out of both sources' data passed a cron'd check. A node
  provisioned moments ago that no source reports yet now exits `7` too;
  `--no-fail-on-offline` turns this off as it does for offline nodes. A
  `--node` that is not in the database, or is archived, does not count. The
  summary line adds "N database node(s) without a last-seen time" and
  `--json` an `unseen` count. `mesh health` likewise exits `7` for such a
  node whose verdict is `unknown` (not with `--no-fetch`).
- `mesh status` (default `--detail`) no longer shows the Node and Mgmt columns
  (`--detail brief` keeps Node, `--detail full` and `--json` keep both), and
  a Batt, Volt, ChUtil or AirTx reading that has a local health history is
  followed by an arrow for how it moved against the median of the previous
  6 hours (or the previous reading, unless one was probably missed): `↑`/`↓`,
  green when the change is good for the node and red when bad, or a yellow `~`
  (read from the history files). The table also refreshes a node's health
  history from lorastats when it is over an hour old (two requests per node,
  at most once an hour; `--no-history-refresh` skips it, `--json` never does
  it).
- `mesh status` judges each node against how often it is expected to be
  heard instead of a fixed 2 h / 24 h: a node is stale after two missed
  intervals plus a quarter interval, and offline (exit code 7) after five,
  but never before 2 h / 24 h (`--stale-after`/`--offline-after` are now
  these floors). The interval is learned from the node's `mesh health`
  history (the mean gap between the hours it was heard in, last 7 days, at
  least 3 heard hours), else it is its role's node-info default: 3 h (24 h
  for `TAK`/`TAK_TRACKER`, 48 h for `CLIENT_HIDDEN`/`REPEATER`, which send
  none). A default client is now stale after 6 h 45 m instead of 2 h; a node
  heard every 6 h is stale after 13 h 30 m and offline after 31 h 30 m. The
  table gains an `Every` column (the interval; gray when it is only the role
  default) and `--json` adds `expected_interval_seconds`,
  `expected_interval_source` (`history`, `role`, ...), `stale_after_seconds`
  and `offline_after_seconds` per node; the top-level `thresholds` are the
  floors. `mesh status` reads the history files to learn the intervals (no
  request).
  The freshness colors of `Last seen`, `Timestamp`, `Metrics` and the
  readings stretch to the node's own thresholds (green at least until it is
  stale, yellow and orange at least until it is offline).
- `mesh health` (and `mesh status --detail full`) judges each node against its
  expected interval like `mesh status`: not heard warns past its stale and is
  critical past its offline threshold (instead of 2 h / 24 h), "never heard"
  depends on how many covered hours that is (critical only past the offline
  threshold, `unknown` while fewer hours than the stale one are covered), a
  battery reading counts while it is younger than the stale threshold (at
  least 24 h), a run of silent hours warns from five expected intervals (at
  least 6 h), and boots warn from 3 per 7 days of the window (3 in any window
  up to a week). A history refreshed by the run already sets the interval.
  The table gains `Every`, the detailed report names the interval and the
  thresholds, `--json` adds the same four keys per node as `mesh status`, and
  `mesh health --expected-interval HOURS` overrides it.
- `mesh health` suggests a longer telemetry or position interval from the
  node's modem preset: the limit is the airtime of 2 packets an hour on
  `LONG_FAST` (as before), between 1 and 6 packets an hour (6 on
  `MEDIUM_FAST` and faster, 1 on `LONG_MODERATE`/`LONG_SLOW`; an unknown
  preset counts as `LONG_FAST`). New suggestion: a faster preset for a mesh
  where a node on a `LONG_*` preset counts more than 60 nodes online. The
  preset comes from loranet (map reports), else the template's
  `lora.modem_preset` for a template-managed node; `mesh status --json` and
  `mesh health --json` add `modem_preset` and `online_local_nodes`, and the
  detailed report names the preset and its limit. `mesh status` and `mesh
  health` now read the template even with `--expected-interval` (for the
  preset).
- `mesh status` no longer asks the lorastats region `PL` by default: it is
  not a region on lorastats.pl, which answers an unknown region with an empty
  list. At most 16 regions can be configured.
- `mesh status` now colors by how long ago the node was last seen:
  green within 24 hours, yellow within 2 days, orange within a week, red
  beyond that, and dim when it was never seen (per cell, not per row:
  see the `Added` entry on colored cells), stretched to each node's own
  stale and offline thresholds (see the expected-interval entry above,
  which also changes the `Status` label, what `--stale-after`/
  `--offline-after` mean and the exit code). Previously the color
  followed the online/stale/offline label (2 and 24 hour defaults).
- Database writes are now flushed to disk (`fsync`) before they take
  their final name: the database itself, each timestamped backup, the
  known-good copy and its provenance file, and the pending-key file
  written ahead of a key change. Previously a power cut within the
  kernel's write-back window (typically up to 30 seconds) could leave
  the database empty on XFS, f2fs or vfat, and a new backup or
  pending-key file empty even on ext4. A save now fails with "Failed to
  flush ... to disk" when the disk reports a write error, instead of
  replacing the database with data that may not be there; a filesystem
  that cannot flush at all is used as before. Each save takes a few
  milliseconds longer per file (more on an SD card).
- A discovered `.env` is no longer refused for being group-writable when
  its group is the user's primary group and no other user is in that
  group (the default permissions under umask 002 on distros with per-user
  groups). World-writable files, foreign-group group-writable files,
  files writable by a primary group shared with other users (e.g.
  `users`; on LDAP/sssd hosts without user enumeration only local
  accounts are checked), files whose POSIX ACL lets another user or group
  write them (checked on Linux only; read-only ACL entries are fine),
  files owned by another user, and anything that is not a regular file
  are still refused; a symlinked `.env` is judged by the file it points
  to. The check runs against the same open file that is then parsed, so
  the file can't be swapped between check and read, and the error lists
  each problem with the `chmod` command that fixes it. A file owned by
  another user is refused on that ground alone, and the error no longer
  suggests `chown` (which would have made a file someone else planted
  trusted): it says not to use a file you didn't create. The upward
  search now skips (logged with `-v`) a `.env` owned by another user in a
  directory you don't own or others can create files in, such as `/tmp`,
  instead of refusing it -- so a file any local user can plant there no longer makes
  every command run below it fail -- and it stops at `$HOME` also when
  `$HOME` is a symlink.
- The `Nodes`/`Keys` sheets are now always sorted -- on load, on every
  in-memory mutation, and on write -- instead of preserving insertion/
  hand-editing order. `Nodes` sorts by `long_name` (falling back to
  `short_name` when empty), case-insensitively and in natural/human order
  (`MT2` before `MT11`, not the reverse), tie-broken by `node_id`;
  archived nodes sort inline, not to the bottom. `Keys` sorts the same
  way on its own `key_ref`. This retires the previous "row order is
  never re-sorted, so hand-ordering survives a round trip" guarantee:
  `mesh db list`, `mesh status`, and the `.ods` file itself now always
  agree on one predictable order. See
  [`meshprovision.db.sorting`](src/meshprovision/db/sorting.py).
- `Nodes.management` now defaults to `observed`, not `template`, when a
  row's cell is blank. `NodeRecord.to_row()` always writes an explicit
  value, so a blank cell can only come from a row added by hand -- which
  is exactly what `observed` means: `mesh provision` leaves it alone
  until it's explicitly enrolled with `--enroll`, rather than silently
  enforcing the template on a device the operator only meant to record.
- Default logging verbosity dropped from `INFO` to `WARNING`, so a plain
  `mesh status` (and every other command) no longer prints per-request
  "fetching ..." lines to stderr. The `-v`/`--verbose` ladder shifted down
  to compensate: `-v` now raises this tool's own loggers to `INFO`
  (restoring the fetch trace), `-vv` to `DEBUG` plus unmuting
  `meshtastic`/`httpx`, `-vvv` also unmuting `bleak`/`httpcore`/`urllib3` --
  each `-v` reaches everything the old ladder needed one fewer `-v` for.
  The HTTP fetch log line itself now includes the request's query string
  (e.g. lorastats.pl's `?node=<hex>`), so the four lorastats.pl requests a
  `mesh status` run makes are no longer indistinguishable at `-v`.
- Documentation restructured: `README.md` is now a landing page (pitch,
  requirements, install, quick start, command cheat sheet, a docs index) and
  the full reference material -- installation details, configuration and the
  template walkthrough, the `.ods` database schema, every command's options,
  the security model, firmware 2.8 compatibility notes, deliberate spec
  deviations, and Linux Mint troubleshooting -- moved into topic pages under
  `docs/`.
- `mesh status`'s console table (`Timestamp` column) and summary caption now
  render in the machine's local timezone instead of UTC (the standard `TZ`
  environment variable overrides it); `--json` is unchanged -- still UTC,
  `Z`-suffixed, byte-identical across timezones and DST. The summary
  caption also gained a `data as of <source> <time>` clause per queried
  source, stating when that source's data was actually last fetched from
  the network (the original fetch time on a cache hit, never "now"), so a
  report served entirely from the HTTP cache doesn't read as freshly
  fetched; `--json` carries the same information, in UTC, as a new
  `data_as_of` object alongside `cache`.

- `mesh admin import --force` split into three independent flags:
  `--overwrite` (replace an existing Keys-sheet row), `--allow-alias`
  (re-point an admin ref already authorized on a different node), and
  `--allow-weak` (accept a key the weak-key audit flags, when the audit's
  hard blocklist doesn't already refuse it outright). The old single
  `--force` no longer exists; a script or alias using it needs updating.
- A template's `admin_nodes` list is now validated the same way `mesh
  admin import`'s own `REF` (of `REF=BASE64`) always was: an entry that
  isn't a valid node reference, ends in a reserved suffix
  (`_pub`/`_priv`/`_psk`), or starts with the reserved `observed-` prefix
  now fails template load with an actionable hint, instead of loading
  successfully and only failing later -- confusingly, well after the fact
  -- the next time `mesh admin import` or a provision run touches that
  entry. The `observed-` hint names `mesh admin import <NAME>=<BASE64>`
  (`mesh adopt --show-admin-keys` prints it with the key filled in) or
  `mesh admin bootstrap --ref <NAME>`. A unit test checks every
  backticked `mesh ...` command in `src/` against the real command tree.
- Loading an empty, comments-only, or otherwise blank-after-parsing
  template file now raises immediately instead of silently applying every
  default as if the file had never been read.
- `mesh admin import`/`bootstrap`/`mesh adopt` now refuse to rewrite an
  admin key that is already authorized on another live, non-archived
  node ("admin-bearing") unless the operator explicitly re-points it;
  previously `mesh adopt --yes` alone (no `--force` needed) could silently
  replace such a key's Keys-sheet rows out from under the node that
  depends on it, and `mesh admin bootstrap --ref` could re-point an
  existing admin alias onto an unrelated device with no confirmation
  prompt naming the collision.
- A template's `position.fixed_latitude`/`fixed_longitude`/`fixed_altitude`
  are no longer accepted: meshprovision never actually applied them (they
  are not `PositionConfig` fields, and setting them only flipped
  `fixed_position` on the device without ever sending the coordinates), so
  a template that sets any of the three now fails to load with an
  actionable hint instead of loading and silently doing nothing with them.
  Set them with the `meshtastic` CLI's own
  `--setlat`/`--setlon`/`--setalt` instead.
- `mesh provision --rename` is now idempotent: if a node's recorded
  `short_name`/`long_name` already parse under the template's *current*
  `short_name_pattern`/`long_name_pattern`, `--rename` keeps them
  unchanged instead of always allocating a fresh pair. Previously,
  running `--rename` twice in a row on an already-conforming node would
  rename it a second time for no reason; a rename is now only allocated
  when the existing names no longer fit the current patterns (e.g. after
  a template change) or the node is new.
- `OdsDatabase.save()` now refreshes the known-good safety copy too, not
  just `load_database()`. This reverses an earlier judgment (a prior
  round deliberately deferred the known-good refresh to the next load):
  that left the copy one write behind, so `mesh db restore --known-good`
  could silently lose any `save()`s that landed between the last load
  and a subsequent corruption. `save()`'s own pre-write backup (already
  taken on every call) always protected the immediately-preceding
  version regardless; this closes the gap for every save before that.
  A read-only command that loaded the database just *before* such a
  save, and finished after it, no longer puts the copy back to the
  pre-save version: a refresh never replaces a copy that already
  reflects a newer write to the database.

### Fixed

- `mesh db restore --known-good` without a known-good copy says how to list
  the backups to restore instead.
- "Node ... not found in database" writes the id as `!deadbeef`, like the
  other messages.
- `mesh admin list` names the template `admin_nodes` missing from the `Keys`
  sheet and says how to register each.
- `mesh status` without a node to show prints only the message and the
  summary, not a header row squeezed to one letter per column.
- `mesh health` and `mesh status` ask no source when the database has no
  active node (and none is named): right after `mesh init`, a source that
  was down made them wait for its retries and exit 7.
- `mesh health` keeps the hop count of a reception just after an hour starts
  when its packet was decoded just before it. The next refresh dropped it.
- `mesh adopt --from-backup` refuses a path that is not a regular file (a
  FIFO, a device) or a file over 8 MiB; it waited for ever on a FIFO, and
  read `/dev/zero` until memory ran out.
- A template whose `name_min_capacity` is over 1000000000 is refused when it
  loads. A huge hexadecimal one ended several commands in a traceback.
- `mesh network` says so when a day of fetched traffic could not be written
  (a full disk) and leaves the fetch unrecorded, so the next run asks for
  those hours again. Before, the fetch counted as done and the hours stayed
  missing without a message. A failed write of the fetch record itself is
  reported the same way, instead of a log warning.
- `mesh provision` interrupted (Ctrl-C, SIGTERM, SIGHUP) just before or
  while the settings transaction is committed sends the commit once more
  before it exits 130, and says whether it went out; when it did not, or
  when the commit after an interrupted write fails, it says to power-cycle
  the device first. Before, it said only `Interrupted.`, and on firmware
  before 2.8 the next run could report `No changes needed` for settings
  the device would lose at its next power cycle.
- A `--db-path` or `--template-path` naming something that is there but not
  a regular file (a FIFO, a device) is refused as that, not as "not found"
  with a `mesh init` to run. `mesh status` and `mesh health` no longer wait
  for ever on a FIFO.
- `mesh status --watch` giving up after three failed polls says so, not
  `retrying in ...`, and says it keeps the last report only when there is
  one.
- `mesh db forget ID --json` on a node already archived prints the same
  document as the run that archived it, with that time, not nothing.
- `mesh status` no longer exits 7 (`field(s) could not be coerced`) because
  a node's name, or another text field, is blank upstream: that is an unset
  value, not a change of the source's format.
- `mesh health` counts a packet once when two gateways heard it on either
  side of a full hour; over two refreshes it was counted in both hours, so
  packets and packets per hour read slightly high.
- A template that gives a number field a boolean (`tx_power: on`,
  `hop_limit: yes`, `version: true`) is refused. YAML reads those words as
  true, which became 1: the radio would have been set to 1 dBm.
- A template value YAML cannot construct (an impossible date such as
  `2026-13-45`, `0x_`, an integer of thousands of digits, `!!bool maybe`)
  is a template error (exit code 2), and a warning for `mesh status`,
  `mesh health` and `mesh db verify`; before, it was a traceback.
- `mesh network keys` no longer names a `mesh db renumber` that would take a
  row back to the id a `--force` renumber moved it away from: the line says
  the row had that id until then. Still critical (exit code 6).
- Every directory made in the cache is owner-only, also the ones between
  the cache directory and a region's: with a umask of 0 and a cache
  directory made beforehand, `network/` was writable by every user.
- `mesh db verify` names the severity of each group of problems once
  (`error: 1 problem(s) (error):`), and `mesh db renumber` on a database
  with no active nodes says only that, not a region name from the shared
  cache. Docs: answering no at a confirmation exits 130.
- `mesh db forget`'s question and `mesh db renumber`'s note that no key data
  is stored no longer spell the global options (`--db-path ...`) into
  command names they only mention.
- `mesh status` and `mesh health` name the nodes sure to have moved first
  among their renumber hints, and the count of the rest says `some possibly
  clones` when one of them is only a `may now be`.
- The note `mesh db renumber OLD NEW --force` adds to the row says
  `(moved by hand with --force)` when `NEW` is not derived from a key `OLD`
  is known to hold, not `(firmware 2.8 key-derived id)`.
- `mesh provision` and `mesh adopt`, refusing a renumbered device by its
  recorded key, name `mesh db renumber OLD NEW` when `OLD` also has a
  pending keypair for another key: `mesh db renumber OLD` is refused then.
  `mesh adopt --from-backup` and the refusal for an archived row's key
  always name both ids.
- `mesh db renumber OLD` on a row already at the id its pending keypair
  derives (moved there after an interrupted `mesh provision`) says to run
  `mesh provision` on the device, instead of naming a renumber to the same
  id, or to the id of the key it no longer holds.
- After `mesh db renumber OLD NEW --force`, `mesh db renumber` without
  arguments, `mesh status` and `mesh health` no longer tell you to move the
  row back: an id the row's notes say it had is a move only when it was
  heard with the key after that day.
- `mesh network keys`, `mesh health` and the mesh key check keep calling a
  key a *clone* when the other id has been quiet for a while: only the
  newest 168 hours of a sighting are kept, and once the busier id's older
  ones were dropped the same evidence read as a hand-over (a warning, no
  exit code 6).
- The `mesh health` history and `mesh network` stores remove the temp
  files a killed write left behind (`*.json.tmp-*`) once they are an hour
  old; before, they were never removed and not counted in the size cap.
- Hints name plain `mesh db renumber OLD` where the recorded key derives
  the new id: `mesh network keys` (our key unheard or late on its derived
  id), `mesh provision` and `mesh adopt`
  refusing a device that reports a row's recorded key under its derived
  id, `mesh db verify`'s shared `device_id`
  warning, and the interrupted-provision error. A pending keypair's
  refusal and the `--force` cases keep `mesh db renumber OLD NEW`.
- `mesh db renumber`'s list names whose last sighting it gives: `(!NEW
  last heard <time>, PL)`, not `(last heard ...)` after the old id's name.
- The renumber hints of `mesh status` and `mesh health`, and the `command`
  in their `--json` and in `mesh db renumber`'s list `--json`, repeat the
  `--db-path`, `--template-path` and `--env-file` given on the command line
  (before: only the list's text did), so a copied command acts on the same
  database.
- A command that only reads the cache directory no longer creates it when
  it is missing: `mesh db renumber` without arguments, the `mesh status`
  renumber hints, `mesh health`'s key summary without fetching, `mesh
  remote diff --dry-run`, `mesh provision`'s maintenance note, and a
  renumber's history and region memo move (nothing to move then).
- `mesh health` keeps its `Keys:` summary when checking one renumber hint
  against the `mesh db renumber` guards fails unexpectedly (the hint is
  then shown unmarked), and `mesh status`, `mesh health` and `mesh db
  renumber` without arguments no longer warn about a damaged pending
  keypair (logged at debug level; `mesh db renumber OLD` still warns).
- `mesh db renumber`, `mesh status` and `mesh health` give a move as `may
  now be` when one region heard only our node and another, over a week
  later, only its key-derived id (before: no line at all).
- `mesh network keys` no longer calls our key on its firmware 2.8
  key-derived id a migration when our node went quiet more than a week
  before that id was first heard: it stays critical "our key on another
  id", the line naming `mesh db renumber OLD` in case it moved, and
  `mesh db renumber`, `mesh status` and `mesh health` give it as `may now
  be` (a clone of our key looks the same), not as a confirmed move. The
  same week already bounded the move seen after the database followed.
- Documentation: an untrusted `MESHPROVISION_CACHE_DIR` also skips the
  mesh key check of `mesh provision`, `mesh admin bootstrap` and `mesh
  adopt`, with a warning (`docs/configuration.md`); `mesh adopt` reports
  the mesh key check's "no data" case as a warning, not an info line, and
  a migration's other id is one that is not key-derived (the verdict
  table in `docs/commands.md`); `mesh health`'s `Keys:` summary is
  described above its importance paragraph, not below.
- The mesh key check notes every stored region more than a week old when
  no region of ours is known (an empty database, a first `mesh adopt`):
  those regions were looked up with no word of their age. With no node in
  the database the note no longer says to run `mesh status`, which could
  not help.
- The regenerate reason of a mesh clone (`regenerate_reason`) and its
  hint say the key is advertised by another node id "at the same time or
  still on the air", like the verdict line: the clone verdict also covers
  another id active in the last 12 hours while this device's own id was
  never heard, which "at the same time" alone did not describe.
- An HTTP answer's status is looked at before its body: a 429, a 5xx or
  another refused status is no longer read under the size cap first. A
  429 or 5xx with a body over the cap (a proxy's or captive portal's
  error page) was reported as "too large": the 429 started no cool-down,
  the 5xx was not retried, and `mesh network` asked lorastats again with
  narrower windows instead of stopping on the outage. Only a 2xx or an
  accepted status's body is read, still under the cap.
- A `mesh network` fetch whose key data (`keys.json`) cannot be written
  (a full disk) is reported as a failed region and is not recorded, so
  the next run asks for it again. The fetch was recorded first and the
  failed write only logged: the region read as fresh for a week with
  that window's keys lost, and the mesh key check of `mesh provision`,
  `mesh admin bootstrap` and `mesh adopt` said "advertised by no other
  id" without a note while a clone heard then went unseen.
- `mesh admin bootstrap --ref ADMIN1` on a device whose key `ADMIN1_pub`
  already holds (an imported admin key, or a re-run of the same
  bootstrap) no longer stops with "'ADMIN1' already names a different
  admin key" (exit code 5) when the mesh key check finds the key on
  other ids: like any node backing an admin key, the clone is a critical
  plan warning only and the key is not regenerated. Anyone replaying the
  public key could block the bootstrap. A spare ref in no `admin_nodes`,
  or an `observed-*` row, holding the key does not count: a clone of such
  a node's key is still regenerated.
- A stored `mesh network` region whose state file names a region that is
  not valid text (a lone surrogate) is skipped; it made `mesh network`
  end in a traceback and switched the mesh key check off for every
  region, good ones included. The same goes for such a region in the
  region memo (`lorastats_regions.json`), which is now skipped, and in
  `--region` or `MESHPROVISION_LORASTATS_REGIONS` (a non-UTF-8 argument),
  which is now refused as an invalid region.
- `mesh network keys` prints only the "(no data yet)" line for a region
  without data; it went on with "Our nodes: 0 of 0", a coverage line and
  "No key finding.", which read as a clean scan before the exit code 3.
- `--dry-run` help of `mesh provision` and `mesh admin bootstrap` says it
  writes nothing to the database or the device: the mesh key check may
  still fetch week-old key data into the cache (not with `--no-fetch`).
- A database whose sheets claim huge repeat counts no longer crashes or
  exhausts memory. A repeat count of thousands of digits made `mesh db
  verify`, `mesh db list` and every other command die with a `ValueError`
  traceback (5000 digits, or a count in non-ASCII digits, fell back to 1
  instead); every count is now read as a number at most 2^24 (leading
  zeros ignored). A sheet of thousands of rows each repeated 1024 times
  (a 400 KB file) expanded to millions of rows and ran out of memory; a
  sheet past 100000 data rows is now refused (exit code 4) before they
  are read.
- An extra sheet's name is cut to 64 characters in its warning, its `mesh
  db verify` problem and the write refusal; it was printed whole, at any
  length.
- A tab in a text cell (`notes`) survives a LibreOffice save of the
  database; it came back as a space. Cells without a tab are written
  exactly as before.
- When firmware 2.8 renumbers a node during `mesh provision` or `mesh
  admin bootstrap` and the template's `admin_nodes` names the node's old
  id, the run says to change the entry to the new id (as `mesh db
  renumber` does); until then `mesh db verify` and every provision
  refuse the entry. `mesh admin bootstrap --ref <its own id>` now reports
  the new id as its `ref`, and its plan-time note says the keys go under
  the new id. A `--ref` that is another node's id is refused before
  anything is written (exit code 5): it filed that id's key rows with
  this device's key, which `mesh db verify` reported as a key clone
  (exit code 6); an unresolved `admin_nodes` entry that is a node id no
  longer suggests it.
- A template without `lora.channel_num` that changes the region or preset
  kept the device's own slot number unannounced. Such a plan now warns
  `stale_channel_num`, and on firmware 2.8 (or an unknown version) a
  region change is refused when that number is above the new slot count,
  as 2.8 then drops the whole `lora` write.
- `mesh provision` refuses (exit code 5, before anything is written) a
  change to an ITU (amateur) region on firmware 2.8 while the node's owner
  is not licensed: the firmware refuses such a region and drops the whole
  `lora` write, which then could never verify. Licensed mode is turned on
  outside meshprovision; [Firmware 2.8](docs/firmware-compatibility.md)
  says what that changes: a possible new node id, no channel keys on any
  channel, and a call-sign long name that `mesh provision` overwrites with
  the database's.
- `security.packet_signature_policy` is no longer written to a firmware
  2.8 build without XEdDSA signing (most STM32WL boards), which reports
  `has_xeddsa` false in its device metadata and stores `COMPATIBLE`
  whatever is written: the write could never verify, so the node was never
  recorded. The plan skips it with a `field_unsupported_by_firmware`
  warning that says the node neither signs nor drops unsigned packets.
- The boot-time telemetry minimum on firmware 2.8.3 and later: from 2.8.3
  (968692d82) the boot check of the default frequency slot hashes the
  primary channel's name, not the preset's, so a node with a named primary
  and a default secondary channel on a pinned `channel_num` was predicted
  wrongly (the verify then reported the raised interval unconfirmed).
  2.8.0 to 2.8.2 keep the preset-name rule.
- `mesh provision` draws a new BLE PIN from 100000 to 999999: nRF52
  firmware before 2.8.3 drops a PIN's leading zero, so about one PIN in
  ten could not pair with an nRF52 node (it paired with a random passkey).
  A row whose PIN starts with 0 on a known nRF52840 board before 2.8.3
  gets the new `ble_pin_unusable` plan warning, which says to update the
  firmware or clear the row's `ble_pin`.
- `long_name` is limited to 24 UTF-8 bytes, down from 39 (an earlier
  change to 25 was still one too many): firmware 2.8's
  `MAX_LONG_NAME_BYTES` is 24 at every release from 2.8.0 to 2.8.3 and on
  `develop`, so a longer name was cut by the device and its verify
  reported it unconfirmed. 24 bytes is safe for 2.7.x devices too. A
  template whose widest long name renders at 25 bytes or more no longer
  loads. A database row that already holds a name of more than 24 bytes
  still loads and provisions with the `name_truncation_risk` warning;
  the verify accepts the device's cut, also the `?` that 2.8.0 to 2.8.3
  put in place of each byte of a split multi-byte character, and the
  database records the name the device holds.
- A closed or dead STDERR (`mesh provision --yes 2>&1 | head`) no longer
  aborts `mesh provision` in the middle of its device writes (a
  half-written device with no row, or a verified one with no row and a
  lost BLE PIN, then exit 120): a progress line that cannot be written is
  dropped. A command whose human result goes to STDERR (`mesh db list`,
  `mesh admin list`, `mesh db verify`, `mesh template validate`, `mesh
  init`, `mesh adopt --dry-run`, `mesh peers` without `--apply`) exits 1
  when it could not print it, and a prompt refuses with exit code 5 once
  STDERR is closed, as `--non-interactive` does.
- The admin key-loss steps (the refusal's hint and
  [Security](docs/security.md)) no longer leave the lost key authorized
  under an alias: one `mesh admin import --overwrite --allow-alias`
  overwrites every label holding it (an alias such as `ADMIN1_pub` used to
  keep it), and every node listing those refs is then re-provisioned.
- A failed fetch of lorastats.pl's region list no longer overwrites a list
  another `mesh` process fetched meanwhile (which made `mesh status` and
  `mesh health` fail for a day): the newer list is kept and used.
- A command run in a working directory that was since deleted fails with
  one line saying so and a hint, exit code 2, instead of a bare
  `FileNotFoundError` (exit code 1).
- With no home directory (`HOME` and `XDG_CACHE_HOME` unset for a user
  with no passwd entry, as under some cron jobs and containers) every
  command died with a `RuntimeError` traceback, `--env-file` or not. Now
  only a command that uses the cache directory fails, exit code 2, naming
  `MESHPROVISION_CACHE_DIR`; `mesh db verify`, `mesh template validate`,
  `mesh db renumber` (no region memo to move) and the others run.
- `mesh --help`, `mesh db --help` or `mesh --version` whose output cannot
  be written (a full disk) exits 1 with the error, not a traceback and exit
  code 120.
- A command that saves the database (`mesh provision`, `mesh adopt`, `mesh
  admin bootstrap`/`import`, `mesh db forget`/`renumber`, ...) refuses a
  database directory it cannot write a file in (or another user's
  unwritable `backups/` directory) right after taking the write lock, exit
  code 4 and nothing changed. `mesh provision --enroll` in a read-only data
  directory used to write every section and a new fixed BLE PIN to the
  device first, then fail to save (the row stayed observed, without the
  PIN).
- `lora.frequency_offset` is documented in MHz, the unit the firmware adds
  it to the channel frequency in (it said Hz), and a template whose offset
  is beyond 1 MHz either way (or NaN) is refused at load: `2000`, meant as
  2 kHz, used to validate and move the radio 2 GHz out of band.
- A device with no row whose public key is recorded for a row `mesh
  provision` and `mesh adopt` could not tie it to is refused with what
  happened (exit code 5, nothing written): an archived row (`mesh db
  forget`) named with the way back (clear `archived_at` by hand, then `mesh
  db renumber OLD NEW`, with `--force` when the device's id is not the
  key's derived id), or a row moved to the key's derived id while the
  device reports another id again on firmware < 2.8 (upgrade it, or `mesh
  db renumber NEW OLD --force`). `mesh provision` used to call it a clone
  of an admin-bearing key "whose key would change", and `mesh adopt --yes`
  recorded the key under a second row (`mesh db verify` then exit 6).
- A human report (`mesh health`, `mesh network`, `mesh remote diff
  --dry-run`, `mesh db backup --list`, `mesh status`) that could not be
  written to STDOUT, such as `mesh health > report.txt` on a full disk,
  exited 120 with `Exception ignored ... <stdout>`; it now fails with exit
  code 1 and the error, as documented and as `--json` already did.
- A refused key change whose reported key is another ref's (a clone or an
  impostor) no longer calls the node "this admin node": it may back no
  admin key at all. The hint names the node instead.
- Without the system's time zone data every command, `--help` included,
  died at import looking up Europe/Warsaw. The zone is now loaded only when
  a lorastats.pl time needs it, and its absence is a clear error (exit 2)
  naming the OS `tzdata` package; no dependency was added.
- On a STDOUT whose encoding cannot hold every character, a name such as
  `Łódź` or the `…` in `mesh status` ended the command with a
  `UnicodeEncodeError` traceback (`mesh adopt --json` before the database
  was written). Human output now prints `?` for such a character and
  `--json` escapes non-ASCII as `\uNNNN`; UTF-8 output is unchanged.
- A project directory whose path holds a non-UTF-8 byte, with the contact
  set in its `.env`, made every later command exit 2 on settings
  validation. The `.env` path is now kept in a terminal-safe form.
- `mesh adopt` from a source without names (a backup without an owner, a
  NodeDB not yet repopulated) warned "'' does not match the configured
  pattern -- recorded as-is" although the recorded names are kept; an
  empty name is no longer checked.
- `mesh adopt --from-backup` of a node firmware 2.8 renumbered (its public
  key recorded under the old id, `myNodeNum` or `--node-id` the id derived
  from it) reported conflicting evidence and suggested `--force`, which
  either refused anyway or filed the backup under the old id. It now names
  `mesh db renumber OLD NEW`, `--force` included.
- A pending keypair `mesh db renumber` could not move (a full disk, say,
  after the row was saved) stayed under the old id forever: the next
  `mesh provision` of the new id never looked at it. It now takes it when
  the device holds both halves, reports the id derived from it and the old
  id has no row, and removes it once the database is updated; the warning
  says so.
- SIGTERM or SIGHUP (a dropped SSH session) while a device is connected
  ended `mesh provision` at once: an open settings transaction was never
  committed (firmware 2.6/2.7 then reverts the device on its next power
  cycle), no pending-keypair message was printed and the connection was not
  closed. Both now act like Ctrl-C and exit 130 with
  `Interrupted by SIGTERM.` (or `SIGHUP`); a second signal still ends a hung
  process, except a SIGHUP within 2 seconds of the first (a dropped SSH
  session delivers SIGHUP twice, which ended the cleanup the first one
  started), and SIGHUP stays ignored under `nohup`.
- `--ble-address` with a lower-case MAC (`aa:bb:cc:dd:ee:ff`) found no
  device, since the library matches exactly and reports MACs in upper
  case; a MAC-shaped value is now upper-cased (names are left as given).
- A directory at the database path is reported as one (exit 4) instead of
  "Node database not found, run `mesh init`"; a database under a directory
  you cannot search is a database error (exit 4) instead of a bare
  `PermissionError` (exit 1); an unreadable backup directory is an error
  instead of "No backups found"; and `mesh init` reports a file standing
  where a directory should be created as a configuration error naming the
  path instead of a bare `FileExistsError`.
- The provision maintenance note and `mesh health`'s region reason no
  longer say "carried 0.0% of relayed traffic" for a node whose relay
  byte is ambiguous, unknown or another node's: they say it is credited
  with none and give the byte's resolution, as `mesh network impact` does.
- With a single lorastats region (`--region` or the environment), `mesh
  status` and `mesh health` now remember the region each node was found
  in, so `mesh network` no longer stops with exit 2 asking for a `mesh
  status` run; the request count is unchanged.
- `mesh network` exiting 3 after a failed fetch now says why on STDERR,
  as it already did with `--no-fetch`.
- `mesh adopt --from-backup` that cannot tell the node id no longer has
  its refusal and `--node-id` advice replaced by an error from the
  advisory loranet lookup (an untrusted cache directory or a placeholder
  contact): the lookup is skipped with a warning and nothing is sent.
- Network fetches refuse a response naming more than one
  `Content-Encoding` (`gzip, gzip` decoded to hundreds of MB before the
  size cap could stop it), and a redirect to a malformed IDNA host such
  as `https://xn--/` is an invalid-redirect error instead of a traceback.
  A `Retry-After` date with an absurd year is ignored like any other bad
  value instead of a traceback, and a stored key-audit entry whose
  severity is not a string is dropped instead of crashing the load.
- Reading the database is bounded against two more crafted files: a zip
  member that declares a small size is read in 64 KiB pieces, so it no
  longer inflates in full (hundreds of MB) before failing its CRC check;
  a member compressed with anything but stored or deflated is refused;
  and a `<text:s text:c="N"/>` run of more than 4096 spaces (or more than
  1 MiB of them in one part) is refused instead of exhausting memory.
  Each is a "not a readable ODF spreadsheet" error (exit 4).
- Re-adopting an observed node with `mesh adopt --from-backup` and only a
  node-db export no longer wipes its recorded admin keys: such an export
  carries none, so the recorded `authorized_admin_keys` and
  `unregistered_admin_keys` are kept, the report says so, and `--json`
  has `admin_keys_reported: false`. A profile or a live device that
  reports no admin keys still clears them. The same holds for a profile
  that carries only some sections (owner only, or lora only): an absent
  section no longer reads as its defaults (region `UNSET`, role `CLIENT`,
  the recorded admin refs wiped as "reported: none"); only the sections
  the profile has replace what is recorded.
- `mesh admin import --overwrite` of a ref that nodes authorize, with no
  alias still holding the old key, no longer finishes silently: it names
  those nodes and says to re-run `mesh provision` on them, since the
  devices keep the old key until then.
- The quick start no longer dead-ends: with `ADMIN1` listed in
  `admin_nodes`, `mesh admin bootstrap --ref ADMIN1` refused (exit 5),
  telling you to run `mesh admin bootstrap`. That one entry is now left
  out of the run while it has no `Keys` row, with a note; with no other
  entry the device keeps the admin keys it holds, and a template with
  `security.is_managed: true` is refused instead. When another listed
  entry is unregistered too, the bootstrap no longer refuses naming it
  (whose own bootstrap refused naming this one): it plans no admin keys,
  so the device keeps the ones it holds (any key that fails the weak-key
  audit is still removed), and the note
  names the
  unregistered labels and says to run `mesh provision` on the node once
  all are registered. The note now prints only after every refusal has
  passed. `mesh provision` still refuses an unregistered entry, and its
  hint now names `--ref` and the label. The
  README and `mesh init`'s next steps register admins before `mesh db
  verify`, and no longer say `mesh db restore --known-good` undoes a
  template edit.
- `mesh status` piped or under cron (80 columns) cut every cell short:
  with the Node column hidden by default, the short name showed as `MT…`
  and no two rows could be told apart. The Node, Short and Status columns
  are now never cut or wrapped; the other columns are squeezed instead.
  A node with no short name shows its node id under Short, so two such
  rows differ in the default view too. `--json` is unchanged.
- A template `device.tzdef` longer than 64 UTF-8 bytes is refused when the
  template loads. The firmware's field holds 64 bytes, and a longer string
  dropped the whole device config write in the middle of `mesh provision`.
- `mesh network` with no active nodes in the database (and no `--region`)
  says so and suggests adopting or provisioning a node, instead of telling
  you to run `mesh status`, which finds no region either.
- A `.env` file that is not UTF-8 (saved as cp1250 or latin-1, found by
  the upward search or given with `--env-file`) is refused with an error
  naming the file, instead of a traceback on every command. A path in
  `MESHPROVISION_DB_PATH`, `MESHPROVISION_TEMPLATE_PATH`,
  `MESHPROVISION_CACHE_DIR`, `MESHPROVISION_KNOWN_BAD_KEYS`, `--db-path`,
  `--template-path` or `--env-file` that starts with `~user` for a user
  that does not exist is refused naming the setting, also instead of a
  traceback.
- `mesh db verify` names a stale formula, a coerced cell or extra content
  once (`Nodes.E2: cached ...`), not as `Nodes.Nodes.E2: Nodes.E2: ...`.
- `--ble-address` given a device's advertised name (`Meshtastic_ab3c`) no
  longer loses the node after provision renames it: the firmware builds
  that name from the short name, so the reconnect that verifies the writes
  found nothing and the run stopped mid-plan. Reconnects now go to the
  address the name first resolved to.
- `mesh network` no longer downloads a region's whole day of raw packets on
  every run when its cache directory cannot be written: the 15-minute
  budget is recorded only there, and that write failed silently. The raw
  fetch is now skipped and reported as a failure naming the directory
  (exit 7). `mesh health` warns once when it cannot keep the histories it
  fetched.
- A full disk or a read-only filesystem while saving the database is the
  database error, exit 4, naming the file, in every command (`mesh admin
  import`, `mesh db forget`, `mesh adopt` and the rest), with the file
  left as it was; it exited 1 with a bare `OSError` outside `mesh
  provision`.
- Content added to the database in LibreOffice outside mesh's columns, a
  sheet of your own, a cell right of a sheet's last column (a titled
  column of your own included, however far below the data), a drawing,
  image, text box or chart, or the hidden cells of a merge there, is no
  longer deleted without a word by the next command that saves the file.
  Read commands still load it and warn, naming the sheet or cell; `mesh db
  verify` reports it as an `extra_content` error (exit 4); and every command
  that writes the database (`provision`, `adopt`, `admin`, `db forget`, `db
  renumber`) refuses at the start, exit 4, before it touches a device or
  the file. An empty extra sheet, blank cells and comments are not content.
  `mesh db restore` still runs: it keeps the replaced file whole as its
  pre-restore backup. Its refusal names those read commands with the
  invocation's `--db-path`, so running them as printed checks the same
  file. A header error's hint for missing trailing columns
  now names `mesh --db-path new.ods init --yes` (an empty database with
  the current layout) instead of a script an install does not ship.
- A loranet uptime past 32 bits (or a negative one) is left out of the
  node's entry as a coercion failure: one past `timedelta`'s range, for a node
  lorastats also reports a `LastBoot` for, crashed the whole `mesh status`
  table (and `--watch`) with a traceback.
- A known-bad-keys blocklist saved with a UTF-8 byte-order mark loads (the
  mark broke its first-line comment: `mesh db verify` exited 6), and one
  that is not UTF-8 is a key-material error naming the file instead of a
  raw `UnicodeDecodeError`. `scripts/update_known_bad_keys.py` reads both
  its source and its target the same way.
- The `is_muted` docs said a muted channel's traffic is not relayed: it
  only silences notifications; what a node relays is unchanged.
- The "Another mesh command is using the node database" hint no longer
  blames only `mesh provision` or `mesh admin`: `mesh adopt`, `mesh db
  forget`/`renumber`/`restore` and `mesh init` take the same lock (`mesh
  adopt` can hold it at its confirmation prompt), and the docs now list
  them all.
- `mesh adopt --json` reports `"firmware_vulnerable": null`, not `false`,
  when the firmware version is missing (always so for a `.cfg` backup) or
  cannot be parsed: whether it is inside the CVE-2025-52464 window is then
  unknown, as the report's own warning says.
- `mesh adopt --from-backup`'s `--node-id` hints print the bare hex id
  (`--node-id a0cb5cc4`): the `!a0cb5cc4` they printed triggers bash history
  expansion when pasted unquoted.
- More commands that messages name now repeat the `--db-path` (and
  `--template-path`, `--env-file`) given on the command line, as the
  others do: restoring an unconfirmed known-good copy by path (now also
  shell-quoted), `mesh adopt --show-admin-keys`'s `mesh admin import`
  lines, the `mesh db renumber` refusal, `mesh provision`'s `mesh network
  impact` note, the blank-row database error's `mesh db verify` and `mesh
  admin import`'s usage example. Copied as printed, they acted on the
  default database.
- Text with a `:name:` run in it (a database path such as `site:ab:1.ods`,
  a BLE address such as `C0:AB:CD:12:34:56`, a node name in a table) now
  prints as given: Rich used to replace the run with an emoji, also inside
  the commands the hints ask you to copy.
- `mesh db backup --list` with only the known-good copy says "No
  timestamped backups found." under its line, not "No backups found.".
- `mesh db backup` of a database that does not load still copies it, but
  now warns and skips `--retention` pruning: repeated runs (cron) used to
  push the last good backups out with copies of the broken file.
- A missing database now gets the same "Node database not found" error
  and `mesh init` hint (exit code 4) from `mesh status`, `mesh health`
  and every `mesh network` view, also with `--no-fetch`, as from `mesh db
  list`; they said "Could not read ...: No such file or directory" with a
  `sudo chown` hint.
- A contact whose domain has an empty label (`me@x..pl`) or a number as
  its last label (`me@999.1.1.1`, `me@1.2.3`, which are no IP addresses)
  is now refused like the other contacts that reach nobody (exit code 2).
- `mesh db backup --backup-dir DIR` no longer changes an existing
  directory's mode to `0700` (dropping a shared directory's group access
  and setgid bit); it makes `DIR` owner-only only when it creates it. The
  default `backups/` directory beside the database is still kept `0700`.
- `mesh peers --apply` (and the `sync_peers` step of `mesh provision`)
  reported "Peers synced" with exit code 0 when a different device
  answered the read-back reconnect and already held the planned contacts;
  it now names the device that answered and reports every planned node
  unconfirmed (exit code 5).
- At `-vvv`, a `meshtastic` or `bleak` log record's traceback is withheld
  when it may carry key material (an exception raised with a raw frame in
  its text used to print the frame in full); the record itself still
  appears.
- `mesh network <view> --no-fetch` with nothing stored for any selected
  region still exits 3, but now says so on STDERR (`No stored data for
  <regions>; run without --no-fetch to fetch it.`) instead of a normal
  looking report alone, and `mesh health` on a database with no active
  nodes prints only its notice, not an empty table, as the entry above
  under Changed already said.
- `mesh db renumber` of an archived node now gets the same hint as
  `mesh provision` and `mesh adopt` (clear its `archived_at` cell by
  hand), as the docs said; `mesh adopt --no-lookup` and
  `--no-channel-psk` without `--from-backup` are refused (exit code 2)
  like `--node-id`, instead of being silently ignored; the no-device hint
  no longer repeats the error; and `mesh admin import` names the `REF`
  whose key is not valid base64, with a hint where to copy it from,
  instead of an internal `public_key` field.
- A command named in a hint now repeats the `--db-path`, `--template-path`
  and `--env-file` given on the command line. Run as printed, `mesh db
  restore --known-good` from a run with `--db-path ex.ods` restored the
  default database instead (after a confirmation naming it), `mesh init`
  created nothing at the path in question, and `mesh db backup --list`
  listed another database's backups.
- A template that gives one key twice in a mapping (a pasted second
  `region:` in `lora:`) is refused with exit code 2, naming both lines,
  instead of silently meaning the last value. A key a YAML `<<` merge
  brings in may still be overridden.
- `mesh adopt --from-backup` no longer reads a backup's impossible values
  as real ones: a node-db export whose `myNodeNum` is a reserved or the
  broadcast number is refused (an entry with one is skipped with a
  warning), a profile value marked `base64:` that is not base64 (which
  read as no key at all) is refused, and so is a fractional number for an
  enum (role `1.5` read as `CLIENT_MUTE`).
- A server that trickles its answer no longer holds a request for as long
  as the size cap lasts, four times over: a response body still arriving
  after ten minutes fails the request once, without a retry.
- A database file without a suffix (`--db-path fleet`) no longer gets a
  backup that `mesh db backup --list`, restore and pruning never see when
  two backups claim the same timestamp: the `-1` collision mark went
  into the timestamp instead of after it.
- `mesh db restore` of the oldest of 20 backups no longer deletes that
  backup before the database is replaced: the pre-restore backup pruned
  it first, so a failing write lost its content. Old backups are now
  pruned only after the restore succeeded.
- `mesh network keys` no longer reports a node renumbered with
  `mesh db renumber` as critical "our key on another id" (exit code 6) for
  the 30 days its old id stays stored: the old id heard only before the
  new one is the same firmware 2.8 migration, reported as info.
- The "database is locked" message no longer names a negative or
  impossibly large pid read from a damaged lock file.
- A Bluetooth connection whose configuration handshake fails or times
  out is now closed. The meshtastic library left the link up with no way
  for mesh to close it, so the device stayed connected and could refuse
  the next attempt. Tested against a fake interface only, not yet on
  hardware.
- `mesh status --stale-after` or `--offline-after` with a value so small
  it rounds to zero (`1e-300`) now hints that the value rounds to zero,
  not that `--stale-after` must be less than `--offline-after`.
- A loranet.pl time ahead of the clock (a gateway's `seenBy` time,
  `lastDeviceMetrics` or `lastMapReport` more than 5 minutes after the
  read) no longer becomes the node's last-seen time. It used to win, and
  the merge then dropped it whole, so a node heard minutes ago showed as
  never seen in `mesh status` and `mesh health` (and failed
  `--fail-on-offline`); a future time on the node's own topic also showed
  a green "recent" self-uplink mark.
- `mesh network` no longer fails for good when a region's raw packets
  outgrow their size cap (now 128 MiB, up from 48 MiB, the HTTP client's
  ceiling; other responses keep 64 MiB) (`the response body is larger than 50331648
  bytes`). A refresh that is too large is retried with a shorter window
  (the last day for a first refresh or one more than two days after the
  previous fetch, then halved down to a few hours); the
  hours left out stay unanswered, never read as silence.
- `mesh network relays` no longer reads a loranet device-metrics time
  ahead of the observation as when a relay's metrics were taken: a relay
  up for two hours with a time a day ahead showed `rebooted <1h ago`,
  and its JSON `metrics_at` was in the future. That time is now left out.
- The `--help` of `mesh db backup`, `mesh db restore`, `mesh admin
  import`, `mesh admin bootstrap` and `mesh adopt` no longer shows
  internal function and module names (`refresh_known_good`,
  `run_provision`, `meshprovision.db.locking`, ...) or a note meant for
  maintainers; otherwise unchanged, and `mesh db restore`
  now spells `--known-good` in one piece.
- `mesh health`'s hint when it has no lorastats region list (none
  configured and lorastats.pl's page unreachable) no longer tells the
  user to pass `--region`, which `mesh health` does not have; it names
  `MESHPROVISION_LORASTATS_REGIONS` only. `mesh status` still names
  both.
- `mesh health` drops a stored last-heard time more than 5 minutes ahead
  of the clock (a corrupt or hand-edited history, or one written while
  the clock was set ahead) when it reads the history: such a time no
  longer survives every refresh and judges a silent node `ok`, "Last
  heard: in the future". Likewise `mesh network keys` drops a key
  sighting last heard that far ahead, which never aged out and stayed
  the node's newest key.
- A corrupt HTTP cache entry (an infinite status code, a refresh time too
  large for a float, or JSON nested too deeply to decode) is now a cache
  miss and deleted, as every other corrupt entry already was, instead of
  a raw `OverflowError` or `RecursionError` on every run that asked for
  that URL. A known-good provenance file or a pending-keypair file nested
  too deeply reads as unrecorded or as nothing pending, with the same
  warning as any other malformed one, instead of a `RecursionError`.
- `mesh status`, `mesh health`, `mesh network` and the other commands
  that read the remembered lorastats regions or the cached region list
  no longer stop with a raw `OverflowError` on every run when a time in
  either file is an integer too large for a float (a corrupt or
  hand-edited file): such a time is never current or fresh, like any
  other time out of range.
- `mesh status` and `mesh health` ignore a loranet device-metrics time
  more than 5 minutes ahead of the clock, as they already did a last-seen
  time: the battery level it dates (an old 95%, say) no longer counts as
  the newest reading, beating a fresh low level from the node's history
  and hiding a critical battery. The level itself is kept, undated.
- A lorastats.pl last-seen or last-boot time more than 5 minutes after
  the record was read (lorastats' clock was wrong) is now dropped when it
  is parsed: such a record no longer beats an older, correct one from
  another region, `mesh status` no longer shows the time as the last
  boot, and `mesh network` no longer counts the node as heard in the
  window or shows that time.
- `mesh health --no-fetch` and `mesh network ... --no-fetch` no longer
  stop with a raw `ValueError` (year out of range) when a cached time lies
  past every date a computer can show (a corrupt or hand-edited cache
  value): such a stored refresh or last-heard time reads as unknown (the
  region shows "no data yet"), a key sighting at such a time is dropped,
  and any time out of range is shown as `-`.
- Closing a device connection no longer prints an "Exception in thread"
  traceback to stderr after a command that worked when the BLE stack or
  the serial port raises its own error on close (a `BleakError`, say):
  any such error is now logged at debug level, as an `OSError` already
  was.
- `mesh status` and `mesh health` ignore a last-seen time more than 5
  minutes ahead of the clock, as a gateway with a wrong clock or a
  corrupt loranet epoch reports: it no longer outranks every other
  source's and keeps a node that went silent `online`, "in the future",
  with no silence finding. A node seen only at such a time counts as
  never seen.
- `mesh health` and `mesh network` no longer build an empty hour for every
  hour back to a lorastats row with a bogus old time (1970, say) on a
  node's or region's first refresh, which took hundreds of MB and
  minutes, or never finished: silent hours now start at most 30 days
  back, the history's retention.
- `mesh provision`'s refusal of a device preset the template's region
  does not run, on a firmware 2.8 node already in that region, no longer
  says the write "could never be verified": 2.8 clamps such a preset to
  the region's default (`LONG_FAST` in `EU_868`), and the message now
  says so, a radio move the plan cannot verify. The refusal stays; a
  preset of a sibling EU region, which 2.8 switches the region for, keeps
  its message.
- `mesh health` dates a hardware model drift by when the source that
  reports the model last saw the node, not by the newest time any source
  saw it: a model only an older observation carries (a newer source
  without one) is no longer taken as heard after the row's last update,
  and its `seen_at` is that observation's time.
- `mesh remote diff --dry-run` plans the `security` reply at 142 B, an
  estimate labelled `estimated` (also `reply_size` in `--json`), not at
  the 174 B labelled `measured` that a firmware 2.7.26 reply carrying the
  private key took: the plan reads `security` only from firmware 2.8.0
  on, which leaves the key out. A full diff of a 2.8 node costs a relay
  slightly less (0.25 s on `LONG_FAST`).
- `mesh remote diff --dry-run` no longer says "below firmware 2.8.0" in
  its `security_skipped` note and `security_below_2_8` refusal when the
  database records no parseable firmware version for the node: it says the
  version is unknown. A node not in the database gets neither finding.
- A `mesh provision` interrupted after writing a fresh key no longer says
  the next `mesh provision` recovers the keypair automatically: when
  firmware 2.8 renumbered the node and its old row exists, that run
  refuses until `mesh db renumber OLD NEW` has moved the row. The message
  now says to run that command first when the next run names it.
- A template that leaves `lora.modem_preset` to the device no longer
  ends a `mesh provision` run unconfirmed, with no reason given, on a
  firmware 2.8 node set up in another region whose preset the template's
  region does not run (a US node on `SHORT_TURBO` moved to `EU_868`):
  2.8 drops that `lora` write, as it also changes the region. Such a plan
  that writes `lora` with `lora.use_preset` is now refused (exit code 5,
  before writing anything, on `--dry-run` too; `mesh admin bootstrap`
  too) on firmware 2.8 or an unparseable version. Older firmware runs
  `LONG_FAST` in place of a preset wider than the band and is not
  refused.
- The hint for a missing template names the example template where it
  is, `src/meshprovision/examples/template.example.yaml`, not a
  `config/template.example.yaml` that does not exist.
- The plan predicts the boot-time position minimums when the first
  channel sharing a position is a default channel by the precisions the
  commit's reboot reads (before this run's `default_channel` write), not
  only by the planned ones: a named primary that starts sharing a position
  with this run, ahead of a default secondary that already shares one, no
  longer ends the verify with `position.position_broadcast_secs`
  unconfirmed.
- After a firmware 2.8 renumber that the verify proved while another field
  stayed unconfirmed, `mesh provision` names `mesh db renumber OLD NEW`
  (which moves the row and this run's pending keypair) for a node with a
  database row; it said the next `mesh provision` would find the keypair,
  which that run refuses while the old row exists.
- `mesh provision` (also `--dry-run` and `mesh admin bootstrap`) no longer
  stops with a Python traceback when the template leaves
  `lora.modem_preset` to a device reporting a firmware version before 2.8
  and a 500 kHz preset (`SHORT_TURBO`, `MEDIUM_TURBO`, `LONG_TURBO`), puts
  it in `EU_868` and sets a non-zero `lora.channel_num`: for example a `US`
  node on `SHORT_TURBO` that the template moves to `EU_868`. (A device
  already in `EU_868` reports `LONG_FAST` there once its radio has
  started.) That firmware runs `LONG_FAST`'s parameters for such a preset
  in `EU_868`, so the plan counts `LONG_FAST`'s one frequency slot.
- `mesh provision` predicts the `lora.tx_power` the firmware holds from
  the device's firmware version: `EU_433`'s limit was 12 dBm before 2.7.11
  and `TH`'s 16 dBm before 2.7.21, so the verify no longer reports a
  mismatch on such a node (`tx_power_limited_by_region`).
- A template with `lora.override_duty_cycle: true` in a region with a
  duty-cycle limit (10 % in `EU_868`, 2.5 % in `EU_866` for all but
  `ROUTER` and `ROUTER_LATE`) loads with a warning
  (`duty_cycle_overridden`): the firmware then stops enforcing the limit,
  and the node can transmit for longer than the region's rules allow.
- `--json`'s per-section `reboots_device` for `lora` follows the device's
  firmware: before 2.8 a `lora` write alone reboots for a change of
  `use_preset`, `region`, `modem_preset`, `tx_power`, `frequency_offset`,
  `channel_num` or `sx126x_rx_boosted_gain` (it named only the region and
  preset), and from 2.8 it never does. The plan-level reboot is unchanged:
  the settings commit always reboots.
- The plan's `region_change_reboots` warning (the radio moves to other
  frequencies or modem settings) also covers a change of `lora.use_preset`,
  `lora.channel_num` (unless the node stays on its frequency slot, as it
  always does where the preset has a single slot in the region, and on a
  two-slot preset from 0 to the slot the primary channel's name picks)
  and `lora.frequency_offset`, and names the changed fields.
- On firmware 2.8 the plan predicts the boot-time telemetry minimum of a
  default channel for every `lora.channel_num` the firmware counts as the
  preset's frequency slot, not only for 0: at boot 2.8 takes that slot
  from the preset's name, and counts 0 and one above the slot count too.
  In `EU_868` that is every `channel_num` on a 250 kHz preset, so a node
  with `channel_num: 1` held 1800 s while the plan expected the template's
  interval, and the verify reported a mismatch.
- `mesh provision` refuses a plan that writes a `lora.channel_num` above
  the preset's frequency slot count in the region (exit code 5, before
  anything is written) to firmware 2.8 or an unknown version, which stores
  another slot (or drops the write when the region changes too), so the
  verify reported a mismatch on every run; in `EU_868` the 250 kHz presets
  have one slot and `LONG_MODERATE` and `LONG_SLOW` two. On older firmware,
  which keeps the value but wraps it, the plan warns (`channel_num_wraps`).
- `mesh provision` refuses a plan that writes `lora` (exit code 5, before
  anything is written) when the device's firmware cannot run the
  template's region or preset, or reports no parseable version. Firmware
  2.7 has the region codes `EU_866` and `EU_N_868` but no frequency plan
  for them, so it transmitted on 902-928 MHz with them, outside the band
  legal in Poland; a preset the firmware has no radio parameters for (the
  `LITE_*`, `NARROW_*`, `TINY_*` presets and `MEDIUM_TURBO` before 2.8.0,
  `LONG_TURBO` before 2.7.17) ran `LONG_FAST`'s under the channel name
  "Invalid", off the default LongFast channel.
- A template whose `lora.modem_preset` its region does not run is refused
  at load, with the reason: in `EU_868` firmware 2.8 runs `LONG_FAST` in
  place of a turbo or tiny preset and switches the node to `EU_866` or
  `EU_N_868` for a `LITE_*` or `NARROW_*` one (or drops the whole `lora`
  write when it also changes the region), and older firmware cannot run
  them there either, so the write could never be verified.
  `VERY_LONG_SLOW` (which no firmware from 2.6 on runs) and the regions
  `EU_874` and `EU_917` (no firmware has a frequency plan for them) are
  refused too; `LONG_SLOW` loads with a warning (`preset_deprecated`).
- Without the `meshtastic` protobufs (their built-in fallback tables), the
  template now accepts the presets `TINY_FAST`, `TINY_SLOW` and
  `MEDIUM_TURBO` and the regions `ITU1_70CM`, `ITU2_70CM`, `ITU3_70CM` and
  `ITU2_125CM`, as it does with them.
- A plan that writes a new node key (a FACTORY node,
  `--force-regenerate-key`) to firmware older than 2.8 warns
  (`peers_keep_old_key`) that the node id stays and that other nodes
  holding the old key keep it, so their direct messages and remote admin
  to the node fail, and names the expected remedy, not yet tried on a
  device (`meshtastic --remove-node` on each, then `mesh peers`). `mesh
  peers` says the same when the device holds a different key for a fleet
  node.
- `mesh provision` refuses a plan that switches `lora.use_preset` to
  `false` on a node holding 0 for its bandwidth, spread factor or coding
  rate, as a node on a preset does (exit code 5, before anything is
  written). The template cannot set those, so the `lora` write sent the
  node's 0s, which the firmware uses or replaces with a default of its
  own: a `lora` section with bandwidth 0 crashed firmware 2.6 and 2.7 in
  the simulator.
- A template `lora.tx_power` above the region's limit (27 dBm for
  `EU_868`), or 0, no longer fails verification on every run: the firmware
  holds the region's limit in its place unless the owner is licensed, so
  the plan warns (`tx_power_limited_by_region`), the verify accepts the
  limit, and the next run plans no change.
- `mesh provision` no longer sends a `lora` section that would take the
  node off the air (region `UNSET`, `tx_enabled: false`) or keep its own
  packets from going past its direct neighbours (`hop_limit: 0`) with a
  value the template does not ask for, as a `lora` write built on an
  incomplete device read would: the firmware takes such a section without
  an error. The section fails before it is sent, and nothing after
  it is written.
- `mesh provision` refuses to write `device.rebroadcast_mode: KNOWN_ONLY`
  (exit code 5, before anything is written) unless the device reports
  firmware older than 2.8.0. In that mode firmware 2.8 drops every packet
  from a sender it has no user record for, which includes the connected
  client itself: the verify could not read the node back, and the node
  could no longer be configured over USB, BLE or TCP. On older firmware, which still takes
  the client's admin messages, the plan warns (`known_only_ignores_client`)
  to change the mode before upgrading.
- `mesh provision` no longer gives a new key (renumbering it on firmware
  2.8) to a database node that reports neither a public nor a private key
  while its region is set, which is an incomplete read or a lockdown build
  hiding its security settings: it refuses (exit code 5) and suggests a
  reconnect, or `--force-regenerate-key`. A node whose region is unset
  still gets one.
- The plan printout says "Applying this plan reboots the device." for
  every plan the settings commit applies (the commit always reboots), not
  only for a region, preset or security change; a plan that only writes
  `default_channel` applies without a reboot and no longer claims one, nor
  gets the maintenance warning (`--json`'s per-section `reboots_device` is
  unchanged). The `region_change_reboots` warning now says what a region
  or preset change does (the radio moves to other frequencies), and
  `default_channel_reboot_unknown` that the channel write applies without
  a reboot (read in the firmware source, not tried on a device); the codes
  stay. A failed settings commit now says to power-cycle the device and
  run `mesh provision` again. The docs no longer say the config is re-read
  after each section write: it is re-read once, after the commit's reboot,
  and the device has no rollback; they also ask to disconnect other
  clients, which share the firmware's one settings transaction.
- `default_channel.position_precision` is refused above 32 at template
  load, and a value above 15 on a primary channel anyone can decrypt (a
  stock LongFast primary) no longer fails verification on every run:
  firmware 2.8 keeps at most 15 bits there, so the plan warns
  (`position_precision_capped`) and the verify accepts 15.
- A `mesh provision` run that changes `device.role` no longer ends
  UNCERTAIN because the firmware reset this run's `is_unmessagable`,
  `rebroadcast_mode` or `node_info_broadcast_secs` to the new role's
  defaults (`ROUTER`, and `REPEATER` on firmware before 2.7.11, set
  `CORE_PORTNUMS_ONLY` and `is_unmessagable`): the verify accepts the
  role's value on that run, and the plan warns
  (`role_defaults_rewrite`), naming what the firmware resets (for `ROUTER`
  also the power section's sleep and wake intervals and the display's
  `screen_on_secs`; for `CLIENT_HIDDEN` `LOCAL_ONLY` and the firmware's
  "never" for its intervals, 2147483647, or 4294967295 before firmware
  2.7.0) and asking for a second run, which sets the
  template's values. A template with role `CLIENT_HIDDEN` loads with a
  warning (`role_never_announces`): such a node never sends the periodic
  node info broadcast, so other nodes may not learn its public key for a
  long time, and direct messages and remote admin to it can fail until
  they do.
- A template with `lora.region: UNSET`, `device.role: ROUTER_CLIENT`, or
  `device.rebroadcast_mode: NONE` with role
  `ROUTER`/`ROUTER_LATE`/`REPEATER` is refused at load: the firmware
  switches the transmitter off for the first and stores `CLIENT` and `ALL`
  in place of the others, so such a write failed verification on every
  run. `mesh provision` also refuses to write role `REPEATER` (exit code
  5, before anything is written) unless the device reports firmware older
  than 2.7.11, which still keeps it. Both messages say that the firmware
  also turns `store_forward.is_server` on when it replaces either role
  and store and forward is enabled. A region change whose new region has
  a duty-cycle limit makes the firmware set `lora.ignore_mqtt`; the plan
  now says so (`region_change_sets_ignore_mqtt`) when the template wants
  `false`.
- `mesh provision` and `mesh admin bootstrap` over a serial connection
  refuse a plan that sets `security.serial_enabled` to `false` (exit code
  5, before anything is written): the firmware stops serving its API over
  serial as soon as the write lands, so the run ended UNCERTAIN and the
  node could no longer be reached over USB. Over BLE or TCP the change is
  made, with a `serial_api_disabled` plan warning.
- `mesh provision` of a node on a default channel (a stock LongFast
  primary) with a telemetry interval below 1800 s or a position interval
  below 3600 s (the shipped example's `position_broadcast_secs: 900`) ended
  UNCERTAIN (exit code 5) on every run: the firmware raises such a value to
  its minimum at every boot, so the verify after the commit's reboot read
  back another value and the node never converged. The value is still
  written as given; the plan warns (`interval_raised_at_boot`), the verify
  accepts the raised value, and the next run plans no change. For a
  device reporting older firmware the plan predicts only what that
  firmware raises: no position interval before 2.7.18, 1800 s for the
  router roles too before 2.7.21, and before 2.7.20 the telemetry
  intervals only while the primary channel is a default one. The example
  template now sets 3600. `--json` plan changes gain `firmware_value`
  (null unless the firmware is expected to hold another value).
- The hint shown when BLE is unavailable no longer points at the `[ble]`
  extra, which installs nothing the `meshtastic` dependency does not
  already pull in; it names `bleak` itself.
- A key regeneration on firmware 2.8 (FACTORY or `--force-regenerate-key`)
  with no admin keys no longer loses the rest of the security settings
  written with it (`serial_enabled: false`, a removed admin key, a signing
  policy back to `COMPATIBLE`). Firmware 2.8 treats such a write as a bare
  key rotation and keeps its old settings, so the run failed verification
  and a revoked admin key stayed authorized until a re-run. The write is
  now sent twice when that would happen, on firmware 2.8 or a version
  that cannot be read.
- A template's `device.node_info_broadcast_secs` below 3600,
  `neighbor_info.update_interval` below 14400 or
  `power.on_battery_shutdown_after_secs` between 1 and 29 is refused at
  load. The firmware raises the first to 3600, resets the second to 21600
  and raises the third to 30 (2.7.26 through 2.8.2), so such a template was
  written and then failed verification on every run. `mesh template
  validate` now reports the field and its floor, and `mesh status` and
  `mesh health` ignore such a template with a warning until it is fixed.
- `mesh provision` of a FACTORY node, and `mesh provision
  --force-regenerate-key`, on firmware >= 2.8 ended FAILED with "database
  NOT updated": firmware 2.8 derives the node id from the public key
  (`crc32`), so after the key write and reboot the device answered under a
  new id, which the final verify treated as a device swap, leaving the
  device with the new key and the database with no row (or a row under the
  dead id). The verify now follows the node when the new id is exactly the
  one derived from the key this run wrote and the device holds this run's
  private key, then moves the row (as `mesh db renumber` does) or records a
  first provisioning under the new id, both with a note of the old id.
  Anything else (another id, no proof of the private key) is still refused.
  The plan warns beforehand (`node_id_changes`) and so does the maintenance
  warning. A save that fails after the renumber says where the node went.
- A database number cell that rounds to zero at 7 decimals from below
  (`gps_lat` `-0.00000004`, or `-0`) is stored as `0`, not `-0`.
- A carriage return in a text cell (a node name set with one from an app,
  which `mesh adopt` and `mesh provision` record as read; or `notes`) no
  longer makes the database unloadable: odfpy wrote it as an invalid
  character reference, `save` succeeded, and every later command failed on
  the file (the backup taken before the write was intact). `\r\n` and `\r`
  are now stored as `\n`, and any other control character or code point a
  spreadsheet cannot hold (lone surrogates and non-characters included)
  becomes `�` (U+FFFD) on save and on load, so a value reads back as it was
  written. `save` now also loads the new content in memory before
  writing and refuses to replace the database with anything that would not
  load (no extra cost: it was parsed after writing before).
- `--host` refuses a mistyped IPv4 address (`1.2.3.256`, `192.168.1`, `123`,
  `192.168.1.50.` with a trailing dot) instead of taking it for a hostname to
  look up, and a hostname with a line break inside it (`host\n.example`);
  every label must match in full.
- `mesh adopt`'s "already used by node" warning follows name allocation: a
  name an archived (`mesh db forget`) node had is free and no longer warns,
  and names differing only in case (`mt01` against `MT01`), which `mesh
  provision` treats as one name, now do.
- `mesh provision` compares whole-number settings exactly: a 1e-6 relative
  tolerance meant for the float32 fields made `node_info_broadcast_secs`
  10000005 equal the device's 10000000 and a `position_flags` mask with its
  lowest bit set (1048577) equal one without it, so such a change was never
  planned, and a write that read back one off was confirmed. Only
  `lora.frequency_offset` and `power.adc_multiplier_override` keep the
  tolerance.
- A node that moved to another lorastats region (re-provisioned, say) is
  reported from its new region: the region remembered for it, or the first
  one in the list that knew it, answered with the record it left behind, 20
  days old, and no other region was asked, so `mesh status` and `mesh health`
  used its old last-seen, boot, preset and region (and fetched its history
  from the old region) for as long as the old region kept the record. A
  record heard over 24 hours ago now makes the other regions be asked too,
  once each, and the freshest wins; a region failing meanwhile leaves the
  record in hand instead of failing lorastats for the run.
- `mesh health` no longer counts a node's own gateway topic as a gateway that
  heard it, as `mesh status`'s Seen By already does not: a node that only
  uplinks itself was "uplinked by one gateway only" and is now "heard by no
  other gateway, only uplinks itself"; one uplinked by itself and one other
  gateway is now "uplinked by one gateway only" (it had no finding); and a
  router uplinked by itself and two others is told to check its placement.
  GWs and the detailed report count the other gateways; `--json` keeps
  `gateway_count` (itself included) and adds `other_gateway_count`.
- `mesh health` judges a node's battery by its newest fresh reading even
  when that is external power: a node plugged in after a low reading (8 %
  in the history 10 hours ago, `101` from `mesh status` 2 minutes ago) was
  reported "battery at 8%" (critical) for up to a day, with `8%` in `Batt`.
  It is now `powered`, without a battery finding (neither low nor
  draining: the trend of the levels before is not judged on external
  power); the external-power readings of the history count too (the
  battery trend still leaves them out).
- `mesh status`'s Seen By (and `neighbor_count`) no longer count loranet's
  map-report topic (`msh/<region>/2/map/`) or the node's own gateway topic as
  a gateway: a node that only uplinks itself is seen by 0 (its packets still
  count for Last seen) instead of 2.

- lorastats answers that are used once (packet reports, decoded packets,
  gateway checks and the `/Nodes` region page) are no longer written to the
  HTTP cache and deleted right after, which cost up to about 11 MiB of disk
  writes per request (two or three per refreshed node) and could leave an
  entry behind for good when the process was killed in between.
- The lorastats region list stops reading the `/Nodes` page's links after
  the 17th region (one more than it uses). It read and deduplicated every
  link first, in quadratic time, so a hostile 2 MiB page of distinct region
  links cost about 53 s of CPU in one `mesh status`; now well under a second.
- A host that answered HTTP 429 is not asked again by any `mesh` process
  using the same cache directory until its `Retry-After` ends (at most a
  day): the cool-down is kept in `rate_limits.json` there. It used to live in
  memory only, so the next `mesh health`, or a cron'd or `watch`ed plain
  `mesh status` refreshing stale histories, asked lorastats.pl again at once
  after it had said to wait an hour. A request refused this way is not
  recorded as a failed read of the region list page.
- An unrecognised role, hardware model or region from loranet.pl is shown
  escaped (and dropped past 64 characters), so it can no longer add lines to
  `mesh health`'s detailed report: a role holding a newline printed forged
  `Verdict:` and finding lines under the node.
- A history that `mesh status` refreshes now re-judges the same run: the
  plain table's Every, Status and exit code, and with `--detail full` also its
  JSON, use the interval the refreshed history gives. They used to keep the
  role default until the next run, so `--detail full` could show `online`,
  `Every 3h` next to "WARN not heard for 4 h (expected every 1h)", and a
  node learned to be offline did not fail the run.
- `mesh health`'s `Batt` column and battery line show the reading the battery
  rule judges (the newest fresh reading from the history or `mesh status`, in
  gray when every reading is too old), so a 5-day-old 60 % from the history no
  longer stands next to "battery at 9%" from a reading an hour old; the
  detailed report says where the reading came from.
- With more than 128 active nodes, the `mesh health` histories no longer wipe
  each other: every write deleted the least recently written file beyond 128,
  which was always that of the node refreshed next, so no history ever
  covered more than one refresh and every node cost a full refetch on every
  run. The files of the nodes being refreshed are now never deleted; others
  go first, beyond 128 files (or the refreshed nodes plus 32) or 256 MiB in
  all.
- When lorastats.pl is down, the health history refresh (`mesh health`,
  `mesh status --detail full`, and the plain `mesh status` table's refresh of
  stale histories) stops at the first request that fails with a 5xx, a
  transport error or a 429: every other node (and gateway check) is reported
  as failed without a request. 20 due nodes against a 503 used to cost 80
  requests and 70 s of retry back-off (with timeouts, minutes) before the
  table was shown; now one node's 4 attempts. A 404 or unusable answer for one
  node still lets the others be asked.
- lorastats.pl's `/Nodes` page (the region list) is no longer requested by
  every `mesh status` run once the cached list is more than a week old and the
  page fails or names no region (a cron'd `mesh status` asked it every run,
  four times on a 5xx, the scraping lorastats.pl bans IP addresses for). A
  failed request is now made once, without retries, and recorded in
  `lorastats_region_list.json`; the page is not asked again for a day, by any
  process, while the stale list is used (`--refresh-regions` still asks).
- A node's expected interval is no longer learned too short when lorastats
  still holds more than a day of its reports (a first refresh, or one more
  than a day after the previous): only the last 24 h got silent hours, so a
  node heard every 6 h learned 3 h 51 m and was stale after 8 h 41 m instead
  of 13 h 30 m; its packets, telemetry and positions per hour were too high
  and its silent hours too few. Every hour from the node's oldest reception
  lorastats returned is now recorded (lorastats deletes its oldest reports
  first). Hours stored before this fix keep the bias until they leave the
  7-day window.
- `mesh --cache-ttl 0 status --watch` no longer downloads loranet.pl's ~13 MB
  node dump on every 5 s poll (about 2.6 MB/s): like lorastats responses, the
  dump is now reused for at least 60 s whatever `--cache-ttl` says
  (`--no-cache` still fetches it afresh).
- `mesh --no-cache status --watch` bypasses the cache on the first poll only.
  It used to bypass it on every poll, so a short `--interval` re-queried
  lorastats.pl once per node per poll (10 nodes at `--interval 1`: 10
  requests a second), the request pattern lorastats bans IPs for.
- A maintenance page or malformed response from loranet.pl or lorastats.pl
  (HTML served with HTTP 200, an empty or unrecognised loranet dump) is no
  longer kept in the HTTP cache, so `mesh status` (and every `--watch` poll)
  recovers on the next run instead of failing until the cache expires.
- `mesh status --watch` honours lorastats.pl's HTTP 429: a host that answered
  429 is not asked again for the `Retry-After` time it gave (10 minutes
  without one, at most a day; each poll meanwhile lists the source as failed
  and says when it will retry) instead of on the very next poll. lorastats
  responses are also reused for at least 60 s, even with `--cache-ttl 0`, so
  `--watch` with a short `--interval` can no longer send one request per node
  per poll (the per-node request storm lorastats.pl bans IP addresses for).
- `mesh status` (and `--watch`) no longer crashes with a traceback when
  lorastats.pl's HTTP 429 carries a malformed `Retry-After` header such as
  `²`: lorastats is reported as failed for that run (exit 7) like any other
  429. Only ASCII digits are read as a delay in seconds.
- Re-adopting a node (`mesh adopt`, `mesh adopt --from-backup`) no longer
  blanks its recorded short or long name when the device or backup reports
  none (a NodeDB not yet repopulated after a reboot, a backup without an
  owner). Its report no longer claims that enrolling will set a new BLE PIN
  when the database already holds one: that recorded PIN is kept and set.
- The database error for a run of too many blank rows with data still below
  it now names the row where the blank run starts; it pointed 64 rows further
  down (`Nodes.A68` for a gap starting at row 4).
- `mesh provision` changing only a node's long name no longer fails, losing
  the rename, when the device reports a blank short name, and no longer
  silently rewrites a padded short name (`AB ` became `AB`): the short name is
  now sent only when it changes. A name the device library refuses as blank
  is reported as such instead of as `Failed to set owner: 1`.
- `mesh adopt --from-backup` no longer overwrites a node's recorded position
  with 0, 0 when the `.cfg` holds a fixed position without latitude and
  longitude (only an altitude, say): such a position is now no position, as
  it already was in a YAML backup and from loranet.
- `mesh status --region` accepts any region name lorastats uses, not just
  ASCII ones: `Zachód` was refused as malformed, so nodes in that region could
  never be looked up (lorastats answers an unknown or wrong region with an
  empty list, which looked like "no lorastats data"). Names may now contain
  letters of any script, spaces and punctuation, up to 64 characters, and are
  percent-encoded in the request path; anything that could alter the path
  (`/`, `\`, `?`, `#`, `%`, control characters, `.` and `..`) is still refused.
  Region names are normalized to Unicode NFC, so the same name typed with a
  combining accent (as macOS input produces) is queried once, not once per
  spelling.
- `mesh status` (and `--watch`) no longer crashes with a traceback, for the
  whole cache TTL, when a data source returns JSON nested too deeply to decode
  or an integer with thousands of digits: that source fails like any other
  invalid response and the rest of the report is shown. A node value too
  large to represent (a 400-digit voltage or coordinate, a role with
  thousands of digits) is skipped and counted as a coercion failure instead
  of aborting the run.
- `mesh adopt --from-backup` reports a backup file that nests too deeply,
  holds an integer with thousands of digits or an impossible date, or gives
  a profile `config`/`module_config` field a number it cannot hold (an
  integer too large for a float, an infinite enum value) as invalid instead
  of crashing with a `RecursionError`, `ValueError` or `OverflowError`
  traceback.
- A database file whose XML nests elements absurdly deep (more than 256
  levels; LibreOffice writes about a dozen) is refused as unreadable (exit 4)
  instead of crashing `mesh db verify`, `mesh db restore` and every other
  command that loads it with a `RecursionError` traceback.
- A database cell holding an absurdly long integer (`gps_alt`) is reported
  as a validation error (exit 4) instead of crashing every command that
  loads the database, including `mesh db verify` and `mesh db restore`, with
  a traceback; `gps_alt` is now checked against the int32 range Meshtastic
  stores altitude in.
- A template number outside its firmware field's range (an interval above
  4294967295, a float that is not finite or overflows a 32-bit float) is now
  rejected when the template loads, including by `mesh template validate`,
  instead of failing partway through `mesh provision` after the device had
  already been renamed and earlier sections (possibly a new BLE PIN)
  written.
- `mesh status` no longer reports a node heard while the data was being
  fetched as last seen "in the future".
- `mesh status` shows `powered` instead of `101%` for a node on external
  power (`--json` still reports the raw `battery_level`, where a value above
  100 means powered).
- A database whose file name contains `[`, `*` or `?` now has its backups
  listed, pruned to the retention limit and swept of interrupted-write temp
  files: a `[...]` in the name made every backup invisible
  (`mesh db backup --list` said none existed, and none was ever pruned, so
  key-bearing copies piled up), and a `*` could clean up another database's
  stale temp files.
- `MESHPROVISION_LOCK_TIMEOUT` and `MESHPROVISION_KNOWN_BAD_KEYS` set in the
  environment no longer trigger an "unrecognized variable, ignored" warning
  (they were always honoured); set in `.env`, where they have no effect,
  they now get a warning saying so. The documented lock-timeout default is
  corrected to 60 seconds.
- `--env-file` naming a file that does not exist is now an error (exit 2)
  instead of silently running with the default settings and database (a typo
  could make `mesh provision`/`mesh adopt` write to the wrong fleet's
  database); `mesh --env-file PATH init` still creates it.
- `mesh provision --json` printed the meshtastic library's own "Maximum is 4
  characters, truncated to ..." notice to stdout after the JSON document
  when a node's `short_name` in the database is longer than 4 characters
  (e.g. hand-edited), so stdout no longer parsed as JSON. That notice (and
  any error the library prints while setting the owner) now goes to stderr.
- An unused admin-key slot read back as an empty entry counted as an admin
  key: a factory-named device reporting one was classified as foreign instead
  of factory, and `mesh adopt` counted it in "N admin key(s) will be filed
  under a synthetic observed-* ref". Empty slots are now ignored, and that
  count includes only the keys adopt actually files (a malformed key is still
  reported, but not counted).
- `name_min_capacity` and `name_capacity_strict` only checked
  `short_name_pattern`: a `long_name_pattern` with fewer names
  (`"Base Station {n}"` yields 36) passed `mesh template validate`, and
  provisioning then failed with "exhausted" at the 37th node. The check now
  uses whichever pattern runs out first and names it; under
  `name_capacity_strict: true` such a template is now refused at load.
- `mesh adopt --from-backup` given both a profile backup and a node-db backup
  of the same node recorded the node-db entry's role, overriding the role the
  profile configures, unlike every other overlapping field. The profile's role
  now wins, with a warning when the two disagree ("... using <profile>'s role
  (the profile always takes precedence)").
- A node-db JSON backup starting with a UTF-8 byte-order mark (as some
  Windows editors save it) was refused by `mesh adopt --from-backup` as "not
  a recognized backup format"; it is now read like any other.
- An admin key named twice in `admin_nodes` (a node and its
  `mesh admin bootstrap --ref` alias, holding the same key) was written to
  two of the device's three admin slots. It now fills one slot, with a
  `duplicate_admin_key_ref` plan warning naming both entries; a device that
  already holds it twice is rewritten to hold it once.
- A device name with surrounding whitespace (`"AB "`) was recorded
  stripped by `mesh adopt`, which still said "recorded as-is", and the
  next `mesh provision` reported name drift and planned to rename the
  device to the stripped name without `--rename`. A difference only in
  surrounding whitespace is no longer drift and never triggers a rename,
  and adopt now says what it records ("recorded as 'AB'").
- `mesh template validate` warned that `traffic_management` is "not a
  known Meshtastic module option"; the list of known module options is
  now the planner's own list. A module option whose firmware module has
  no on/off switch (`telemetry`, `traffic_management`, `audio`,
  `ambient_lighting`) did nothing in `enabled_options`/`disabled_options`
  except print "has no 'enabled' field" on every `mesh provision`, while
  `mesh template validate` reported the template OK; it now gets one
  load-time warning (`option_has_no_switch`) and the planner skips it
  silently. The shipped example template no longer lists `telemetry` in
  `enabled_options`. The warning for an unrecognized option now says it
  is ignored instead of "passed through unchanged", which it never was.
- A timestamp cell in the database (`first_added_ts`, `last_updated_ts`,
  `archived_at`, or a key's `created_ts`) holding a value that leaves the
  supported date range once converted to UTC, such as
  `0001-01-01T00:00:00+01:00`, crashed `mesh db verify`, `db list` and
  every other command that opens the database with a Python traceback
  (exit code 1). It is now reported like any other malformed timestamp:
  "'<column>' is not a valid timestamp" with an ISO-8601 hint, exit
  code `4`. The same kind of value in a pending-key file (`created_ts`,
  in the database's `backups/` directory) crashed every `mesh provision`
  of that node until the file was deleted by hand; the file is now
  ignored with a warning, like any other damaged pending-key file.
- A node name from loranet.pl or lorastats.pl holding a lone UTF-16
  surrogate (a `\ud800`-`\udfff` escape in the JSON, e.g. an emoji name
  cut in half) crashed `mesh status` -- table, `--json` and `--watch` --
  with a Python traceback (exit code 1), and kept crashing for as long as
  the response stayed cached. Lone surrogates are now escaped like
  control characters, so the name shows as the text `\udXXX` in the
  table and in `--json`. The same kind of name in a backup crashed
  `mesh adopt --from-backup` with a Python traceback when it saved the
  adoption: in a node-db export, a name, `hwModel`, `role` or
  `firmwareVersion` holding a lone surrogate is now dropped with a
  warning, like a malformed `publicKey`; in a YAML profile, `owner` or
  `owner_short` holding one is refused with an error, exit code `2`.
- `mesh init --contact` crashed with a Python traceback on a contact
  containing a backslash sequence such as `\d` or `\1` (a URL with a
  backslash, say), and a literal `\n` in the contact slipped past the
  line-break check and wrote a second line -- any setting, e.g.
  `MESHPROVISION_DB_PATH` -- into the new `.env`. A contact containing a
  quote or a backslash could also be read back differently from what was
  entered. The contact is now written so the `.env` loader reads back
  exactly what was entered (double-quoted and backslash-escaped where
  needed), and a contact with a control or other non-printable character,
  or with `${` (which the loader would expand as a variable reference),
  is refused with an error instead.
- A "never" timestamp from loranet.pl or lorastats.pl at the very edge
  of the supported date range -- such as lorastats' `0001-01-01T00:00:00`
  (a .NET `DateTime.MinValue` sentinel) or a loranet epoch of
  `253402300799` (9999-12-31) -- crashed `mesh status`, `--watch`
  included, with a Python traceback (exit code 1): one bad field lost the
  whole report. Depending on the value, the crash came either while
  reading the response or, in the table, only in a timezone that pushed
  it past the edge. Such a value is now counted as a field that could not
  be read, like any other malformed timestamp, and the rest of the report
  is unaffected.
- `mesh status --stale-after`/`--offline-after` given `inf` or a huge
  value (such as `1e12`), and `mesh status --watch --interval` given
  `nan`, `inf` or a huge value (such as `1e10`), crashed with a Python
  traceback (exit code 1); so did `--watch` without `--interval` when the
  cache TTL (`--cache-ttl`, `MESHPROVISION_CACHE_TTL`) was `inf` or huge,
  since the poll interval defaults to it. `--interval` now accepts 1 s up
  to one week and the thresholds up to 1000000 hours, anything else
  (including `nan`) is a usage error naming the option, **exit code `2`**,
  and the cache-TTL default poll interval is capped at one week.
- `mesh provision` took a renamed node's old name for a firmware
  truncation of the new one whenever the new name merely extended the old
  (`Base` -> `Base 2`, `MT1` -> `MT1A`). With `--no-reconnect`, which
  re-reads the name from before the write, it then wrote the old name back
  into the database, silently reverting the rename while the device kept
  the new one (the next run renamed the device back). With a reconnect,
  a rename the device never applied was reported as confirmed. A name is
  now treated as truncated only when the desired name is over the
  firmware's byte limit and the device kept almost all of it; with
  `--no-reconnect` the new name is reported written but not read back and
  recorded as is, and with a reconnect an unapplied rename is reported
  unconfirmed (**exit code `5`**) without touching the database.
- A damaged or hand-edited HTTP cache entry whose fetch time was huge or
  infinite (`1e300`, `Infinity`) made every later `mesh status` (and
  `--watch` on its first poll) crash with a Python traceback (exit code
  1) until the cache directory was deleted. An entry written while the
  clock was far ahead was served as fresh, with a future "data as of",
  until the clock caught up with it. A cached fetch time that is infinite
  or not a number, is before 1970, or is more than five minutes ahead of the
  clock now counts as stale, and the data is fetched again.
- `mesh status --watch` printed running totals since it started in its
  per-poll "cache: N hit(s), N miss(es), N request(s)" line and in each
  poll's `--json` `cache` block, so every poll after the first repeated
  the first poll's network requests although it made none. Each poll now
  reports only its own hits, misses and requests.
- A serial connect (`mesh provision`, `mesh adopt`, or any command given
  `--port`) to a path that is not a serial device -- `/dev/null`, a
  regular file, a mistyped `--port` -- or to a device unplugged at the
  wrong moment crashed with a Python traceback (`termios.error`, exit
  code 1) on Linux and macOS. It now fails like any other connect
  failure, exit code `5`; when the path is not a serial device, the hint
  names example serial ports instead of the cable/`dialout` advice.
- With a database path that is a symlink under another name (for example
  `MESHPROVISION_DB_PATH=fleet.ods` pointing at `data/nodes_db.ods`), the
  files in its `backups/` directory were named after whichever spelling
  a command was given, while every save's own backup was named after the
  real file. `mesh db backup --list` through the link showed none of the
  backups saves had taken, retention and ordering were split between the
  two names, the database got two known-good copies, and a pending-key
  file written by a `mesh provision` interrupted under one spelling was
  not found by a re-run under the other, so the key the device already
  held could not be recovered automatically. Backups, the known-good copy
  and its provenance file, and pending-key files are now always named
  after the real file. Files named after the link by an earlier version
  are still found through that same link: such backups are listed and
  pruned with the rest, a known-good copy is used until a refresh
  replaces it (and is then removed, when its provenance file names this
  database), and a pending-key file is recovered and then cleared. One
  written under a link you no longer use can be renamed by hand to
  `<real name>.pending-<node id>.json`.
- A database file damaged outside mesh (an interrupted copy, a sync
  tool, an edit that left `content.xml` cut short or not well-formed)
  loaded as "Database OK" with every row after the damage silently
  missing, and printed the whole damaged part -- private keys included
  -- to stdout. That load also refreshed the known-good copy with the
  truncated content, and the next save made the loss permanent. Every
  XML part is now checked before the file is read: a damaged one fails
  with exit code `4`, naming the part and its line and column (never its
  text), nothing is printed, and `mesh db restore --known-good` brings
  the rows back. A corrupt compressed part, a missing `content.xml`, or
  an ODF document that is not a spreadsheet failed with a Python
  traceback (exit code 1) and now fails the same way; a
  password-protected file says so, with a hint to save it again without
  the password. `defusedxml`, already installed with `odfpy`, is now a
  declared dependency.
- A database path that is a symlink loop crashed `mesh db verify`,
  `db list`, `db backup`, `db forget` and `db restore --known-good` with a
  Python traceback (exit code 1) on Python 3.11 and 3.12; on 3.13 they
  failed with a misleading message instead ("Node database not found",
  "Nothing to back up"), and a loop in a parent directory slipped past
  the earlier 3.13 guard on database writes. Every command now stops
  first with "Failed to resolve <path>: symlink loop" and a hint, exit
  code `4`, the same on every supported Python version.
- `mesh db restore` reported any failure during the restore as "<BACKUP>
  is not a valid database; nothing was restored ... Pick a different
  backup", even when the backup was fine and the write itself failed (a
  read-only database directory, a full disk) -- sending the operator off
  to discard a good backup while the real problem stayed unfixed. A
  write failure after the backup validated now reads "Could not restore
  <DB> from <BACKUP>: ..." and says the backup is fine and the database
  was not replaced; a backup that can no longer be read reads "Nothing
  was restored: ...". Only a backup whose content fails validation is
  still called invalid. The exit code stays `4`.
- A system clock behind the newest backup's name (a Raspberry Pi without
  a real-time clock after a power cut, a dead clock battery, a restored
  VM snapshot) made each new backup sort as the oldest, so once the
  retention limit (20 by default) was reached, every save, restore and
  `mesh db backup` deleted the backup it had just made -- `mesh db
  backup` still printed its path as if it existed, and `mesh db restore`
  pointed at a pre-restore backup that was already gone. A new backup is
  now never pruned by its own run, and its name continues just after the
  newest existing one, so backups list and prune in the order they were
  created; a warning says when the clock is behind.
- A node id typed on the command line that does not parse (`mesh status
  --node`, `mesh adopt --node-id`, `mesh db forget`) is now a usage error
  that names the option, **exiting with code `2` instead of `1`** (the
  code for an unexpected error); `mesh db forget` now rejects it before
  opening the database. A device that reports a node number which is not
  a valid node id is now a detection error (**exit code `5` instead of
  `1`**); when that happens on the reconnect in the middle of `mesh
  provision`, the run stops with the usual UNCERTAIN report instead of
  ending without one.
- When `mesh provision` recorded a device's proven private key for a node
  whose `Keys` sheet held only its public key, and that second database
  save failed, the run had already printed "Recorded the device's private
  key" and then ended with only the underlying error (a bare `OSError`
  exited with code `1`). The line is now printed only after the save
  succeeds; a failed save says that the node's row was saved but its
  private key still is not, that re-running `mesh provision` records it
  without changing the device, and exits with code `4`.
- `mesh adopt --from-backup` crashed with a Python traceback (exit code
  `1`) on a backup holding a number it could not use: a node-db export's
  `myNodeNum` or a node's `num` written as `NaN`, `Infinity` or a huge
  value, a YAML profile's `location` value that is not a number, or a
  latitude/longitude out of range in a YAML or `.cfg` profile's
  position. Other bad node numbers were silently changed instead (`-5`
  wrapped to `!fffffffb`, `3.7` cut to `3`). Such a file is now refused
  before anything is written, with a message naming the value (for
  example `nodes[2].num`) and **exit code `2`**; an entry with no number
  at all is still skipped, and a fractional altitude is still truncated
  to whole meters.
- When `mesh provision` stopped early, its report could leave sections
  out or describe them wrongly. A failed settings-transaction begin or
  commit printed a single failure line, with no word on which sections
  were or were not written. A stop after the commit (a failed mid-plan
  reconnect or identity check), or a failure before it, never mentioned
  a held-back `default_channel` in the "Not written" list. Now every
  section that was never sent is listed as not written. After a failed
  commit, each section already sent is reported unconfirmed (the device
  may or may not have saved it) and is not re-read. With
  `--no-reconnect`, `security` is sent inside that transaction, so it is
  now counted as possibly applied. Whenever `security` was sent but its
  `is_managed` was never confirmed (that case, a failed security write,
  or a failed final reconnect), a template that sets `is_managed` now
  gets a warning that the node may be locked to its admin keys, instead
  of nothing. A commit failure hidden by another error is now logged as
  a warning.
- `mesh provision` wrote `default_channel` to a primary channel the
  device reported as disabled -- the role the meshtastic library gives a
  channel it never received, and one the plan already reads as having no
  settings. The channel write sends the whole channel, so it could
  overwrite the real primary channel with a near-empty one, and the
  section never verified, so every run proposed it again. When the
  device reports a missing or disabled primary channel, the plan now
  leaves `default_channel` out with a `primary_channel_unavailable`
  warning (shown by `--dry-run`, in the `--json` plan's `warnings`, and
  before a real run); everything else, including `security`, is still
  written and the node is recorded. The channel write itself also
  refuses such a channel before anything is sent, as a backstop. A
  missing primary channel was also wrongly treated as a possibly-sent
  write; it is now "not written" too.
- Re-adopting a node whose public key changed, from a source with no
  proven private key (a `--from-backup` node-db export, a device that
  reports only its public key, or one whose reported private key does not
  derive its public key), recorded the new `<node_id>_pub` but left the
  old `<node_id>_priv` in place: `mesh adopt` exited 0, `mesh db verify`
  then failed on the inconsistent keypair, and `private_key_ref` pointed
  at the wrong key. `mesh adopt` (including `--dry-run`; `--force` does
  not bypass it) now refuses when an existing `_priv` row would not
  derive the public key being recorded, and never deletes or overwrites
  that row itself -- it may be the only copy of the old key. A source
  that reports a proven private key still replaces both rows. The
  "`_priv` already holds different key material" warning is also no
  longer printed for an unproven private key, which is never written.
- A `name_suffix_alphabet` with characters that differ only in case
  (e.g. `"aA"`) loaded fine, but names are compared case-insensitively,
  so each such pair yielded one usable name, not two: the reported
  capacity (`name_min_capacity` check, utilization warnings) overstated
  the namespace and allocation could hit "namespace exhausted" early.
  Such an alphabet is now a template-load error naming each colliding
  pair, as is a character that case-folds to several characters (`ß` ->
  `ss`, ligatures like `ﬁ`), which could make two different suffixes
  collide. A template that loaded before may now be refused; the default
  base36 alphabet is unaffected.
- `node_key_admin_refs` counted `authorized_admin_keys` on any
  non-archived node, including `OBSERVED` (adopted-but-not-enrolled)
  rows, as evidence a key is admin-bearing. Since `mesh adopt` records
  whatever a connected device self-reports as its own admin keys, and
  an admin's public key is broadcast on the mesh, any device could claim
  it and permanently pin that key's admin status — blocking every
  remediation path (`--force-regenerate-key`, the weak-key audit, the
  CVE-2025-52464 firmware window, a missing-key capture) for the node
  that actually holds it, with no flag to override and no recourse short
  of `mesh db forget`ing the adopted stranger node. Narrowed the
  evidence to `TEMPLATE`-managed rows only — what `mesh provision`
  itself wrote to a device, under operator control. `template.admin_nodes`
  evidence and `admin_custody.collect_admins` (display-only, `mesh admin
  list`) are unaffected.
- A node with no recorded key (`db_public_key is None`) but a complete,
  audit-clean live keypair fell through `_plan_node_keypair`'s branch
  order into a final no-op `else`, so its keypair was never captured into
  the database. Consequently `mesh admin bootstrap --ref ADMIN1` on such
  a node warned "No public key material available to register alias
  'ADMIN1'; skipping." and exited 0 without ever registering the alias.
  Security-adjacent: with no identity baseline recorded, a later device
  claiming the same node id with a different key would be accepted
  without comment. Added a first-capture branch that adopts the device's
  reported keypair (`origin=captured`) instead. A key already registered
  under another ref is still refused (`reason="capture"`), unless that
  ref is the one being bootstrapped with `--ref` -- the operator named it
  explicitly, and reaching this branch already proves the device holds
  the matching private key, so recording it rotates nothing.
- `mesh adopt`'s `adopted_record()` unconditionally overwrote `hw_model`
  and `firmware_version` from the current report, unlike the "empty is no
  new information" guard `role`/`region` already had. Unreachable from a
  live device (which always reports both truthily), but a `mesh adopt
  --from-backup` profile alone reports neither at all, so re-adopting a
  node from a `.cfg`-only backup would silently blank a value a previous
  (live or paired-node-db) adopt had recorded. Given the same
  non-clobbering guard as `role`/`region`.
- `mypy --strict` failed on a clean `pip install -e ".[dev]"` (including in
  CI, on all three supported Python versions) with `import-untyped` errors
  for `yaml` (`config/template.py`) and `google.protobuf.descriptor`
  (`provisioning/detect.py`, `provisioning/apply.py`). The `dev` extra was
  missing the `types-PyYAML`/`types-protobuf` stub packages mypy needs for
  those imports; a long-lived local venv that happened to have them
  installed separately masked the gap. Added both to `dev`.
- The stub fix above treated the symptom, not the hole: `PyYAML`,
  `protobuf`, and `pyserial` are imported directly by `src/` (`yaml` in
  `config/template.py` and `provisioning/backup.py`; `google.protobuf` in
  `provisioning/backup.py`, `provisioning/apply.py`, and
  `provisioning/detect.py`; `serial.tools` in `provisioning/discovery.py`)
  but were never declared in `[project.dependencies]` -- they only reached
  the environment as transitive dependencies of `meshtastic`. Had
  `meshtastic` ever dropped or re-scoped one, both the imports and the
  mypy gate would have broken again. All three are now declared directly,
  with version bounds matching `meshtastic`'s own. Added
  `tests/unit/test_declared_dependencies.py`, an AST-based guard that
  fails locally the moment `src/` imports something outside
  `[project.dependencies]` (an import guarded by `try`/`except
  ImportError`, like `bleak`'s, is exempt) or a mypy stub package drifts
  out of sync with its runtime counterpart.
- `mesh status`'s Short/Long columns (and the JSON `short_name`/`long_name`
  fields) rendered `-` for a node that had names on file in the `Nodes`
  sheet but wasn't reported by loranet.pl or lorastats.pl this run --
  those columns only ever consulted live observations, never the
  database. A node's name now falls back to its `Nodes` sheet row when no
  source reported one this run; a live-observed name still wins.
- Closing a device connection (`mesh adopt`, `mesh provision`, `mesh admin
  bootstrap`) could hang the process forever after the command had already
  obtained everything it needed. Root cause: a confirmed reentrancy bug in
  meshtastic 2.7.11's `BLEInterface` -- its `disconnected_callback`
  re-invokes `close()` on disconnect, including the disconnect `close()`
  itself just caused, and that second call can hang indefinitely on a GATT
  write against an already-torn-down client. `close_interface()` now runs
  the close on a background thread with a 3-second bound; if it does not
  return in time, a warning is logged and the command proceeds with its
  already-obtained result instead of hanging.
- `mesh --help` and every subcommand's `--help` no longer render the
  command's raw Google-style docstring verbatim, which used to dump
  developer-facing `Args:`/`Returns:`/`Raises:` sections (and leaked
  Sphinx cross-reference roles like `` :class:`~a.b.C` `` and rST
  literals like ` ``--flag`` `) straight into operator-facing help text.
  Help now shows only the docstring's prose, up through its first such
  section header, with roles and literals rendered as plain text.
- `mesh status`'s lorastats source no longer falls back to an unrelated
  record when no exact node-id match is found in a per-node query response;
  a non-matching record is now treated as "no observation" rather than
  filed under the wrong node's id. The unused, upstream-IP-ban-risking
  `fetch_region` bulk-dump method has been removed.
- Concurrent `mesh provision`, `mesh admin bootstrap`, and `mesh admin
  import` runs against the same database no longer silently discard each
  other's writes. An advisory sidecar file lock (`<database>.lock`) now
  serializes the load-modify-save cycle; a writer that cannot acquire it
  within `MESHPROVISION_LOCK_TIMEOUT` seconds (default 60) fails fast with
  `DatabaseLockedError` (exit code 4) instead of racing. `--dry-run` never
  takes the lock; read-only commands (`mesh status`, `mesh db verify`) are
  never blocked by it. Platforms without `fcntl` degrade to a documented
  no-op with a one-time warning, rather than failing outright.
- `mesh provision`'s post-write verification no longer crashes with an
  unhandled traceback if the device reconnects successfully but a
  subsequent read fails; it now reports the same safe "uncertain, database
  not updated" outcome as a failed reconnect, with a distinct message.
- Backup files are now written atomically (temp file, then renamed into
  place) instead of via a direct copy, so a crash mid-backup can no longer
  leave a truncated file indistinguishable from a good one. Backup
  pruning and listing now tolerate losing a race to a concurrent writer
  instead of aborting the operation that triggered them.
- `mesh db verify` now surfaces a hand-edited, LibreOffice-coerced text
  cell in its warnings list (including `--json`), not only in the log.
- Deleted `provisioning/repair.py`'s unused, already-diverged
  `build_repair_plan`/`repair_node`/`reconcile_record` functions (no
  production caller; `mesh provision` already covers drift repair via the
  functions that remain) along with a stale docstring warning that
  described a bug those functions no longer had.
- A `MESHPROVISION_LOCK_TIMEOUT` set to a non-finite value (`inf`, `nan`)
  no longer hangs `mesh provision`/`mesh admin` forever waiting on a
  deadline that can never be reached; it is now rejected the same as any
  other malformed value (see Security, below, for the follow-up that made
  this and other malformed values fail loudly instead of falling back).
- A genuine lock-acquisition failure unrelated to contention (e.g. the
  filesystem running out of advisory-lock records) is no longer
  mislabeled as "another mesh command is using the database" after
  waiting out the full timeout, and no longer names a stale process id
  left over from a previous, unrelated lock holder; it now fails
  immediately with an accurate error.
- `mesh db backup` runs that land within the same second (or race a
  concurrent backup) can no longer silently overwrite one another's
  output; backup filenames now carry microsecond resolution and a
  genuine collision fails loudly instead of clobbering. Existing
  second-resolution backup filenames still parse correctly.
- `mesh db verify` no longer aborts with an unrelated provisioning error,
  reporting zero database findings, when the configured template has more
  than 3 `admin_nodes` entries; that condition now degrades to a warning
  like every other template-loading failure, and verification of the
  database itself still runs to completion.
- `mesh status --source loranet` no longer requires `MESHPROVISION_CONTACT`
  to be set, since lorastats.pl (the only source that needs a contact
  string) is never queried on that path. Any invocation that resolves to
  include lorastats, including the default with no `--source` filter,
  still requires it exactly as before.
- `mesh provision`'s post-write verification no longer certifies a write
  as `CONFIRMED` for a device value the planner itself would consider a
  real mismatch (for example a live `1` read back where the plan desired
  `True`). The verification step now uses the same type-tolerant
  comparison the planner already used when building the diff, instead of
  a second, more permissive copy that had diverged from it and carried no
  test coverage.
- Orphaned backup and write temp files (`.{name}.tmp-{pid}-{uuid}`) left
  behind by a killed `mesh provision`, `mesh admin`, or `mesh db backup`
  process are now swept automatically, once they age past 24 hours,
  every time a new backup or write runs. The sweep is age-guarded rather
  than immediate so it can never remove a live, currently-in-progress
  backup's temp file. The same holds for the known-good safety copy's
  temp file (a full copy of the database, keys included), which any
  command, `mesh status --watch` among them, could leave behind when
  stopped mid-refresh, and for an HTTP cache entry's temp file (up to
  ~17 MB), swept after an hour when that entry is next written. Both are
  now also removed straight away when the command is stopped with Ctrl-C.
- `mesh admin list`'s table now shows each admin's weak-key audit result
  (`-`, `clean`, `warning`, or `compromised`, the last highlighted) in a
  new `Audit` column. This information was already computed and already
  present in `--json` output; only the default human-readable table
  omitted it. With no admins it prints "No admins found." instead of an
  empty table.
- A live admin key revoked by the weak-key audit while `template.admin_nodes`
  is empty (the project's documented default template shape) no longer leaves
  `mesh provision` reporting the same `admin_keys` drift on every subsequent
  run, permanently, nor `mesh admin list` crediting the revoked key with
  authority over the node. The `Nodes` row's `authorized_admin_keys` is now
  narrowed to drop the revoked ref instead of being left stale -- not
  rebuilt, since a live admin key with no `Keys` sheet row still cannot be
  named. `--json` output gains a new `key_plan.removed_admin_key_refs`
  field. (Clearing the field wholesale on every run was considered and
  rejected: it would have reported zero admins on a node that still has
  two working, healthy administrators.)
- If a device write during `mesh provision` succeeded and was verified, but
  the database save that should have recorded it then failed (the realistic
  case being the disk filling up while serializing the `.ods`), the run now
  reports that the device and the database disagree for that node, rather
  than surfacing only the underlying `OSError`. The message states plainly
  that the device write was confirmed, the database was not saved, and the
  two now disagree. Its hint says how the re-run records what the failed
  save lost: a newly generated keypair is still in the node's
  pending-keypair file and is recovered from there (never by writing
  another key to the device); a keypair adopted from the device is
  adopted again; a node that was not yet in the database is shown as
  FOREIGN on the re-run and needs confirming (`--yes` on a
  non-interactive run); and `--enroll` is asked for only when the node's
  row was one `mesh adopt` recorded as observed. **This save failure now
  exits with code `4` instead of `1`.**
- Template warnings (for example, an option named in both
  `enabled_options` and `disabled_options`) are now routed through the
  same styled warning path as database integrity warnings, instead of
  going only to the structured log. Previously, a run at `--log-level
  ERROR` dropped a template warning entirely, while a database warning at
  the same level still reached the operator.
- A live admin key that is healthy (passes the weak-key audit) but simply
  not named in a non-empty `template.admin_nodes` is no longer silently
  dropped from the device on apply. `mesh provision`'s plan now reports it
  (`security.admin_key: revoke [...] (not in template.admin_nodes)`, both
  in `--dry-run` output and `--json`), the same way a weak-key-audit
  removal already was -- previously, an admin key an operator never asked
  to remove (for example a trusted collaborator's) could be wiped with no
  warning anywhere.
- `mesh provision --allow-weak-admin-key` no longer claims a weak admin key
  "will be removed" when the key is both template-named and already live on
  the device -- the override re-authorizes it in place, so no device write
  happens, but the plan's `--dry-run`/`--json` output previously reported a
  removal that would not occur. This was a false statement in the tool's
  own security audit trail on a security-relevant field, not a data-loss
  bug: the device and database always ended up where the operator asked.
- A database-save failure during `mesh provision --enroll` now tells the
  operator up front that the node needs `--enroll` again on retry. The
  previous hint predated `--enroll`/`management`, so a literal re-run
  hit `NodeNotEnrolledError` a second time before reaching the right fix.
- `mesh provision`'s admin-key drift detection no longer
  reports a false `ADMIN_KEYS` drift for a key registered under more than
  one `Keys` sheet reference (for example `mesh admin bootstrap --ref
  LABEL`'s deliberate dual filing). The lookup used to invert `{ref:
  material}` into `{material: ref}`, silently keeping only one alias; it
  now preserves every matching ref, the same alias-aware logic `mesh
  adopt` already used.
- `mesh adopt` no longer reports a node as "not vulnerable" to
  CVE-2025-52464 when its firmware version is missing or unparseable; it
  now warns that the vulnerability status is unknown, matching the same
  function's existing handling of an unmappable region or role.
- `mesh provision` now actually records a device's own reported public
  key into the `Keys` sheet when the plan decides to adopt it rather than
  overwrite it (`security.public_key: adopt the device's reported key` in
  `--dry-run` output, firmware issue #7449's "a restored key can silently
  fail to persist" case). Previously this decision was only ever
  described, never applied: the stale `Keys` sheet row was left in place
  indefinitely, and every subsequent run re-reported the same
  `device_key_differs_from_db` warning and re-triggered an unnecessary
  device reboot. The device's own keypair is never written back to the
  device in this case -- only the database is corrected to match what the
  device already holds.
- `mesh provision --allow-lockdown` can now actually complete
  successfully. The post-write verification pass looked up every
  `security` scalar field (`is_managed`, `serial_enabled`,
  `debug_log_api_enabled`, `admin_channel_enabled`) through a lookup that
  is documented to always return nothing for that section, so a
  successful lockdown write was unconditionally reported UNCONFIRMED and
  the database was never updated, regardless of whether the device write
  actually succeeded.
- `MESHPROVISION_LOCK_TIMEOUT`'s default is now 60 seconds, up from 5.
  The write lock is deliberately held for the whole device provisioning
  conversation, not just the database save, but the old default was far
  shorter than a realistic transaction -- two operators (or one
  operator's scripted loop) provisioning two completely unrelated
  devices concurrently, this project's own normal fleet workflow, would
  spuriously collide on `DatabaseLockedError` on almost every run. The
  error's hint now also names the env var and its current value.
- `mesh status` now surfaces when a data source successfully fetched but
  silently could not parse some of the entries it returned (a new
  `skipped_entries` map in `--json`, a summary/caption line, and
  participation in the degraded exit code) -- previously a mass
  parse-failure (an upstream schema change dropping a large fraction of
  the fleet, for example) was indistinguishable from those nodes simply
  being offline unless an operator was tailing logs at WARNING.
- `mesh db verify`'s cross-fleet duplicate-key classifier no longer
  requires both colliding keys to already have a `Nodes` sheet row before
  rating the match CRITICAL -- registering an admin key via `mesh admin
  import` ahead of adopting the device it belongs to is this project's
  own documented onboarding order, and a genuine CVE-2025-52464 clone
  between two such not-yet-adopted devices was being silently downgraded
  to an informational alias warning.
- A mismatched admin keypair now exits `mesh db verify` at severity
  `critical` (exit 6) instead of `error` (exit 4), matching the severity
  `weakkeys.audit_keypair`'s own (unreached) consistency check already
  gives the identical condition.
- `mesh adopt` now actually audits live admin keys against the weak-key
  blocklist -- previously the blocklist was loaded and threaded through
  on every run but never used, so the inventory report checked firmware
  vulnerability but said nothing about a compromised or structurally weak
  admin key already on the device.
- `mesh admin bootstrap`'s pending-cross-authorization report no longer
  conflates two distinct facts when rotating an existing `--ref` onto a
  new device: it could print a false "authorize X on node Y" claim for
  an authorization that was already satisfied, while silently dropping
  the genuine pending one. Not reachable on a first-time bootstrap --
  only when re-bootstrapping an existing ref.
- Several `KeyMaterialError` catch sites (`mesh db verify`'s weak-key
  audit, `mesh adopt`'s admin-key inventory and audit warnings, the
  live-admin-key-compromise check) no longer report a bare "malformed
  key material" string -- the actual reason (wrong length, bad
  encoding, non-canonical base64) is now included, and a NodeDB public
  key that fails to decode after a write is reported as such instead of
  silently falling back to a possibly-misleading fingerprint.
- `mesh adopt` now warns when a device reports an `hw_model` value its
  enum table doesn't recognize (for example, newer hardware this
  project hasn't added yet), instead of silently recording an empty
  `hw_model` indistinguishable from the device simply not reporting one
  at all -- matching the same warn-on-unmappable-value convention
  already used for `region`/`role` in the same report.
- Opening the database in LibreOffice Calc and saving -- even a no-op
  save, like resizing a column -- no longer breaks `mesh db verify`
  with every cell reporting as a garbled mix of its column's built-in
  description and its own value. LibreOffice rewrites a saved cell
  without the cached value the loader used to prefer, and reorders a
  cell's attached comment ahead of its text; the loader now reads only
  a cell's own text, never a comment attached to it. The same bug could
  silently splice a hand-added comment on a *data* cell into that
  cell's value instead of erroring; it no longer can.
- `mesh db verify`'s header-mismatch error no longer dumps two raw
  Python tuples (every column name and description concatenated into
  one wall of text once the bug above is hit) as its only diagnostic.
  It now renders an aligned table of what was expected against what was
  found, collapsing matching columns to one summary line, and a
  best-guess hint identifying a deleted, inserted, renamed, or
  reordered column plus how to roll back. A database with both sheets'
  headers mangled now reports both in one run instead of only the first.
- `--log-level debug` could never actually surface `meshtastic`'s or
  `bleak`'s own progress logging: the third-party noise floor used
  `max(numeric_level, WARNING)`, which -- because a lower number means
  more verbose -- can only ever raise the effective minimum, never lower
  it, so requesting more detail than WARNING had no effect on those two
  loggers. Fixed by the new `-vv`/`-vvv` staging described above; a plain
  `--log-level debug` with no `-v` still leaves them at WARNING, matching
  prior behavior exactly (see the `Added` entry for what changed).
- `Ctrl-C` during a command (most notably a long, silent BLE connect) used
  to exit with no message at all, indistinguishable from a hang or a crash.
  It now prints `Interrupted.` to stderr before exiting, matching the
  existing declined-prompt (`click.Abort` -> `Aborted.`) behavior.
- A BLE connect failure raised directly by the `meshtastic`/`bleak`
  libraries themselves (`BLEInterface.BLEError`, `bleak.exc.BleakError` --
  for example "No Meshtastic BLE peripheral ... found" from the library's
  own internal re-scan) used to escape as a raw, unredacted Python
  traceback instead of the hinted `ConnectionFailedError` every other BLE
  connect failure already produces. Both exception types are now caught
  alongside the others.

- A row's data past a blank-cell gap inside a giant ODS `table:number-rows-repeated`
  block could be silently dropped on load instead of raising, and a
  sheet with an implausibly large repeated-non-blank-row count (a sign of
  a corrupted or hand-mangled file) now fails to load with a clear error
  instead of being accepted and potentially exhausting memory.
- `mesh db restore` now validates the candidate backup file before
  overwriting the live database with it, instead of only discovering a
  malformed backup after the live file is already gone.
- `mesh status --watch` now tolerates up to 3 consecutive transient
  database read failures (a concurrent `mesh db restore`, a brief
  `EACCES` while permissions are being fixed) before giving up, keeping
  the last successfully-loaded report on screen and retrying, rather
  than exiting on the very first hiccup; the non-`--watch` single-shot
  path is unaffected and still fails immediately as before.
- A device reporting a `loranet.pl` `seenBy` topic value that couldn't be
  parsed as a timestamp is now counted and surfaced through the same
  field-coercion warning mechanism used elsewhere, instead of the field
  being silently dropped with no visible signal that data was lost.
- Fixed a case where `httpx.RequestError` subclasses other than the ones
  already handled (redirect loops, response-decoding errors) could
  escape a cached HTTP request as a raw, unredacted traceback instead of
  the project's normal wrapped/retried error handling.
- `mesh adopt` now also audits a live device's *own* reported keypair for
  weak-key findings, not only a `--from-backup` profile's recorded
  keypair, closing a gap where adopting a device directly could miss a
  compromised key `--from-backup` would have caught.
- CLI commands now log a full traceback at `DEBUG` (visible under `-vv`)
  for an unhandled `OSError`, matching the detail already logged for the
  project's own error types -- a permissions/disk-full/IO failure was
  previously reported to the operator with only a one-line message and no
  way to get more detail even with verbose logging enabled.
- The weak-key blocklist (`known_bad_keys.txt`) is now also searched next
  to the configured database file, in addition to the package/repo/CWD
  locations already searched. An installed (non-`-e`) `mesh` run invoked
  from any directory other than one happening to contain a `data/`
  subfolder previously could not find an operator-maintained blocklist
  file at all; its absence is now logged at `INFO` (previously `DEBUG`)
  with every location that was searched.

### Security

- A mesh clone of an ordinary node's key regenerates it, with a regenerate
  reason naming the mesh evidence. For a node that backs admin keys it is a
  critical plan warning only, never a refusal nor a key rotation: a public
  key can be replayed by anyone, so mesh evidence alone cannot force either.
  The `Keys` sheet duplicate refusal is unchanged and takes precedence.
  The check never stores or prints key bytes, only digests.

- The database header diagnosis (a data row pasted into row 1, say) no
  longer repeats secret-looking cells on every command: a cell with four
  or more digits in all (a BLE PIN, also written `123 456` or `123-456`),
  a long base64 or hex token, or four hex bytes written apart is shown
  only as its length. Column names and plain text are still shown.
- The database's `backups/` directory is created owner-only (`0700`)
  under any umask also when a pending keypair is its first file (it was
  created with the umask's mode, `0777` under umask `000`, until the first
  backup tightened it), and HTTP cache entries are written `0600` like
  every other file under the cache root (they followed the umask).
- The template loader refuses YAML aliases (`*name`), as the backup
  parser does, and a template nested deeper than the parser can follow,
  with a template error (exit code 2): an 8.6 KB "billion laughs" template
  ran `mesh template validate` for 42 s into a `MemoryError` traceback, and
  600 nested brackets were a `RecursionError` traceback. A bad value is
  quoted cut short in the error.
- An empty or whitespace-only `--ble-address` or `--port` (for example an
  unset shell variable) is refused with exit 2 before any discovery, in
  `mesh provision`, `mesh admin bootstrap`, `mesh adopt` and `mesh peers`.
  An empty BLE address made the library connect to whichever Meshtastic
  node was in range, which `--yes` would then write to.
- `mesh adopt --from-backup` no longer prints a profile's Wi-Fi password,
  MQTT password or fixed Bluetooth PIN when it refuses the file: a section
  written as a list (`network:` followed by `- wifiPsk: ...`) or a value of
  the wrong type is reported by section name only (`'config.network' must
  be a mapping`, `invalid 'config.bluetooth' section`), with no protobuf
  error text or chained exception.
- A backup interrupted with Ctrl-C no longer leaves its temp copy (the
  whole database, private keys included) in the backup directory, where
  only a later backup into the same directory would remove it.
- `mesh adopt --from-backup` no longer expands a YAML file's merge keys
  (`<<: [*a, *a, ...]`) while detecting its format, before the alias
  refusal ran. On PyYAML 6.0 a crafted file of a few hundred bytes takes a
  very long time there; 6.0.1 to 6.0.3, which the dependency floor allows,
  were not checked and may do the same (6.0.4 does not).
- A backup written into an existing `--backup-dir` (which keeps its own
  mode, often 0755) is now owner-only from the moment it is created: the
  temporary copy used to be created at the umask (0644) and hold the whole
  database, private keys included, until its mode was fixed, and a kill
  in between left it readable by other users.
- `mesh -vv` and `-vvv` no longer print the screen-lock PIN
  (`DeviceUIConfig.pin_code`), the Bluetooth pairing PIN, a lockdown
  passphrase or a channel URL (which carries the channel keys) from the
  meshtastic library's protobuf text; a unit test now walks the pinned
  protobufs for any new secret-looking field.
- The weak-key audit now ignores the top bit of a public key, as X25519
  itself does, so the 7 small-order points with that bit set are refused
  too: `mesh admin import` (even with `--allow-weak`), `mesh db verify`,
  `mesh adopt`, `mesh peers` and the lockdown gate let two of them through
  with no finding and the rest with only an overridable one.
- A cache directory other users can write is now refused by every
  command that reads it, not only when an HTTP request is made: `mesh
  health --no-fetch`, `mesh network ... --no-fetch` and `mesh remote
  diff --dry-run` read the health and network history from it unchecked
  (`mesh provision` skips its maintenance note instead, with a warning),
  and the check now also reads the directory's POSIX ACL (a named user
  with write access passed on a host with per-user groups).
- `mesh -vv` and `-vvv` no longer print a node's Wi-Fi password or MQTT
  password. The meshtastic library logs every message it receives in
  protobuf text (`Received from radio: ...`), where a printable
  `wifi_psk` or `password` value needs no escape; the withheld-record
  check now knows every secret field the tool itself redacts, in
  snake_case and camelCase.
- The HTTP cache directory is refused (exit code 2, before any request)
  when it is owned by another user or others can write to it, since they
  could plant cached answers for `mesh status` and `mesh health`; a cache
  entry that is a symlink, not a regular file, owned by another user or
  larger than any answer could be is read as a miss. mesh no longer
  chmods an existing `MESHPROVISION_CACHE_DIR` to `0700`, only a
  directory it creates.
- `mesh -vv` and `-vvv` no longer print a private key pushed to or read
  back from a node over Bluetooth. The meshtastic library logs every BLE
  frame it writes or reads as one long hex string (`TORADIO write: ...`,
  `FROMRADIO read: ...`), where a key is a stretch of a longer run that
  the log scrubber did not match; those records are now withheld like
  the library's other risky records. bleak's own records (its Windows
  backend logs each value it reads at `-vvv`) get the same check.
- The HTTP client no longer reads a redirect's body before following it.
  `httpx` read every 3xx body in full (with no size limit, so a few hundred
  KiB of gzip could decode to hundreds of MiB) and kept each hop's body in
  memory until the request ended, before the response size cap applied to
  the final response. Redirects are now followed by the client itself, up to
  20 hops, closing each 3xx response unread. A redirect to an invalid URL (a
  `Location` header with a control character or an invalid host name) now
  fails that source's fetch at once instead of being retried three times.
- The database lock file (`<db>.lock`) is never opened through a symbolic
  link, and a lock path that is not a regular file is refused with a hint to
  delete it: mesh writes its pid into that file, so a link planted there
  (with the database in a shared, world-writable directory) could otherwise
  redirect the write to another of the operator's files. For the same reason
  no pid is written into a lock file that has more than one hard link (a
  warning is logged; the lock is still taken, since backup tools hard-link
  files legitimately).
- A data-source response whose body is larger than its size cap after
  decompression (64 MiB, or 128 MiB for a lorastats region's raw packets)
  is refused (that source fails for the run, it is not retried) and never
  cached, so a small compressed response from a hostile
  or broken server can no longer fill memory and the HTTP cache. The largest
  real response, the loranet.pl node dump, is about 13 MB.
- `mesh adopt --from-backup` refuses a profile YAML that uses aliases
  (`*name`), so a few hundred bytes can no longer expand into gigabytes (a
  "billion laughs") and hang the command. `meshtastic --export-config` never
  writes an alias.
- A database file that would unpack to more than 64 MiB (a zip bomb: a
  small `.ods` whose parts inflate to gigabytes) is refused as unreadable
  (exit 4) before any part of it is decompressed, for every command that
  loads the database and for `mesh db restore`. A real database unpacks to
  well under 1 MiB.
- `mesh peers` and the `sync_peers` step of `mesh provision` no longer
  favorite a fleet node the database has no public key for when the key the
  device already holds for it fails the weak-key audit or is shared with
  another node (a spoofed or cloned identity: a favorite is never evicted).
  Such a node is reported as a weak key (`weak_key` in `--json`, no longer
  `no_key`) and nothing is written for it.
- The HTTP client no longer follows a redirect from an `https` URL to a
  plain-`http` one. Following it sent the request -- including the
  `User-Agent` carrying the operator's `MESHPROVISION_CONTACT` -- in
  cleartext, and cached the unauthenticated response body for the full
  cache TTL. Such a redirect now fails that source's fetch with an error
  naming the refused target (it is not retried and nothing is cached);
  `https` -> `https` redirects, including to another host, are still
  followed.
- **`mesh status`'s rendered table and `mesh admin list`'s table no longer
  interpret a device-reported name as Rich markup.** A name sourced from a
  third-party aggregator (loranet.pl/lorastats.pl) could embed markup like
  `[link=file:///etc/passwd]click[/link]`, which Rich rendered as a real,
  spoofed clickable terminal hyperlink -- every other console-print call
  site in this project already disabled markup interpretation for exactly
  this reason; these two direct `Console.print(table)` calls had not.
- **Fixed a critical authorization bypass: an admin public key already
  flagged as compromised by this project's own weak-key audit could be
  authorized onto a device with no warning, no dry-run line, and no log
  record.** This happened whenever `security.is_managed` was `false` --
  the default, and the path every ordinary `mesh provision` run takes,
  not an edge case -- because the weak-key audit on
  `template.admin_nodes` entries was enforced only inside the
  `security.is_managed=true` lockdown gate. An operator whose
  `known_bad_keys.txt` blocklist grew to cover an admin key already named
  in their template, or who provisioned before a compromise was known,
  could unknowingly keep writing that key to every newly provisioned
  device. Such keys are now excluded from the plan's desired admin-key
  set regardless of `is_managed`; each exclusion is reported as a
  `resolved_admin_key_rejected` plan warning naming the `Keys` sheet
  reference and the audit finding, visible in both the interactive
  confirmation prompt and `--dry-run --json`. A new
  `--allow-weak-admin-key` flag overrides this exclusion for an operator
  who deliberately wants to authorize a flagged key on an unlocked
  device -- it never overrides the separate `is_managed=true` lockdown
  refusal, which still hard-refuses the entire run if any admin key
  fails the audit. Two related behavior changes operators should be
  aware of: a template naming an admin ref that a blocklist update later
  flags no longer authorizes that ref by default; and, under
  `is_managed=true`, a fully-compromised `admin_nodes` list now correctly
  reports `weak_admin_key` (previously it would have -- after a naive fix
  -- misreported `no_admin_keys`), and a key that is both compromised and
  has a mismatched private counterpart now reports `weak_admin_key`
  rather than `private_key_mismatch`, since a compromised key is the more
  severe finding and the one that must be fixed regardless.
- `MESHPROVISION_LOCK_TIMEOUT` set to an unparseable, negative, or
  non-finite value now fails immediately with a clear error instead of
  silently falling back to the 5-second default -- matching how every
  other environment-driven numeric setting in this project already
  behaves. A previously-tolerated malformed value (for example, a typo'd
  unit suffix) will now need to be corrected; an empty or unset value is
  still treated as "use the default." Not enforced on platforms without
  `fcntl`, where the lock -- and therefore its timeout -- has no effect.

- The `security.is_managed` lockdown safety gate's "admin key has a
  private counterpart" check now cryptographically verifies that the
  private key actually corresponds to its claimed public key, instead of
  only checking that a row exists in the database. This closes a path
  where a hand-edited spreadsheet containing a mismatched key pair could
  lock a device (`--allow-lockdown`) with an admin key nobody could
  actually use to administer it, recoverable only by a physical factory
  reset. `mesh db verify` gained a matching `admin_key_mismatch` check.
- The database file and its backups are now written at permission mode
  `0600` (owner-only), matching the hardening already applied to the HTTP
  cache and backup directory, instead of inheriting the process umask.
- X25519 keypairs are generated with `cryptography`'s
  `X25519PrivateKey.generate()`, matching the CVE-2025-52464 advisory's own
  recommendation. Factory keys are treated as compromised and regenerated.
- Layered weak-key audit: structural checks (all-zero, small-order,
  repeated-byte, monotonic, low-entropy), public/private consistency,
  a firmware-version window treating `[2.5.0, 2.6.11)` as presumptively
  compromised, cross-node duplicate detection, and a committed blocklist.
- `data/known_bad_keys.txt` contains the 7 verified X25519 small-order points
  from libsodium's blocklist and deliberately no invented entries: no public
  CVE-2025-52464 key list exists.
- Admin keys are inbound only, `admin_channel_enabled` is forced to `false`, and
  `security.is_managed` stays `false` unless a three-part safety gate and an
  explicit `--allow-lockdown` both pass. `is_managed=true` with zero authorized
  admin keys is refused outright.
- Key writes are verified by reading the public key back off the device
  (firmware issue #7449); an unconfirmed write leaves the database unchanged and
  exits non-zero.
- No raw cryptographic material is ever logged or printed: secrets are wrapped
  in `SecretBytes`, a structlog processor scrubs every event dict last, and
  tracebacks use a plain formatter rather than one that dumps locals. A
  traceback logged at `DEBUG` (`-vv`) is formatted before that scrub, so
  its exception messages, chained causes included, are scrubbed and
  control-escaped like the rest of the event.
- `MESHPROVISION_CONTACT` is required with no default, so nobody can
  unknowingly send dummy or third-party contact details to lorastats.pl.
- Secret hygiene is enforced by three independent layers: `.gitignore`, a
  `detect-secrets` pre-commit hook, and `tests/unit/test_no_tracked_secrets.py`.
- **Closed a case where a host-generated (non-factory) key could be
  treated as already-provisioned and left alone indefinitely instead of
  converging toward the template's desired state**, the round's original
  high-severity finding -- `host_generated` detection and its downstream
  convergence behavior are now covered end to end.
- `mesh provision --allow-weak-admin-key` and equivalent admin-key paths
  now hard-refuse an `ALL_ZERO`/`SMALL_ORDER` (small-subgroup) key
  outright; these two specific findings can no longer be overridden by
  any flag, since no legitimate key can ever have this shape.
- A node whose admin key is already relied on by another live,
  non-archived node ("admin-bearing") can no longer have that key
  silently rotated out from under the dependent node by `mesh adopt`,
  `mesh admin import --overwrite`, or `mesh admin bootstrap --ref`
  re-pointing an existing alias -- each now hard-refuses (or, for
  `bootstrap --ref`, clearly reports the collision) instead of only
  emitting a warning line.
- A node's private key material is now only ever recorded in the database
  when the corresponding public key has been read back and cryptographically
  proven to match it, closing a path where a database entry could claim a
  private key that doesn't actually pair with the device's real public key.
- `mesh provision`/`admin bootstrap` now verify the connected device's
  identity (its reported node id) against the database record before
  reconnecting to confirm a write, refusing to proceed if the device that
  answered isn't the one originally connected to -- guards against a
  swapped or renumbered device silently receiving a write meant for
  another node.
- A crash or kill between generating a new keypair and persisting it to
  the database previously risked losing the private key with no recovery
  path; a write-ahead pending-keypair file now lets an interrupted
  provision recover the key on the next run instead of orphaning it.
- `-vv`/`-vvv` verbose logging now withholds the raw secret arguments
  (admin keys, PSKs) that the `meshtastic` library itself logs at its own
  DEBUG level, instead of passing that library's log lines through
  unfiltered once verbosity was raised enough to unmute it.
- A malformed backup/profile YAML file's parse error no longer echoes the
  offending source line back to the terminal, which could otherwise leak
  a partially-typed secret value sitting on that line.
- Every place a device-reported or file-sourced string reaches a real
  terminal (node names, error messages built from untrusted input) is now
  passed through a control-character/bidi-override escaper before
  printing, closing a path where a maliciously crafted name could embed
  a terminal escape sequence (a clipboard write, a spoofed hyperlink, a
  cursor-repositioning sequence) that would otherwise reach the operator's
  real terminal verbatim. `--json` output escapes the same characters
  (DEL, the C1 controls such as the single-byte CSI, and the bidi
  overrides) as standard `\uNNNN` JSON escapes, so the document still
  decodes to the original strings while non-ASCII names stay readable.
- `atomic_write`/`lock_path_for` now resolve symlinks before comparing or
  locking paths, and the known-good safety copy's refresh now reads and
  validates the same bytes it just wrote (closing a read-after-write
  TOCTOU gap) rather than trusting a second, potentially-differing read.
- A crash partway through creating a new file (`mesh init`'s
  `write_new_file`, the known-good safety copy) can no longer leave a
  clobbered or partially-written file in its place; both now go through
  the same crash-safe `link_no_clobber` primitive.
- `mesh provision` never ran the documented cross-fleet "duplicate"
  (cloned-key) check: `audit_node_key` called `weakkeys.audit_node` with
  no `known_public_keys`, so a device presenting an exact clone of
  another node's keypair provisioned clean with zero warning -- the check
  only ever ran after the fact, via `mesh db verify`. A new
  `duplicate_candidate_keys` builds the comparison set (every other
  node's canonical `<hex>_pub` row, excluding this node's own ref, any
  `--ref` label alias, and any `mesh adopt`-minted `observed-*` ref) and
  is now passed into `audit_node_key` on every run. A clone now
  regenerates the node's key, or refuses outright (with a dedicated hint
  naming the matching ref(s) and the reported fingerprint) when the
  cloned material is itself an authorized admin key.
- `_finalize_admin_key_rotation_error`'s `"CVE-2025-52464" in exc.reason`
  substring check mis-caught the new duplicate-key refusal (whose own
  reason text also contains that substring) and gave it the generic
  "upgrade firmware" hint instead of the duplicate-specific one. Added a
  dedicated branch, checked before the generic one, keyed on the exact
  `weakkeys.DUPLICATE_KEY_REASON` value.
- `mesh adopt --from-backup`'s `resolve_node_id` key-match tier resolved a
  `Keys` sheet owner via the permissive `NodeId.try_parse`, which also
  accepts a 1-7 character all-hex string or an all-digit string -- shapes
  a short hex- or decimal-looking template `admin_nodes` label can
  satisfy by coincidence. A backup whose public key happened to match
  such a label's row could resolve to a bogus node id instead of failing
  closed. Now uses `schema.is_canonical_node_owner`'s round-trip check,
  same as `db/verify.py`; when the backup's key matches more than one
  distinct canonical owner (a cloned key), an explicit `--node-id`
  overrides the tier outright, otherwise it raises `NodeIdentityError`
  naming every matching owner, regardless of `--force`.
- The owner (name) write phase silently reset a device's `is_licensed`
  flag to `false` on every single run that touched it, including a run
  that only renamed the node. `iface.localNode.setOwner()` was called
  with no `is_licensed` argument, and the real `Node.setOwner()` defaults
  it to `False` -- and always applies that default whenever `long_name`
  is set, which this project's owner-phase write always does. An amateur
  radio operator's licensed status affects which LoRa regions/power
  levels are legally permitted, making this a correctness/compliance bug,
  not just cosmetic drift. `_run_name_phase` now always passes
  `is_licensed=plan.name_change.desired_is_licensed`, which echoes back
  whatever the device already reports (meshprovision has no template/CLI
  control over this field) instead of letting it fall to the library's
  default.
