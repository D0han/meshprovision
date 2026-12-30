# meshprovision

Provisioning and monitoring toolkit for Meshtastic mesh nodes on
the Polish (PL) mesh. It provisions devices from a template over
Serial/BLE/TCP, repairs configuration drift, tracks nodes and keys in a
real, hand-editable ODS spreadsheet meant to be opened and corrected in
LibreOffice — not hidden behind commands — and reports network health
from [loranet.pl](https://loranet.pl) and [lorastats.pl](https://lorastats.pl).

## Which command do I use?

| I want to | Command | Recipe |
|---|---|---|
| know what to do now | `mesh next` | [What do I do now?](docs/cookbook.md#what-do-i-do-now) |
| set mesh up | `mesh init` | [First-time setup](docs/cookbook.md#first-time-setup) |
| make a node an admin of the others | `mesh admin bootstrap` | [Register an admin node](docs/cookbook.md#register-an-admin-node) |
| set up a new node | `mesh provision --dry-run`, then without it | [Provision a new node](docs/cookbook.md#provision-a-new-node) |
| record a node without changing it | `mesh adopt` | [Adopt a deployed node](docs/cookbook.md#adopt-a-deployed-node) |
| group nodes, watch some more closely, add a friend's | `mesh fleet` | [Fleets](docs/cookbook.md#organise-nodes-in-fleets) |
| see who is online and what is wrong | `mesh status`, `mesh health` | [Check the network](docs/cookbook.md#check-the-network) |
| find copied keys, or a node that changed id | `mesh network keys`, `mesh db renumber` | [Keys and moved ids](docs/cookbook.md#check-keys-and-moved-ids) |
| know what firmware runs where | `mesh fleet firmware` | [Firmware versions](docs/cookbook.md#record-firmware-versions) |
| keep the database current | `mesh db scan`, `mesh db learned` | [Keep the database current](docs/cookbook.md#keep-the-database-current) |
| ask a node over the radio who and where it is, and update its row | `mesh probe` | [Ask a node over the radio](docs/cookbook.md#ask-a-node-over-the-radio) |
| do that for all nodes of a fleet | `mesh probe --fleet NAME` | [Refresh a fleet](docs/cookbook.md#refresh-every-node-of-a-fleet-politely) |
| update a node over LoRa (nightly fork) | `mesh dm seed`, `mesh dm install` | [Update over LoRa](docs/cookbook.md#update-over-lora) |
| undo a mistake in the database | `mesh db backup --list`, `mesh db restore` | [Back up, restore, forget](docs/cookbook.md#back-up-restore-forget) |

New here? Follow [Install](#install), then [Quick start](#quick-start). Most
commands end with `Next:` and the command that usually follows, and `mesh next`
lists what is open over the whole setup.

## Status and limitations

- **Alpha.** Commands, the template and the database layout may still
  change between releases; the [changelog](CHANGELOG.md) says how.
- **Firmware 2.6 to 2.8.** Firmware 2.8's own behaviour (node ids follow
  the key, new presets and regions) was read in the firmware source and,
  where possible, run in the firmware simulator, but not tried on a
  device; [Firmware 2.8 and beyond](docs/firmware-compatibility.md) says
  which parts are verified and which are inferred.
- **Settings are never changed over the mesh.** `mesh provision` needs a
  Serial, BLE or TCP connection to the device itself; `mesh remote diff`
  only estimates what reading a node remotely would cost. With `--transmit`
  mesh can send two things over the radio. `mesh probe` asks any node, or a few in turn, for their
  node info, position and telemetry, as the phone app does. The rest is for
  nodes on the nightly fork, one admin command at a time: `mesh dm ask` (a question that
  changes nothing), `mesh dm seed` and `seed-stop` (start and end sending a
  firmware image to a neighbour, which takes a shared channel for hours to
  days) and `mesh dm install` (install a received image, and reboot). `seed`
  and `install` need a person who types the node's name.
- **Monitoring.** `mesh status`, `mesh health` and `mesh
  network` change nothing on a device. They read loranet.pl and lorastats.pl, which ban IP addresses that
  send no or a dummy contact address: set your own in
  `MESHPROVISION_CONTACT`. `mesh provision`, `mesh admin bootstrap` and
  `mesh adopt` (`--dry-run` too) also ask lorastats.pl for raw packets,
  with that contact, when our regions' stored key data is more than a week
  old (the mesh key check); `--no-fetch` asks nothing.

## What it does

- Template-driven provisioning of factory-fresh, already-provisioned, or
  foreign nodes over Serial, BLE, or TCP, with drift detection and repair:
  a connected node's live configuration is diffed against the template and
  the database, and only what has actually drifted is rewritten.
- Exact `--dry-run` plans and transactional writes — after the settings
  transaction commits and the device reboots, the config is re-read and
  compared to intent, and key writes are additionally verified by
  reading the public key back off the device, before anything is
  recorded (the device itself has no rollback).
- X25519 key generation with `cryptography`, plus a layered
  CVE-2025-52464 weak-key audit run against every key already on file.
- Admin-key custody for 0-3 inbound admin nodes, with bootstrap and
  import paths and pending-cross-authorization reporting.
- A hand-editable ODS node database with real spreadsheet features:
  OpenFormula formulas for every derived column, dropdown validation,
  a frozen header row, and a free-form `notes` column that's yours
  alone, except that a node id change (`mesh db renumber`, or `mesh
  provision` following a firmware 2.8 renumber) appends a `; node id was
  ...` entry to it.
  A known-good safety copy is refreshed on every successful read (but not by
  `mesh next`) or write, so a hand-edit that leaves the file unreadable is recoverable via `mesh db
  restore --known-good`; any other mistake via the dated backups.
- Network status reporting (`mesh status`), merging
  loranet.pl and lorastats.pl through a TTL disk cache.
- A database that keeps itself current: a newer firmware version from a node's
  answer, from a device you connect (`mesh db scan`) or from those websites goes to its row, with a line that says so (`mesh db learned` lists
  them; `--no-record` or `MESHPROVISION_NO_AUTO_RECORD=1` switches it off).
- Per-node health from lorastats.pl's packet reports (`mesh health`):
  a verdict, an importance and configuration suggestions, from a local
  30-day history.
- Region-wide views of the mesh (`mesh network`): a key scan for clones
  and weak or moved keys, the relays our nodes depend on, who depends on
  a node, and a relay graph for single points of failure.
- An offline estimate of reading a node's configuration over the mesh
  (`mesh remote diff --dry-run`): the requests, their deadlines, the
  airtime each relay would spend against a polite share, and the rules
  that refuse the read. Nothing is sent.
- Questions and firmware updates over LoRa for nodes on the nightly fork
  (`mesh dm`), each charged to an airtime budget and started by a person.

## Requirements

- Python >= 3.11, < 3.15
- `meshtastic`, pinned to a commit of `meshtastic/python`'s `master`
  branch (installing fetches it with `git` from GitHub; see
  [Firmware 2.8](docs/firmware-compatibility.md)); it depends on `bleak`,
  so BLE needs no extra package
- Linux (developed and tested on Linux Mint)
- A contact address for `MESHPROVISION_CONTACT` (mandatory — see
  [Configuration](docs/configuration.md))

Full details: [Installation](docs/installation.md).

## Install

```bash
git clone https://github.com/D0han/meshprovision.git
cd meshprovision
python3.11 -m venv .venv
source .venv/bin/activate
pip install -e ".[dev]"
```

Runtime-only install, the `[ble]`/`[all]` extras, and `pipx` packaging are
covered in [Installation](docs/installation.md).

## Quick start

1. `mesh init` — prompts for your contact address, writes `.env`, copies
   the bundled provisioning template to `config/template.yaml`, and
   creates an empty `data/nodes_db.ods`. Safe to re-run. Any `mesh`
   command but `mesh next` offers to do the same thing whenever setup is incomplete, so
   this step is optional but recommended first.
2. Edit `config/template.yaml` — check `lora.region` (`EU_868` for
   Poland, as shipped), edit the name patterns, and list your admin nodes'
   labels in `admin_nodes` (for example `[ADMIN1]`; empty is fine too). See the
   [template walkthrough](docs/configuration.md#template-walkthrough-configtemplateyaml).
3. `mesh template validate` — checks the edited template (names, ranges,
   region and preset, admin refs) without touching a device.
4. `mesh admin bootstrap --ref ADMIN1 --port /dev/ttyUSB0` — once per
   `admin_nodes` label, with that admin's own device connected: provisions
   it and records its key as `ADMIN1_pub` (`mesh admin import
   ADMIN1=<BASE64>` registers a key you already hold instead). Skip it with
   an empty `admin_nodes`. While other labels are still unregistered, a
   bootstrap leaves the device's admin keys as they are; once all are
   registered, run `mesh provision` on the admin nodes bootstrapped before
   then to apply `admin_nodes`.
5. `mesh db verify` — confirms the database loads, the schema validates,
   every `admin_nodes` label has its `Keys` row, and the key rows pass the
   weak-key audit (an unregistered label fails it: step 4 fixes that). Run
   it after any hand-edit of the database; if an edit leaves the file
   unreadable, `mesh db restore --known-good` brings back the last copy a
   `mesh` command loaded (a template mistake is fixed in the template).
6. `mesh provision --dry-run --port /dev/ttyUSB0` — prints the exact
   change plan without writing to the device or the database.

## Command cheat sheet

Everything is a subcommand of one console script, `mesh`.
**Global options go before the subcommand** — `mesh --no-cache status
--json`, not `mesh status --no-cache`. Every command supports `-h`/`--help`.

| Command | What it does |
|---|---|
| `mesh next` | What to do now, the most urgent first, each with its command: setup, running transfers, images that wait, critical nodes, firmware, fleets, admin keys. By what is stored; offline, and changes nothing. |
| `mesh init` | Create whatever first-run setup (`.env`, template, database) is still missing. |
| `mesh provision` | Provision a connected device from the template: connects, diffs, writes. |
| `mesh adopt` | Inventory an already-configured device — strictly read-only toward it. |
| `mesh probe` | Ask one or several nodes, or a fleet, over the radio for their node info, position and telemetry, and update their database rows (`--transmit` to send). |
| `mesh peers` | Give the connected device every fleet node as a favorited contact (`--apply` to write). |
| `mesh status` | Network health from loranet.pl/lorastats.pl, merged with the database. Records a newer firmware version or a missing hardware model. |
| `mesh health` | Per-node health, importance and suggestions from lorastats packet reports, with a 30-day local history. |
| `mesh network` | Region-wide views from lorastats raw packets: `keys` (network-wide key scan), `relays` (relays we depend on but don't own), `impact` (what depends on our nodes), `graph` (single points of failure). |
| `mesh remote` | `diff --dry-run`: what reading a node over the mesh would cost the relays, and whether it would be allowed. Offline; sends nothing. |
| `mesh admin` | Admin-key custody: `bootstrap`, `import`, `list`. |
| `mesh db` | Database integrity/backup: `verify`, `backup`, `restore`, `list`, `learned` (what mesh changed by itself), `scan` (compare with the nodes a connected device has heard; sends nothing), `forget`, `renumber` (alone: list the nodes firmware 2.8 gave a new id; `renumber OLD`: move one). |
| `mesh fleet` | Group nodes into fleets: `list`, `add` (a node you cannot connect to, such as a friend's), `set` (fleet and watch level), `firmware` (what each node runs, and which are behind the newest nightly fork version in the database or the one you give). Database only. |
| `mesh ota` | `inspect`: check a signed LoRaOTA seed package, and which of your admin keys signed it. Offline; flashes nothing. |
| `mesh dm` | Replies of a node on the nightly fork to admin commands you sent it from the phone app: `import` (store one), `show`, `record` (write the version and build a stored one states to the database, which `import`, `listen` and `ask` do by themselves), `fixture` (a copy without ids and known names); and `ask --dry-run`: what sending such a command would cost the relays, and whether it would be allowed. These are offline. `listen` connects to a gateway node and stores the replies it receives. `ask --transmit` sends one such command over the gateway's radio and waits for the reply. `seed` makes a node send the firmware image it holds to a neighbour over LoRa for hours to days, after you typed the receiver's name; `seed-stop` ends that, `seed-status` shows what was started, and `progress` how far it is and how long it still takes. `install` makes a node install the image it received, and reboot, after you typed its name. Only `ask`, `seed`, `seed-stop` and `install` send, and only with `--transmit`. |
| `mesh template` | `validate` the template file and the fleets beside it — no database or device needed. |

The six commands you'll actually type most often:

```bash
mesh next                                       # what to do now, by what is stored
mesh db verify                                  # sanity-check the database
mesh provision --dry-run --port /dev/ttyUSB0    # preview a plan, write nothing
mesh provision --port /dev/ttyUSB0              # provision for real; asks first
mesh adopt --port /dev/ttyUSB0                  # inventory an already-deployed device
mesh status --json                              # machine-readable network health
```

Every flag for every command is documented in [Commands](docs/commands.md);
[Running from cron](docs/commands.md#running-from-cron) sets up `mesh
status` and `mesh health` on a schedule.

## Documentation

| Doc | Covers |
|---|---|
| [Cookbook](docs/cookbook.md) | The usual jobs step by step, with the output to expect. Start here |
| [Installation](docs/installation.md) | Requirements, source/`pipx` install, extras, the hand-copy setup path |
| [Configuration](docs/configuration.md) | Environment variables, full `config/template.yaml` walkthrough |
| [The node database](docs/database.md) | `Nodes`/`Keys` sheet schemas, `observed-*` rows, hand-editing tips, the shipped example |
| [Commands](docs/commands.md) | Every subcommand, every flag, exit codes |
| [Security](docs/security.md) | Key generation, the admin-key model, the CVE-2025-52464 weak-key audit, secret hygiene |
| [Firmware 2.8 and beyond](docs/firmware-compatibility.md) | What firmware 2.8 changes (node ids follow the key), what's fixed, and what's still open; presets, regions and power limits by firmware version, the `lora` write reboot, 64-bit Linux nodes before 2.7.13 |
| [Design notes](docs/design-notes.md) | Deliberate deviations from the original specification |
| [Troubleshooting](docs/troubleshooting.md) | Linux Mint: USB serial, BLE, TCP/network issues |

## Development

See [`CONTRIBUTING.md`](CONTRIBUTING.md) for the full contribution
workflow (branching, tests-first convention, PR checklist, secret
hygiene). The `quality` job in `.github/workflows/ci.yml` runs these
checks (it adds `--output-format=github` to `ruff check` and first
audits the installed dependencies with `pip-audit`):

```bash
pip install -e ".[dev]"
ruff check .
ruff format --check .
mypy --strict src
pre-commit run detect-secrets --all-files
pytest --cov --cov-report=term-missing --cov-fail-under=97
```

A separate `package` job builds the sdist/wheel (`python -m build`),
runs `twine check`, and smoke-tests the built wheel's console script
against every subcommand. Locally, `pre-commit install` plus
`pre-commit run --all-files` covers the same lint/type/secret checks
before you push. Run `pre-commit` from the same virtualenv where you ran
`pip install -e ".[dev]"` — the mypy and no-tracked-secrets hooks are
`language: system` and use the tools already installed there.

Coverage floor is 97% (`[tool.coverage.report] fail_under`). CI runs the
3.11/3.12/3.13 matrix plus a package-build job.

Regenerate the example database: `python scripts/generate_example_db.py`.
Extend the weak-key blocklist: `python scripts/update_known_bad_keys.py --help`.

## License

MIT. See [`LICENSE`](LICENSE) (also declared in `pyproject.toml`). The
`meshtastic` library it depends on is GPL-3.0-only, so an installation,
or a bundle that ships both, is subject to the GPL as well.
