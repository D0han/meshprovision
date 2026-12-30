# Troubleshooting on Linux Mint

Part of the meshprovision docs — see the [README](../README.md).

## USB serial

- Check what you have: `ls -l /dev/ttyUSB* /dev/ttyACM*`, `lsusb`,
  `dmesg -w` while plugging the device in.
- The device node is group-owned by `dialout` (CH340/CP210x/FTDI adapters
  appear as `/dev/ttyUSB*`, native-USB boards such as nRF52/RP2040 as
  `/dev/ttyACM*`). Add yourself:

  ```bash
  sudo usermod -aG dialout,plugdev "$USER"
  ```

  Then **log out and back in** — group membership is only picked up on a
  new login session. `newgrp dialout` works for the current shell only.
  Verify with `id -nG`.
- **brltty steals CH340/CH341 adapters.** On Mint/Ubuntu/Debian the
  `brltty` braille-display daemon claims those USB IDs, so `/dev/ttyUSB0`
  appears and then vanishes a second later. Confirm in `dmesg` /
  `journalctl -u brltty`, then either `sudo apt remove brltty` or mask
  its udev rule (`/usr/lib/udev/rules.d/85-brltty.rules`).
- **ModemManager probes new serial ports** and can hold the port for the
  first several seconds after plug-in. If connects fail intermittently
  right after plugging in, `sudo systemctl stop ModemManager` (or add a
  udev rule with `ENV{ID_MM_DEVICE_IGNORE}="1"`) and retry.
- Inspect the device with udev:

  ```bash
  udevadm info --name=/dev/ttyUSB0 --attribute-walk | head -40
  udevadm info --query=property --name=/dev/ttyUSB0
  udevadm monitor --udev --subsystem-match=usb
  ```

  The `ID_VENDOR_ID` / `ID_MODEL_ID` properties are the VID/PID that
  meshprovision's serial discovery matches on.
- List ports the way the toolkit does: `python -m serial.tools.list_ports -v`.
- Skip discovery entirely when in doubt:
  `mesh provision --interface serial --port /dev/ttyUSB0`.

## BLE

- Requires BlueZ (Mint ships it) and a running D-Bus session. Check:
  `systemctl status bluetooth`, `bluetoothctl show`, `rfkill list
  bluetooth` (unblock with `rfkill unblock bluetooth`).
- Scan independently of meshprovision: `bluetoothctl` then `scan on`.
- `meshtastic` depends on `bleak` directly — no extra needed.
- Pairing uses the 6-digit fixed PIN stored in the `ble_pin` column of
  the `Nodes` sheet. To re-pair after a key change:
  `bluetoothctl remove <MAC>` then reconnect.
- A PIN that starts with 0 does not pair with an nRF52 node (RAK4631,
  T-Echo, T1000-E, ...) on firmware before 2.8.3: that firmware drops the
  leading zero and pairs with a random passkey instead (read in the
  firmware source, `NRF52Bluetooth.cpp`, 2.6.0 to 2.8.2; not tried on a
  device). meshprovision has drawn PINs from 100000 to 999999 since this
  was found, but an older row or an adopted node may hold one; `mesh
  provision` then warns `ble_pin_unusable` for a known nRF52840 board.
  Update the firmware to 2.8.3 or later, or clear the row's `ble_pin` and
  run `mesh provision` again to write a new one.
- Scans are slow on some adapters; raise `--ble-scan-timeout 15`.
- `mesh provision --interface ble --ble-address <MAC>` skips the scan.
- If scanning returns nothing as a normal user, confirm the `bluetooth`
  group / BlueZ policy allows it, and that no other tool (a phone app,
  another `bluetoothctl` session) currently holds the device — a
  Meshtastic node accepts only one BLE client at a time.

## TCP / network

- Meshtastic's TCP API listens on port 4403. Test reachability first:
  `nc -vz 192.168.1.50 4403` or `ping 192.168.1.50`.
- A node serves one TCP client at a time, and a second one takes the connection from the first. With
  the phone app, a web page or another `mesh` command connected to the same node, a command can
  stop with `connection ... made again` (a probe or a message sends nothing more then). Close the
  other program and run it again.
