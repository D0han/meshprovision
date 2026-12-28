"""The operator's fleets: ``fleets.yaml`` beside the template.

A fleet's name in the ``Nodes`` sheet (see :mod:`meshprovision.fleet`) only
groups nodes. This file says what a fleet is: whether ``mesh`` manages its
nodes at all, who names them, how closely they are watched, and which
template settings differ for them. The file is optional. Without it there
is one template for every node, whatever fleet its row names.

A fleet's ``set`` is laid over the template and the result validated as a
whole :class:`~meshprovision.config.template.TemplateConfig`, so every
check of a template applies to a fleet too. ``admin_nodes`` and
``security`` cannot be set there: a non-empty admin list is the whole set
of keys a device keeps, so an entry forgotten in a second list would revoke
a live admin.

Reading the file (:func:`read_fleets`) needs no template;
:meth:`Fleets.template_for` does. Knows no node: no database, device or
CLI module is imported here.
"""

from __future__ import annotations

import stat
from collections.abc import Mapping
from dataclasses import dataclass
from enum import StrEnum
from pathlib import Path
from typing import Any, Final

from pydantic import (
    ConfigDict,
    Field,
    StrictBool,
    ValidationError,
    field_validator,
    model_validator,
)

from meshprovision.config.settings import format_validation_error
from meshprovision.config.strict_yaml import load_yaml
from meshprovision.config.template import TemplateConfig
from meshprovision.config.template_sections import TemplateModel
from meshprovision.errors import TemplateValidationError
from meshprovision.fleet import Watch, canonical_fleet, canonical_watch, fleet_problem

__all__ = [
    "FLEETS_FILE_NAME",
    "FLEETS_MAX_BYTES",
    "FLEETS_VERSION",
    "FleetRules",
    "Fleets",
    "NameSource",
    "fleets_path",
    "read_fleets",
]

FLEETS_FILE_NAME: Final[str] = "fleets.yaml"
"""Name of the file, in the template's directory."""

FLEETS_VERSION: Final[int] = 1
"""The newest file ``version`` this meshprovision understands; a newer file is refused."""

FLEETS_MAX_BYTES: Final[int] = 256 * 1024
"""Largest file read: hundreds of fleets with long comments. Far above it, only parsing
and quoting the errors of what is surely another file would take seconds."""

_SHARED_FIELDS: Final[tuple[str, ...]] = ("admin_nodes", "security", "version")
"""Template fields that are the same for every fleet, so ``set`` refuses them."""


class NameSource(StrEnum):
    """Where the names of a fleet's nodes come from."""

    PATTERN = "pattern"
    MANUAL = "manual"


class FleetRules(TemplateModel):
    """What the file says about one fleet.

    Attributes:
        manage: Whether ``mesh provision`` may write to its nodes;
            ``False`` for nodes that are only observed, such as a friend's.
        names: Whether its nodes are named from the template's patterns or
            by the operator.
        watch: The watch level of its nodes that carry none themselves.
        overrides: The file's ``set``: template settings that differ for
            this fleet, not validated until laid over a template.
    """

    model_config = ConfigDict(frozen=True, extra="forbid")

    manage: StrictBool = True
    names: NameSource = NameSource.PATTERN
    watch: Watch = Watch.NORMAL
    overrides: dict[str, Any] = Field(default_factory=dict, alias="set")

    @field_validator("watch", mode="before")
    @classmethod
    def _canonicalize_watch(cls, value: object) -> object:
        """Accept a watch level in any case, as the ``watch`` cell does."""
        return canonical_watch(value) if isinstance(value, str) else value

    @field_validator("overrides")
    @classmethod
    def _refuse_shared_fields(cls, value: dict[str, Any]) -> dict[str, Any]:
        """Refuse a setting that every fleet has in common."""
        shared = [name for name in _SHARED_FIELDS if name in value]
        if shared:
            raise ValueError(
                f"{', '.join(shared)} cannot be set for one fleet; the template's value "
                "is used for every node"
            )
        return value

    @model_validator(mode="after")
    def _refuse_settings_of_an_unmanaged_fleet(self) -> FleetRules:
        """Refuse ``names`` and ``set`` where nothing is ever written."""
        given = {"names": "names", "overrides": "set"}
        useless = [key for field, key in given.items() if field in self.model_fields_set]
        if not self.manage and useless:
            raise ValueError(
                f"manage: false leaves no use for {', '.join(useless)}, since nothing is ever "
                "written to the nodes of such a fleet"
            )
        return self

    def summary(self) -> dict[str, object]:
        """Describe the fleet for ``--json``.

        Returns:
            ``managed``, ``names`` (``None`` when it is not managed, as
            none of its nodes is then named here) and ``watch``.
        """
        return {
            "managed": self.manage,
            "names": self.names.value if self.manage else None,
            "watch": self.watch.value,
        }


class _FleetsFile(TemplateModel):
    """The whole file, as written."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    version: int = Field(default=FLEETS_VERSION, ge=1, le=FLEETS_VERSION)
    fleets: dict[str, FleetRules] = Field(default_factory=dict)

    @field_validator("fleets", mode="before")
    @classmethod
    def _check_names(cls, value: object) -> object:
        """Check every fleet's name; one with nothing under it has the defaults."""
        if value is None:
            return {}
        if not isinstance(value, Mapping):
            return value
        fleets: dict[str, object] = {}
        for key, rules in value.items():
            name = _fleet_name(key)
            if name in fleets:
                raise ValueError(f"fleet {name!r} is given twice (capitals make no difference)")
            fleets[name] = {} if rules is None else rules
        return fleets


