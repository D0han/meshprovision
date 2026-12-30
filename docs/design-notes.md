# Deliberate deviations from the original specification

Part of the meshprovision docs — see the [README](../README.md).

Each of these was confirmed with the project owner during planning and is
documented here rather than buried.

1. **`security.adminKey`, not `adminKeyAuthorized`.** The admin-key
   protobuf field is `config.security.admin_key` (`repeated bytes`, field
   3), exposed by the Python API camelCase as `adminKey`. There is no
   `adminKeyAuthorized` field. `SecurityConfig` also carries
   `admin_channel_enabled` (field 8) and `is_managed` (field 4).
2. **The region list is configured, or read from one HTML page at most
   weekly.** No JSON endpoint for it exists — `/API/Regions/JSON`
   returns the HTML API page and `/Regions` is rendered by JavaScript. The
   names appear only as the navigation links of the server-rendered
   `https://lorastats.pl/Nodes`. lorastats.pl forbids scraping its HTML
   pages, so that page is requested only when neither
   `MESHPROVISION_LORASTATS_REGIONS` nor `--region` is given, cached for a
   week, and read for its link targets only; there is no built-in list.
3. **lorastats is queried per node via `?node=<hex>`, not by bulk region
   dump.** `?node=` is a server-side filter that turns a 1.8 MB region
   dump into a ~150 byte response. A node is only found in the region it
   lives in; any other region, valid or not
   (`/API/NotARealRegion123/Nodes/JSON`), returns `[]` with HTTP 200, so
   the regions are asked in turn, the one that answered is remembered per
   node, and the region-free `/Node/{hex}/Status` (HTTP 404 for a node
   lorastats does not know) is asked before trying them all. Invalid paths
   elsewhere return HTML with HTTP 200 — so
   the datasource asserts the body actually parses as JSON and never
   trusts the status code. **Exception: `mesh network`** asks for whole
   regions (`/API/{region}/PacketsRaw/JSON` and `/API/{region}/Nodes/JSON`
   without `node=`), because its views are region-wide by definition. It
   does so in a class of its own (`LorastatsRegionFeed`; `LorastatsSource`
   still has no bulk method), only for the regions our nodes live in (at
   most 4 unless `--region` names others), at most once every 15 minutes
   per region (once a minute with `--refresh`) and always from `since=`
   once a region has been fetched
   (about 0.6 MB per hour instead of 25 MB per day), keeping only hourly
   counts; see [`mesh network`](commands.md#mesh-network). A region not
   fetched for more than a day catches up on its last 24 hours only; one
   never fetched sends no `since` and gets everything lorastats keeps
   (about a day). An answer over the size cap is asked again for a shorter
   window (the last 24 hours for a first fetch, then half the window each
   time, down to about 3 hours). `mesh
   provision`, `mesh admin bootstrap`, `mesh adopt` and `mesh health` fetch
   a region's raw packets too, for the [mesh key
   check](commands.md#mesh-key-check), but only when its stored key data
   is more than a week old (never the node list, never with `--no-fetch`):
   at most one request per region per week in steady use.
4. **`odfpy` directly, not `pandas`.** pandas type-coerces cells, and a
   hex node id like `1234567e8` is silently parsed as a float in
   scientific notation, corrupting the primary key. Every cell is read
   and written as an explicit string. It also avoids a ~50 MB dependency
   for a sheet holding a few dozen rows.
5. **The `[ble]` extra is a documented alias**, kept only so
   `pip install "meshprovision[ble]"` stays valid — see
   [Installation](installation.md) for why it's a no-op today.
6. **`is_managed` defaults to `false`, with a safety gate** — see
   [The admin-key model](security.md#the-admin-key-model).
7. **The example naming pattern is the generic `MT{n}{n}` (1296
   names)**, not the specification's `PREFIX{n}`, which the 4-byte
   `short_name` cap would have limited to 36 nodes. "MT" is short for
   Meshtastic — a deliberately non-personal prefix. Fully configurable;
   the validator is what keeps a custom pattern honest.
8. **A single `mesh` console script with subcommands**, replacing the
   specification's two `meshprovision-*` executables (which stuttered).
   `mesh status`, `mesh health` and `mesh network` write to no device, and to the
   database only what the websites say of a node's firmware and hardware, through one
   module (`cli/recording.py`, the only writer of learned facts). That and the
   read-only guarantee of `mesh remote` are preserved by code and by test, not by
   binary separation: `tests/unit/test_import_contracts.py` keeps their
   command modules from importing a provisioning (device) module or a
   database one (`mesh remote`: a database-write one),
   `test_readonly_status_boundary.py` and
   `test_readonly_remote_boundary.py` bar device and write names, and
   `test_remote_write_free.py` holds the `meshprovision.remote` package
   to no device, file, clock or network access at all.
9. **`data/known_bad_keys.txt` is committed but holds only 7 verified
   X25519 small-order points** — no public CVE-2025-52464 key list
   exists. See [What `known_bad_keys.txt` does and does NOT
   cover](security.md#what-dataknown_bad_keystxt-does-and-does-not-cover).
10. **Remote admin is offline groundwork, with four narrow exceptions.**
    `meshprovision.remote` plans a read-only diff of a node over the mesh
    (`mesh remote diff --dry-run`) or one admin command to a node of the
    nightly fork (`mesh dm ask --dry-run`), and sends nothing; there is no
    live remote read of a configuration and no remote write. The first exception is
    `mesh dm ask --transmit`: it sends one `!ver`, `!help`, `!ota` or
    `!directs`, which change nothing, as an encrypted private message. The second is
    `mesh dm seed` (and `seed-stop`): it makes a node send the firmware image it holds to a
    neighbour, at 2 % airtime, twice the policy, for hours to days, and only once a
    person typed the receiver's name. The third is `mesh dm install`: it makes a node
    install an image it received that way, and reboot, only when the node said within the
    last hour that a complete copy waits, and only once a person typed its name.
    The fourth is `mesh probe --transmit`: it asks any node for node info, position,
    telemetry and, if asked to, the route, one packet each. Those are the mesh's ordinary
    requests, not admin messages.
    "Firmware updates are a site visit" in `remote/refused.py` stays true for
    `AdminMessage` updates. All sending is in `cli/dm_transmit.py` (commands) and
    `cli/probe_transmit.py` (questions). The docstrings cite the maintainer's research documents
    on remote admin (OPINION-REMOTE-ADMIN, COMPARE, T1 to T7, PRESETS-PL,
    SIM-REVIEW, REFINED, PLAN-REVIEW-59 and simulator runs such as "A1 run
    s01_3"), which are not part of this repository; the Meshtastic
    firmware `file:line` citations are the ones a reader can check.
