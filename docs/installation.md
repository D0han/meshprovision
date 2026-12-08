# Installation

Part of the meshprovision docs — see the [README](../README.md).

## Requirements

- Python >= 3.11, < 3.15 (CI matrix: 3.11, 3.12, 3.13).
- `meshtastic`, pinned to a commit of `meshtastic/python`'s `master`
  branch (no PyPI release has the firmware 2.8 fields yet; see
  [Firmware 2.8](firmware-compatibility.md)), so `pip` fetches it from
  GitHub: installing needs `git` and access to github.com. It depends on
  `bleak`, so BLE needs no extra package.
- Linux is the tested platform (developed against Linux Mint). Serial
  access needs `dialout`/`plugdev` group membership; BLE needs BlueZ.
- The system's time zone data (the OS `tzdata` package; most desktop
  installs have it, a minimal container may not): lorastats.pl reports
  times in Europe/Warsaw. Without it, a command that reads those times
  (`mesh status`, `mesh health`, `mesh network`) exits 2 naming the
  package; `--help` and the other commands work.
- A contact address for `MESHPROVISION_CONTACT` — mandatory, see
  [Configuration](configuration.md).

## From source

The only supported route today — this project is not published to PyPI:

```bash
git clone https://github.com/D0han/meshprovision.git
cd meshprovision
python3.11 -m venv .venv
source .venv/bin/activate
pip install -e ".[dev]"
```

Runtime-only install:

```bash
pip install -e .
```

BLE extra:

```bash
pip install -e ".[ble]"
```

This is a documented alias, kept so the command stays valid: upstream
`meshtastic` depends on `bleak` directly, so BLE works without it.

Everything (`dev` + `ble`) in one shot:

```bash
pip install -e ".[all]"
```

## Updating

`meshtastic` is pinned to a commit that keeps upstream's version string
(2.7.11), so `git pull && pip install -e ".[dev]"` may leave the
previous commit in an existing virtualenv. After a pull that changes the
pin in `pyproject.toml`, reinstall it explicitly:

```bash
pip install --force-reinstall --no-deps "meshtastic @ git+https://github.com/meshtastic/python.git@0a1835760c2437314a2d3544bbdd8b6fead559bc"
```

With `pipx`, run the same command through
`pipx runpip meshprovision install --force-reinstall --no-deps ...`. A
stale library fails `tests/unit/test_pinned_meshtastic.py`.

## `pipx`

```bash
pipx install .
```

This installs the `mesh` script. If you already have a `mesh` on `PATH`:

```bash
pipx install --suffix=-mp .
```

installs it as `mesh-mp` instead. Hints, `--help` text and these docs
still say `mesh`: type `mesh-mp` wherever they do, and name the venv
`meshprovision-mp` for `pipx runpip`.

**Name note:** the distribution is `meshprovision`; only the console
script is named `mesh`. It does not collide with the unrelated, abandoned
`mesh` distribution on PyPI, but `mesh` is short and generic, hence the
`pipx` rename tip above.

## Doing it by hand

Prefer to skip `mesh init`'s wizard? The two example files it copies live
at `src/meshprovision/examples/`:

```bash
cp src/meshprovision/examples/env.example .env
# edit .env, set MESHPROVISION_CONTACT
cp src/meshprovision/examples/template.example.yaml config/template.yaml
# edit config/template.yaml
mesh init --yes  # .env and the template are already there, so this only
                  # creates the (empty) database
```

See [Quick start](../README.md#quick-start) in the README for the normal,
wizard-driven path.