def _fleet_name(key: object) -> str:
    """Return the fleet name a key of the file stands for, or raise ``ValueError``."""
    if not isinstance(key, str):
        raise ValueError(
            f"YAML does not read the fleet name {str(key)[:40]!r} as text; put it in quotes"
        )
    problem = fleet_problem(key)
    if problem is not None:
        raise ValueError(problem)
    name = canonical_fleet(key)
    if not name:
        raise ValueError("a fleet name is empty")
    return name


@dataclass(frozen=True, slots=True)
class Fleets:
    """The fleets a ``fleets.yaml`` defines.

    Attributes:
        path: The file.
        rules: What it says about each fleet, by name, in the file's order.
    """

    path: Path
    rules: Mapping[str, FleetRules]

    @property
    def unmanaged(self) -> frozenset[str]:
        """The fleets whose nodes are only observed.

        Returns:
            The names with ``manage: false``.
        """
        return frozenset(name for name, rules in self.rules.items() if not rules.manage)

    def template_for(self, name: str, template: TemplateConfig) -> TemplateConfig:
        """Lay one fleet's settings over the template.

        A mapping (``lora:``) is merged key by key; anything else, a list
        included, replaces the template's value.

        Args:
            name: The fleet, one of :attr:`rules`.
            template: The template every fleet starts from.

        Returns:
            The template for that fleet's nodes, validated as a whole.

        Raises:
            KeyError: If the file does not define ``name``.
            TemplateValidationError: If the result is not a valid template,
                naming the file and the fleet.
        """
        overrides = self.rules[name].overrides
        source = f"{self.path}, fleet {name}"
        try:
            return TemplateConfig.model_validate(
                _merge(template.model_dump(exclude_unset=True), overrides)
            )
        except ValidationError as exc:
            raise TemplateValidationError(format_validation_error(exc, source=source)) from exc
        except TemplateValidationError as exc:
            raise TemplateValidationError(
                f"{source}: {exc.message}", field=exc.field, hint=exc.hint
            ) from exc


def _merge(base: Mapping[str, Any], overrides: Mapping[str, Any]) -> dict[str, Any]:
    """Return ``base`` with ``overrides`` merged in, mappings key by key."""
    merged = dict(base)
    for key, value in overrides.items():
        current = merged.get(key)
        if isinstance(current, Mapping) and isinstance(value, Mapping):
            merged[key] = _merge(current, value)
        else:
            merged[key] = value
    return merged


def fleets_path(template_path: Path) -> Path:
    """Return where the fleets of a template are.

    Args:
        template_path: The template's path, as configured.

    Returns:
        ``fleets.yaml`` in that path's directory. A template that is a link
        has its fleets beside the link, not beside the file it points to.
    """
    # Not with_name(): it raises for "." and "/", which the variable may hold.
    return template_path.parent / FLEETS_FILE_NAME


def read_fleets(template_path: Path) -> Fleets | None:
    """Read and check the fleets beside a template, if there are any.

    Each fleet's ``set`` is only checked for the settings it may not hold;
    :meth:`Fleets.template_for` validates the rest.

    Args:
        template_path: The template's path, as configured. The template
            itself is not read.

    Returns:
        The fleets, or ``None`` when there is no such file.

    Raises:
        TemplateValidationError: If the file is there but cannot be read,
            is over :data:`FLEETS_MAX_BYTES`, is empty, or is not a valid fleets file.
    """
    path = fleets_path(template_path)
    text = _read_text(path)
    if text is None:
        return None
    source = str(path)
    data = load_yaml(text, source=source)
    if data is None:
        raise TemplateValidationError(
            f"{source} is empty (no fleets found)",
            hint="Delete it to use the template alone for every node, or restore your fleets.",
        )
    if not isinstance(data, Mapping):
        raise TemplateValidationError(f"The top level of {source} must be a mapping.")
    # Before the other checks: a newer file may well hold keys unknown here.
    version = data.get("version")
    if isinstance(version, int) and version > FLEETS_VERSION:
        raise TemplateValidationError(
            f"{source}: version {version} is newer than this meshprovision understands "
            f"(version {FLEETS_VERSION}).",
            field="version",
            hint="Upgrade meshprovision, or use a file written for this version.",
        )
    try:
        parsed = _FleetsFile.model_validate(data)
    except ValidationError as exc:
        raise TemplateValidationError(format_validation_error(exc, source=source)) from exc
    return Fleets(path=path, rules=parsed.fleets)


def _read_text(path: Path) -> str | None:
    """Return the file's text, or ``None`` when there is no file."""
    try:
        status = path.stat()
    except (FileNotFoundError, NotADirectoryError) as exc:
        if path.is_symlink():
            raise TemplateValidationError(
                f"{path} is a link to a file that does not exist."
            ) from exc
        return None
    except OSError as exc:
        raise TemplateValidationError(f"Could not read {path}: {exc}") from exc
    if not stat.S_ISREG(status.st_mode):
        raise TemplateValidationError(f"{path} is not a regular file.")
    if status.st_size > FLEETS_MAX_BYTES:
        raise TemplateValidationError(
            f"{path} is {status.st_size} bytes, over the limit of {FLEETS_MAX_BYTES // 1024} KiB "
            "for a fleets file."
        )
    try:
        return path.read_text(encoding="utf-8")
    except UnicodeDecodeError as exc:
        raise TemplateValidationError(f"{path} must be UTF-8 encoded.") from exc
    except OSError as exc:
        raise TemplateValidationError(f"Could not read {path}: {exc}") from exc