- `--host` accepts `HOST` or `HOST:PORT`, `HOST` being an IP address or a
  hostname. A name whose last label is all digits (`1.2.3.256`, `192.168.1`)
  is refused as a mistyped IPv4 address rather than looked up in DNS.
- Mint's firewall (`ufw`) is inactive by default. If you enabled it,
  allow outbound: `sudo ufw allow out 4403/tcp`. Check with
  `sudo ufw status verbose`.
- The node must have WiFi enabled and be on the same network/VLAN; client
  isolation on a guest SSID will silently block this.
- Separately, `mesh status`, `mesh health` and `mesh network` need
  outbound HTTPS to loranet.pl and lorastats.pl, and fail at startup with
  a clear message if `MESHPROVISION_CONTACT` is unset or a placeholder
  (`mesh health --no-fetch` and `mesh network <view> --no-fetch`, for any
  of `keys`, `relays`, `impact` and `graph`, ask nothing, need neither
  and do not check the contact). `mesh provision`, `mesh admin
  bootstrap` and `mesh adopt` (`--dry-run` too) also contact lorastats.pl,
  before connecting, when our regions' key data is more than a week old
  (the [mesh key check](commands.md#mesh-key-check)), sending
  `MESHPROVISION_CONTACT`; without it, or with `--no-fetch`, they ask
  nothing and use the stored data. Do not
  work around a lorastats block by retrying — that site bans IP
  addresses.
- `not asked: lorastats failed for <node or region> (...)`: an earlier
  request of the same `mesh health` or `mesh network` run (or of
  `mesh status`'s history refresh) got a 5xx, a 429 or no answer at all,
  so the rest were not asked, instead of each costing its retries. The
  next run asks again.
- `lorastats ... not requested: lorastats.pl rate-limited this client;
  retrying after Ns`: lorastats.pl answered HTTP 429 to an earlier run (or
  another `mesh` process), and every run using the same cache directory
  waits out its `Retry-After` (at most a day). The cool-down is kept in
  `rate_limits.json` in the cache directory (`MESHPROVISION_CACHE_DIR`);
  deleting that file, while no `mesh` command is running, lets the next run
  ask again at once. Only do that once you know why the site limited you.

## General

- `Error: No such command 'next'` (or `probe`, `dm`, `fleet`)? The `mesh` on your path is an older
  installation than these docs. Check with `which mesh` and `mesh --help`, then update the copy that
  runs: in a source checkout `git pull` and `pip install -e ".[dev]"` (an editable install follows the
  checkout; any other install keeps the code it was made from), for `pipx` `pipx install --force .`
  from the checkout. A command that is in `mesh --help` is in your copy.
- An `AttributeError` about a field of a packet or of a device message (once it was `xeddsa_signed`)
  means the `meshtastic` library in your environment is older than the one this version pins.
  `pip install -U -e .` does not fix it: pip keeps an installed `meshtastic` of the same version number
  even when it was built from another commit (it prints "Collecting meshtastic @ git+..." and then does not
  install it). Reinstall it as `docs/installation.md` says (`pip install --force-reinstall --no-deps
  "meshtastic @ git+..."` with the commit from `pyproject.toml`). Check it with
  `python -c "from meshtastic.protobuf import mesh_pb2; print('xeddsa_signed' in [f.name for f in mesh_pb2.MeshPacket.DESCRIPTOR.fields])"`,
  which prints `True` for the right one. Then run the command again.
- Not sure what to do next? `mesh next` lists what is open, with the commands. It goes by what is
  stored, so if it names something you already did elsewhere, for example in the phone app,
  refresh that first: `mesh health`, or ask the node with `mesh dm ask`.
- `mesh next` says `mesh would refuse that now`? The words in brackets are the rules in the
  way, listed under [Planning a command](commands.md#planning-a-command). `too soon` and `budget
  spent` pass by themselves within an hour, unless the list also says that the airtime journal
  cannot be read: then do what it says there.
- `Cannot parse node id: 'Hilltop'`? Commands take a node's id, 8 hex digits, or the whole
  short name it has in the database, not the long name. The message names the node it thinks you
  meant; nothing was done to it. `mesh db list` shows every id and short name. With `This takes
  an id` the command is about a node that may not be in the database yet, so it takes no name. `For this command a node
  is named by its id` comes from `mesh dm seed`, `seed-stop` and `install`, which are about
  firmware, and from `mesh db forget` and `mesh db renumber`, which retire or move a node.
- `The name 'HILL' is used by 2 nodes`? mesh does not choose between them: use one of the ids it lists.
  An archived node counts too, for example the old device after you replaced one and kept its
  name. `is that of !deadbe01, which is archived` means that only an archived node has the name.
- A short name such as `BEEF` or `1234` leads to `is not in the database`? It reads as an id, and an
  id always counts first. Use the node's own id.
- `is not in the database` for an id you typed? Check it against the closest
  one the message names. A node you have on your desk is added with `mesh adopt`
  or `mesh provision`, a friend's with `mesh fleet add`. After an upgrade to
  firmware 2.8 the node may have a new id: `mesh db renumber`.
- `Multiple serial candidates found`? The message lists them: add `--port` with
  one. Unplug the others if you do not know which is which.
- `Node database not found`? You are probably not in the directory that holds
  `.env` and `data/`. `cd` there, or run `mesh init` for a new setup.
- `Node ... was recorded by mesh adopt and is not yet under template management`?
  That is on purpose: `adopt` promises to leave the node as it is. Look at `mesh
  provision --enroll --dry-run`, then run it without `--dry-run`.

- A firmware update of a Seeed solar node over Bluetooth fails in the Meshtastic
  app? A user reports that the update built into that app fails on these nodes,
  and that the nRF DFU app, also over Bluetooth, works. That is one report, not a
  guarantee: Seeed itself advises against Bluetooth updates on that board, so it
  is at your own risk. Whether DFU over USB works was not tried. mesh does
  not flash; see [Sending a firmware image to a
  neighbour](commands.md#sending-a-firmware-image-to-a-neighbour).

- `mesh dm seed` is answered with `NOT DIRECT`? The sending node does not hear the receiver
  directly, by its own list, so it refuses. mesh warns before the question when it has a list of
  the last 24 h without that receiver. Wait 60 s and ask for a new list: `mesh dm ask NODE
  directs --gateway GW --transmit`. If the receiver is in it, try again; if not, choose a
  sender that hears it.
- `mesh dm seed` or `mesh dm install` warns `this is a downgrade`? The image is older than what
  the node that gets it runs now, by what is stored. Often the two nodes are the wrong way
  round: the first one sends. If a version in the warning is wrong or old, or it says that the
  sources disagree, ask the nodes again: `mesh dm ask NODE ota --gateway GW --transmit` for the
  image, `mesh dm ask TARGET ver --gateway GW --transmit` for what runs. If mesh refuses
  the second one, as for a node that is only observed, record an answer from the phone app:
  `mesh dm import TARGET ver FILE`. If you do want the older version, type the
  name: it is only a warning. See [An older image](commands.md#an-older-image).
- `not recorded (database busy)` after `mesh dm ask`, `listen` or `import`? Another `mesh` command
  held the database when the reply came. The reply is stored: run `mesh dm record NODE` when the
  other command is done. The same goes for a message about [content mesh does not
  keep](commands.md#content-mesh-does-not-keep), once that is out of the file, and for an open
  LibreOffice that saved the file meanwhile.
- `not recorded (database busy)` after `mesh status`, `health` or `network`? The report is complete,
  only a newer firmware version or missing hardware model from a website is not in the database yet.
  Run the command again.
- `not recorded (open in LibreOffice)`? Save and close the file; the next run records the value. If it
  is not open, LibreOffice was killed and left its marker `.~lock.nodes_db.ods#` next to the
  database: open and close the file once, or delete the marker.
- `mesh status` shows no `recorded:` line although loranet.pl has another version? `mesh db learned
  --differs` says why when the node itself answered later, you changed the cell, the website gives
  no time, or the node was last heard with another key than the recorded one (then see `mesh network
  keys`). A website's value that is older than the row's `last_updated_ts` is not listed: `mesh
  provision` or `mesh adopt` read the node since. To see what it runs now, ask it: `mesh dm ask NODE
  ver --gateway GW --transmit`.
- `mesh probe` gets no answer? `the node got the request and did not answer` is mostly a limit of the
  firmware: 2.8 sends its node info to the same asker once in 12 h, and a position at most every 3
  minutes. It also stays silent for 30
  minutes after it sent its node info to anybody; from 2.8.4 on a later try helps then, with `--force-node-info`. `no answer and no acknowledgement` means that nothing came back: the node is off, asleep, out of
  reach or on another channel, or the channel was busy. If mesh adds that the gateway had heard it shortly before, it is
  probably in range and may not answer requests. `mesh db scan` shows when the gateway last heard it and sends nothing;
  `mesh status` shows whether anybody else hears it. For a far node give
  the answers more time with `--wait 300`.
- `mesh probe` says `node info is left out`? This gateway asked the node in the last 12 h, and the node
  answered or at least got the request. It may stay silent until the time in that line.
  `--force-node-info` asks all the same, but firmware up to 2.8.3 then begins the 12 h again. `nothing_to_ask` means that node info was all you wanted.
- `mesh probe` refuses with `budget_spent` or `over_polite_share`? What you ask, with the commands of the last hour, would
  cost each relay more than 36 s. For several nodes the message says how many fit now: name only
  those. `--no-telemetry` or `--no-position` makes each one cheaper. Airtime comes back an hour after each
  command.
- `mesh probe` says `gateway_not_authorized` or `version_left_out`? That is about `!ver` only: the node does not
  have your gateway's key among its admin keys. Node info, position and telemetry need no admin key, so leave `--ver` out.
  With several nodes or `--fleet` you can keep it: `!ver` then goes only to the nodes that can answer it.
- `mesh probe` says `not asked: ...`? The line gives the reason. A node of the fleet is archived or is
  the gateway, the gateway has another key for it, or the run ended early because the connection
  was lost or you pressed Ctrl-C. Nothing was charged for these nodes.
- `mesh probe` says `Say whose radio asks`? Give `--gateway NODE`, or set `MESHPROVISION_GATEWAY`.
  With another `--gateway` than that one, say also how to connect, as with `--host`.
- `mesh probe` says that the node could not decrypt the request? It has no key or another key of your
  gateway, or does not have its channel. That happens after the gateway got a new key: the node has to
  hear the gateway's new node info, or forget the old one.
- `mesh probe` says `KEY CONFLICT`, or refuses with `target_key_mismatch`? The node, or your gateway's
  list, has another key than the database. After you gave the node a new key the gateway may still
  have the old one (`mesh peers` says how to renew it); otherwise somebody may use its id: see
  `mesh network keys`. With no key in the database, it means that the node names another key than your
  gateway has for it, or the key of another node of yours: connect to it and run `mesh adopt`.
- `mesh probe` shows the answers, but `not recorded (database busy)`? Another `mesh` had the database
  locked. The answer to `!ver` is stored: `mesh dm record NODE` writes it. The position
  you can ask for again after 3 minutes. Names, hardware model and role come only once in 12 h: type them
  from the output into the database, or probe again after that time. mesh leaves them out until then.
- `mesh probe` says `not recorded: ... the node rounds its position`? The node, or its channel, is set
  to share only an approximate position, and yours is more exact. Yours stays. If the node was
  moved, type the new position or clear the cells and probe again.
- `mesh probe` says `first key seen`? The database has no key of the node, and the gateway did not know
  the same one before the probe, or something else speaks against it. Connect to the node and run
  `mesh adopt`.
- `mesh db scan` cannot connect? Close whatever else uses the device: a serial port and Bluetooth
  serve one program at a time, so end the phone app's connection or another `mesh` first.
- `mesh db scan` shows `OTHER` under `Key`, or warns that a key is listed for another id? It is not
  always a clone. A device keeps the first key it got of a node, so after `mesh provision` gave a node
  a new key the gateway can still have the old one. Connect to the node and run `mesh adopt`: when the
  key it reports is the recorded one, the gateway is behind (`mesh peers` says how to renew it).
  `mesh network keys` shows who else was heard with a key.
- `mesh db scan` recorded nothing for a node? A row that was updated after the device last heard the
  node is newer, a record without a key proves nothing, and only an empty hardware model is filled.
- A firmware version or model in the database changed and you did not do it? `mesh db learned` says
  when and from which source. To undo it, correct the cell: websites leave it alone until they
  say something else than before. When the source is `ota reply`, that is not enough: a later answer to
  `ota` can write the same version again. Ask the node what it runs, `mesh dm ask NODE ver --gateway GW
  --transmit`, or connect to it and run `mesh adopt`. `MESHPROVISION_NO_AUTO_RECORD=1` switches it all
  off.
- `not recorded (... calls the image it holds installed, but ...)` after an answer to `ota`? The row or
  the last answer to `ver` has another version, and nothing shows that the image was installed after
  that one was seen, so the other one may still run, as after flashing over USB. `mesh db learned
  --differs` lists it. Ask what runs: `mesh dm ask NODE ver --gateway GW --transmit`. If the
  line says that the image was installed already when the node answered to `ver`, there is nothing to
  do: the row has what `ver` said.
- `note: ... has LoRaOTA, as this reply shows, but the build recorded for it ... has none`? The node
  got another build since the row was written. Ask it for `ver`, which records the build, or connect
  to it and run `mesh adopt`.
- `not recorded (it came under another key ...)`, or `mesh -v dm listen` ignores a reply as
  `encrypted with another key than the recorded one`? The key in the database is not the one the
  node uses now, or somebody else sent the message, so its row stays as it is. If the node got a new
  key, connect to it and run `mesh adopt`, or `mesh provision` for a node under the template.
  Without any recorded key (`no key shows that ... sent it`) you decide: `mesh dm record NODE`.
- `mesh dm progress` shows no estimate? It needs two answers of the same node to `ota` about the
  same transfer, some time apart, and says what is missing. Ask once, wait as long as it
  suggests, and ask again: `mesh dm ask NODE ota --gateway GW --transmit`. After a stop, a
  restart, another image or another share of airtime it starts anew. See [Following a
  transfer](commands.md#following-a-transfer).

- A node gone `offline` right after a firmware 2.8 upgrade, its metrics
  gone? Firmware 2.8 gave it a new id (the CRC-32 of its key). Run `mesh
  db renumber` to list such nodes, then the `mesh db renumber OLD` it
  names; see [My node changed id after upgrading to
  2.8](firmware-compatibility.md#my-node-changed-id-after-upgrading-to-28).

- `Mesh key check: <fingerprint> is advertised by N other id(s) heard at the
  same time or still on the air: ...` (or `is advertised by <ids> (still
  heard, last ...)`, or `was advertised by ...`) during
  `mesh provision` or `mesh adopt`? Another node id on the mesh holds the
  device's public key (see [Mesh key check](commands.md#mesh-key-check)).
  The text line carries no severity level: a clone, an ambiguous case, a
  hand-over and a migration read alike apart from their wording; `--json` gives it as
  `mesh_key_check.severity`.
  Compare the 8-digit fingerprint with what `mesh network keys` lists; an
  ordinary node's key is regenerated, an admin node's is not (see
  [Security](security.md#duplicate-cloned-keys)). A line such as `PL key
  data is 9 days old (fetch failed); a clone heard since then is not seen`
  means the check ran on old data: re-run when lorastats answers, or run
  `mesh network keys` once. `no lorastats region is known for our nodes`
  goes away after one `mesh status`; `no active node is in the database`
  (a first adopt or provision) means every stored region was looked up,
  each one more than a week old with its own line.

- Add `-v` (before the subcommand) to see this tool's own HTTP fetch
  trace, or `--log-level debug` for a full trace of its own logic. Key
  material is redacted at every log level.
- A connect (BLE especially) hanging with no output? `mesh` always
  prints a `Connecting over ...` line and a `still connecting... Ns /
  Ms` heartbeat every 10s while it waits, so a stalled connect is
  visible without any flag. For the underlying library's own trace, add
  `-vv` (`meshtastic`/`httpx`) or `-vvv` (also `bleak`'s raw GATT
  chatter) before the subcommand, e.g. `mesh -vvv adopt --ble-scan`.
- `mesh db verify` after any hand-edit. To see which installation runs,
  use `which mesh` and `pip show meshprovision` (from that venv):
  `mesh --version` prints the package version, which stays the same
  between builds of one release.
