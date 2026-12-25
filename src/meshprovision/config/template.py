"""The provisioning template model.

Validates ``config/template.yaml`` (or any template YAML) into a
:class:`TemplateConfig`: module options, the ``{n}``-placeholder name
patterns used to generate ``short_name``/``long_name`` for new nodes,
0-3 admin node references, and the ``lora``/``position``/``power``/
``telemetry``/``device``/``security`` config sections applied at
provisioning time. The per-section models (``DeviceSection``,
``LoraSection``, ...) live in :mod:`meshprovision.config.template_sections`
and are re-exported here unchanged; :class:`TemplateConfig` composes them
and owns every cross-section consistency check.

The name-pattern machinery lives in
:class:`~meshprovision.name_pattern.PatternSpec`: it compiles a
pattern into literal/slot segments without ever using ``str.format`` (an
operator-supplied pattern is not a trusted format string), computes the
namespace's capacity, and renders or parses names against it. Because
the Meshtastic firmware *silently truncates* an over-length name rather
than rejecting it, byte-length overflow is a hard validation error at
template-load time, not a runtime surprise.

``pydantic-v2`` note (also documented on :func:`load_template_text`):
:class:`~meshprovision.errors.MeshprovisionError` is a plain ``Exception``,
not a ``ValueError``, so raising one inside a validator propagates *out*
of ``model_validate`` unchanged rather than being folded into a
``pydantic.ValidationError``. That is deliberate here -- it is what lets
a :class:`~meshprovision.errors.NamePatternError` reach the caller with
its ``pattern``/``byte_length``/``limit`` fields intact instead of being
flattened into a generic validation message. Every loader in this module
therefore catches ``pydantic.ValidationError`` and ``MeshprovisionError``
in separate ``except`` clauses, re-raising the latter untouched.
"""

from __future__ import annotations

import logging
from collections.abc import Mapping
from pathlib import Path
from types import MappingProxyType
from typing import Any, Final

import yaml
from pydantic import BaseModel, ConfigDict, Field, ValidationError, field_validator, model_validator

from meshprovision.config.settings import format_validation_error
from meshprovision.config.template_sections import (
    DefaultChannelSection,
    DeviceSection,
    LoraSection,
    NeighborInfoSection,
    PositionSection,
    PowerSection,
    SecuritySection,
    TelemetrySection,
    TemplateModel,
)
from meshprovision.db.observed_keys import (
    OBSERVED_PREFIX,
    REF_SHAPE_TEXT,
    RESERVED_SUFFIXES_TEXT,
    RefProblem,
    owner_ref_problem,
)
from meshprovision.enums import MODULE_SECTIONS, MODULES_WITHOUT_ENABLED, section_field_bounds
from meshprovision.errors import (
    MAX_ADMIN_KEYS,
    NameCapacityError,
    NamePatternError,
    TemplateValidationError,
)
from meshprovision.lora_regions import DEPRECATED_PRESETS, duty_cycle_limit
from meshprovision.name_pattern import (
    BASE36_ALPHABET,
    DEFAULT_MIN_CAPACITY,
    DEFAULT_WARN_UTILIZATION,
    LONG_NAME_MAX_BYTES,
    MAX_MIN_CAPACITY,
    SHORT_NAME_MAX_BYTES,
    PatternSpec,
    TemplateWarning,
)

__all__ = [
    "KNOWN_MODULE_OPTIONS",
    "TEMPLATE_VERSION",
    "DefaultChannelSection",
    "DeviceSection",
    "LoraSection",
    "NeighborInfoSection",
    "PositionSection",
    "PowerSection",
    "SecuritySection",
    "TelemetrySection",
    "TemplateConfig",
    "load_template",
    "load_template_text",
]

_logger = logging.getLogger(__name__)

TEMPLATE_VERSION: Final[int] = 1
"""The newest template ``version`` this meshprovision understands; a newer file is refused."""

KNOWN_MODULE_OPTIONS: Final[frozenset[str]] = frozenset(MODULE_SECTIONS)
"""Module option names meshprovision recognizes. An option outside this
set is not an error -- firmware adds modules over time -- but produces a
:class:`TemplateWarning`. ``"neighbor_info"`` stays in this set (it is
still a real firmware module name) even though the list-toggle spelling
-- listing it in ``enabled_options``/``disabled_options`` -- is rejected
by :class:`TemplateConfig`'s consistency check in favor of the dedicated
``neighbor_info`` section."""

_HIDDEN_ROLE: Final[str] = "CLIENT_HIDDEN"
"""The role that never sends the periodic node info broadcast.

``NodeInfoModule::runOnce`` skips it (2.7.2 through 2.8.3); the node still
sends its node info on other occasions (after an owner set, in reply to a
request), so others may learn its key, but only late."""


def _check_pattern_fits(spec: PatternSpec, pattern: str, *, limit: int, field: str) -> None:
    """Refuse a name pattern whose widest rendering overflows its firmware limit.

    Args:
        spec: The compiled pattern.
        pattern: The pattern's source text, for the message.
        limit: The firmware byte limit for this name.
        field: The template field the pattern came from.

    Raises:
        NamePatternError: If the widest rendering exceeds ``limit`` bytes.
    """
    if spec.widest_byte_length() > limit:
        rendered = spec.render_widest()
        byte_length = len(rendered.encode("utf-8"))
        raise NamePatternError(
            f"{field} {pattern!r} renders at most {rendered!r}, which is {byte_length} "
            f"UTF-8 bytes; the firmware limit is {limit} bytes and it truncates silently.",
            pattern=pattern,
            rendered=rendered,
            byte_length=byte_length,
            limit=limit,
            field=field,
        )


def _normalize_str_tuple(value: object) -> tuple[str, ...]:
    """Coerce a before-validator input into a de-duplicated tuple of strings.

    Shared by ``enabled_options``, ``disabled_options``, and
    ``admin_nodes``: ``None`` becomes ``()``; each element must be a
    string, is stripped, and empties are dropped; duplicates (after
    stripping) are rejected.

    Args:
        value: The raw field value.

    Returns:
        A tuple of non-empty, stripped strings.

    Raises:
        ValueError: If ``value`` is not a list/tuple, contains a
            non-string element, or contains duplicate entries. Pydantic
            folds this into the field's ``ValidationError`` entry, which
            is the one place in this module a bare ``ValueError`` is the
            correct exception to raise.
    """
    if value is None:
        return ()
    if not isinstance(value, list | tuple):
        raise ValueError("must be a list of strings")
    items: list[str] = []
    for item in value:
        if not isinstance(item, str):
            raise ValueError(f"expected a string, got {item!r}")
        stripped = item.strip()
        if stripped:
            items.append(stripped)
    seen: set[str] = set()
    duplicates: list[str] = []
    for item in items:
        if item in seen and item not in duplicates:
            duplicates.append(item)
        seen.add(item)
    if duplicates:
        raise ValueError(f"duplicate entries: {', '.join(sorted(duplicates))}")
    return tuple(items)


class TemplateConfig(TemplateModel):
    """The full provisioning template.

    Immutable once validated (``frozen=True``): :meth:`_check_consistency`
    runs once, at construction, and only ever validates -- it never
    mutates ``self``.

    Attributes:
        version: Template schema version, at most :data:`TEMPLATE_VERSION`.
        enabled_options: Module options to enable. An option may not
            appear in both this and :attr:`disabled_options`.
        disabled_options: Module options to disable.
        short_name_pattern: ``{n}``-placeholder pattern for the node's
            ``short_name``. Widest rendering must fit
            :data:`SHORT_NAME_MAX_BYTES`.
        long_name_pattern: ``{n}``-placeholder pattern for the node's
            ``long_name``. Widest rendering must fit
            :data:`LONG_NAME_MAX_BYTES`.
        name_suffix_alphabet: Alphabet each ``{n}`` slot draws from.
        name_min_capacity: Namespace-capacity floor for
            :attr:`short_name_pattern`; crossing it below is a warning,
            or (with :attr:`name_capacity_strict`) a hard error. At most
            :data:`~meshprovision.name_pattern.MAX_MIN_CAPACITY`.
        name_capacity_warn_utilization: Utilization ratio of the
            short-name namespace at which allocating a new name warns
            (:func:`check_capacity_utilization`).
        name_capacity_strict: Whether falling below
            :attr:`name_min_capacity` is a hard error rather than a
            warning.
        is_unmessagable: Owner-identity field for nodes that should
            never receive direct messages (sensors/repeaters/
            infrastructure devices) -- written through the same admin
            message as :attr:`short_name_pattern`/:attr:`long_name_pattern`
            (``Node.setOwner``'s ``User.is_unmessagable``). ``None``
            (the default) leaves the device's current value untouched.
        sync_peers: Whether ``mesh provision`` finishes by giving the
            device every other active fleet node as a favorited contact
            (the same step as ``mesh peers --apply``). On by default; a
            failure there is a warning, never a provisioning failure.
        admin_nodes: 0-3 admin node references. Each must resolve to a
            ``<ref>_pub`` row in the Keys sheet at provisioning time --
            that resolution is deliberately not attempted here, since
            the database may not exist yet when a template is loaded.
        device: ``config.device`` fields.
        lora: ``config.lora`` fields.
        position: ``config.position`` fields.
        power: ``config.power`` fields.
        telemetry: ``ModuleConfig.telemetry`` fields.
        neighbor_info: ``ModuleConfig.neighbor_info`` fields.
        default_channel: The primary (index-0) channel's ``ModuleSettings``
            fields.
        security: ``config.security`` fields.
    """

    model_config = ConfigDict(
        frozen=True,
        extra="forbid",
        str_strip_whitespace=True,
        validate_default=True,
    )

    version: int = Field(default=1, ge=1)
    enabled_options: tuple[str, ...] = ()
    disabled_options: tuple[str, ...] = ()
    short_name_pattern: str = "MT{n}{n}"
    long_name_pattern: str = "Meshtastic MT{n}{n}"
    name_suffix_alphabet: str = BASE36_ALPHABET
    name_min_capacity: int = Field(default=DEFAULT_MIN_CAPACITY, ge=1, le=MAX_MIN_CAPACITY)
    name_capacity_warn_utilization: float = Field(default=DEFAULT_WARN_UTILIZATION, gt=0.0, le=1.0)
    name_capacity_strict: bool = False
    is_unmessagable: bool | None = None
    sync_peers: bool = True
    admin_nodes: tuple[str, ...] = ()
    device: DeviceSection = Field(default_factory=DeviceSection)
    lora: LoraSection = Field(default_factory=LoraSection)
    position: PositionSection = Field(default_factory=PositionSection)
    power: PowerSection = Field(default_factory=PowerSection)
    telemetry: TelemetrySection = Field(default_factory=TelemetrySection)
    neighbor_info: NeighborInfoSection = Field(default_factory=NeighborInfoSection)
    default_channel: DefaultChannelSection = Field(default_factory=DefaultChannelSection)
    security: SecuritySection = Field(default_factory=SecuritySection)

    @field_validator("enabled_options", "disabled_options", "admin_nodes", mode="before")
    @classmethod
    def _coerce_str_tuple(cls, value: object) -> tuple[str, ...]:
        """Normalize a raw list into a de-duplicated tuple of strings.

        Args:
            value: The raw field value.

        Returns:
            The normalized tuple. See :func:`_normalize_str_tuple`.
        """
        return _normalize_str_tuple(value)

    @field_validator("enabled_options", "disabled_options", mode="after")
    @classmethod
    def _lowercase_options(cls, value: tuple[str, ...]) -> tuple[str, ...]:
        """Lowercase every module option name.

        Args:
            value: The already-normalized tuple of option names.

        Returns:
            The same tuple, lowercased.
        """
        return tuple(v.lower() for v in value)

    @model_validator(mode="after")
    def _check_consistency(self) -> TemplateConfig:
        """Cross-field validation, run once after all fields validate.

        Checks, in order, raising on the first failure: every numeric
        section field within its firmware field's range; no option in
        both enabled/disabled lists; ``neighbor_info`` not in either
        list (use ``neighbor_info.enabled`` instead); both name patterns
        fit their firmware byte limits; the name capacity floor, against
        whichever pattern yields fewer names (only a hard error under
        ``name_capacity_strict``);
        ``admin_nodes`` count and reference format; the admin-channel
        interlock; and the zero-admin-keys lockdown interlock. Enum-typed fields
        (``device.role``, ``device.rebroadcast_mode``, ``lora.region``,
        ``lora.modem_preset``, ``position.gps_mode``) are validated and
        canonicalized earlier, per-field, rather than here. Each group of
        checks is its own private method, called in that order.

        Returns:
            ``self``, unchanged -- this method only validates.

        Raises:
            TemplateValidationError: For most of the checks above.
            NamePatternError: If a name pattern's widest rendering
                overflows its firmware byte limit.
            NameCapacityError: If the smaller name pattern's capacity is
                below the configured floor and ``name_capacity_strict`` is
                true.
            TemplateValidationError: Also if ``version`` is newer than
                :data:`TEMPLATE_VERSION`, or more than
                :data:`~meshprovision.errors.MAX_ADMIN_KEYS` admin node
                references are configured.
        """
        self._check_version()
        self._check_firmware_field_ranges()
        self._check_option_lists()
        self._check_name_patterns()
        self._check_admin_nodes()
        self._check_security_interlocks()
        return self

    def _check_firmware_field_ranges(self) -> None:
        """Check every numeric section field against its protobuf field's range.

        A value outside it (a uint32 above 4294967295, a float that is
        not a finite float32) would otherwise only be refused -- or, for
        a float, silently stored as inf -- while ``mesh provision`` is
        already writing to the device, after the rename and every earlier
        section.

        Raises:
            TemplateValidationError: Naming the first out-of-range field.
        """
        for section_name, value in self:
            if not isinstance(value, BaseModel):
                continue
            bounds = section_field_bounds(section_name)
            for field_name, field_value in value.model_dump(exclude_none=True).items():
                limits = bounds.get(field_name)
                if limits is None or isinstance(field_value, bool):
                    continue
                low, high = limits
                # Also false for NaN, which compares unequal to everything.
                if not low <= field_value <= high:
                    raise TemplateValidationError(
                        f"{section_name}.{field_name} = {field_value!r} is outside the "
                        f"firmware field's range [{low}, {high}].",
                        field=f"{section_name}.{field_name}",
                    )

    def _check_option_lists(self) -> None:
        """Check the ``enabled_options``/``disabled_options`` lists.

        Raises:
            TemplateValidationError: If an option is in both lists, or
                ``neighbor_info`` is in either.
        """
        overlap = sorted(set(self.enabled_options) & set(self.disabled_options))
        if overlap:
            raise TemplateValidationError(
                f"Option(s) {', '.join(overlap)} appear in both enabled_options "
                "and disabled_options.",
                field="enabled_options",
            )

        if "neighbor_info" in self.enabled_options or "neighbor_info" in self.disabled_options:
            bad_field = (
                "enabled_options" if "neighbor_info" in self.enabled_options else "disabled_options"
            )
            raise TemplateValidationError(
                "neighbor_info must not appear in enabled_options/disabled_options; "
                "set neighbor_info.enabled instead.",
                field=bad_field,
                hint=(
                    "Replace `neighbor_info` in the list with a "
                    "`neighbor_info: {enabled: true}` block."
                ),
            )

    def _check_name_patterns(self) -> None:
        """Check both name patterns' byte limits, then the name capacity floor.

        Raises:
            NamePatternError: If a name pattern's widest rendering
                overflows its firmware byte limit.
            NameCapacityError: If the smaller name pattern's capacity is
                below the configured floor and ``name_capacity_strict`` is
                true.
        """
        _check_pattern_fits(
            self.short_name_spec(),
            self.short_name_pattern,
            limit=SHORT_NAME_MAX_BYTES,
            field="short_name_pattern",
        )
        _check_pattern_fits(
            self.long_name_spec(),
            self.long_name_pattern,
            limit=LONG_NAME_MAX_BYTES,
            field="long_name_pattern",
        )

        field, pattern, spec = self._limiting_name_pattern()
        if spec.capacity < self.name_min_capacity and self.name_capacity_strict:
            raise NameCapacityError(
                f"{field} {pattern!r} over a "
                f"{len(self.name_suffix_alphabet)}-character alphabet yields only "
                f"{spec.capacity} names, below the configured floor of "
                f"{self.name_min_capacity}.",
                pattern=pattern,
                capacity=spec.capacity,
                floor=self.name_min_capacity,
                field=field,
            )

    def _limiting_name_pattern(self) -> tuple[str, str, PatternSpec]:
        """Pick the name pattern that runs out first.

        Each pattern has its own namespace (``allocate_names`` falls back to
        the long one's own next free name), so the fleet is capped by the
        smaller one.

        Returns:
            ``(field, pattern, spec)`` of ``long_name_pattern`` when it
            yields fewer names than ``short_name_pattern``, else of
            ``short_name_pattern``.
        """
        short, long_spec = self.short_name_spec(), self.long_name_spec()
        if long_spec.capacity < short.capacity:
            return "long_name_pattern", self.long_name_pattern, long_spec
        return "short_name_pattern", self.short_name_pattern, short

    def _check_version(self) -> None:
        """Refuse a template written for a newer meshprovision.

        Raises:
            TemplateValidationError: If ``version`` is newer than
                :data:`TEMPLATE_VERSION`.
        """
        if self.version > TEMPLATE_VERSION:
            raise TemplateValidationError(
                f"Template version {self.version} is newer than this meshprovision "
                f"understands (version {TEMPLATE_VERSION}).",
                field="version",
                hint="Upgrade meshprovision, or use a template written for this version.",
            )

    def _check_admin_nodes(self) -> None:
        """Check the ``admin_nodes`` count, then each reference's format.

        Raises:
            TemplateValidationError: If more than
                :data:`~meshprovision.errors.MAX_ADMIN_KEYS` admin node
                references are configured, or a reference is malformed,
                ends in a reserved suffix, or starts with the observed
                prefix.
        """
        if len(self.admin_nodes) > MAX_ADMIN_KEYS:
            raise TemplateValidationError(
                f"admin_nodes has {len(self.admin_nodes)} entries; the firmware "
                f"supports at most {MAX_ADMIN_KEYS}.",
                field="admin_nodes",
            )
        for ref in self.admin_nodes:
            problem = owner_ref_problem(ref)
            if problem is RefProblem.BAD_SHAPE:
                raise TemplateValidationError(
                    f"admin_nodes entry {ref!r} is not a valid node reference "
                    f"(expected {REF_SHAPE_TEXT}).",
                    field="admin_nodes",
                )
            if problem is RefProblem.RESERVED_SUFFIX:
                raise TemplateValidationError(
                    f"admin_nodes entry {ref!r} must not end in {RESERVED_SUFFIXES_TEXT}.",
                    field="admin_nodes",
                    hint=(
                        "admin_nodes holds node references; meshprovision appends "
                        "these suffixes itself when it looks up the Keys sheet."
                    ),
                )
            if problem is RefProblem.OBSERVED_PREFIX:
                raise TemplateValidationError(
                    f"admin_nodes entry {ref!r} must not start with {OBSERVED_PREFIX!r}.",
                    field="admin_nodes",
                    hint=(
                        "Give the key a real name with `mesh admin import <NAME>=<BASE64>` "
                        "(`mesh adopt --show-admin-keys` prints that command with an observed "
                        "key's material filled in), or use `mesh admin bootstrap --ref <NAME>`, "
                        "and list that name here."
                    ),
                )

    def _check_security_interlocks(self) -> None:
        """Check the admin-channel and zero-admin-keys lockdown interlocks.

        Raises:
            TemplateValidationError: If the legacy admin channel is
                enabled, or ``is_managed`` is set with no ``admin_nodes``.
        """
        if self.security.admin_channel_enabled:
            raise TemplateValidationError(
                "The legacy admin channel is never used by meshprovision; "
                "admin_channel_enabled must be false.",
                field="security.admin_channel_enabled",
            )

        if self.security.is_managed and not self.admin_nodes:
            raise TemplateValidationError(
                "is_managed=true with zero admin_nodes would lock the node with "
                "nobody able to administer it.",
                field="security.is_managed",
                hint="Add 1-3 refs to admin_nodes, or set security.is_managed to false.",
            )

    def short_name_spec(self) -> PatternSpec:
        """Compile :attr:`short_name_pattern`.

        Returns:
            The compiled :class:`PatternSpec`.
        """
        return PatternSpec.compile(
            self.short_name_pattern, self.name_suffix_alphabet, field="short_name_pattern"
        )

    def long_name_spec(self) -> PatternSpec:
        """Compile :attr:`long_name_pattern`.

        Returns:
            The compiled :class:`PatternSpec`.
        """
        return PatternSpec.compile(
            self.long_name_pattern, self.name_suffix_alphabet, field="long_name_pattern"
        )

    def option_state(self) -> Mapping[str, bool]:
        """Build a single enabled/disabled mapping over every configured option.

        Returns:
            A read-only mapping: ``True`` for each name in
            :attr:`enabled_options`, ``False`` for each name in
            :attr:`disabled_options`.
        """
        state: dict[str, bool] = {}
        for opt in self.enabled_options:
            state[opt] = True
        for opt in self.disabled_options:
            state[opt] = False
        return MappingProxyType(state)

    def _option_warnings(self) -> tuple[TemplateWarning, ...]:
        """Warn about module options the plan will not write.

        Returns:
            One ``"unknown_option"`` or ``"option_has_no_switch"`` warning
            per such option, ``enabled_options`` first.
        """
        warnings: list[TemplateWarning] = []
        for field_name, options in (
            ("enabled_options", self.enabled_options),
            ("disabled_options", self.disabled_options),
        ):
            for opt in options:
                if opt not in KNOWN_MODULE_OPTIONS:
                    message = (
                        f"Option {opt!r} is not a known Meshtastic module option; "
                        "it is ignored (nothing is written to the device for it)."
                    )
                    warnings.append(TemplateWarning("unknown_option", message, field=field_name))
                elif opt in MODULES_WITHOUT_ENABLED:
                    message = (
                        f"Option {opt!r} has no on/off switch in the firmware (its module "
                        f"config has no 'enabled' field), so listing it in {field_name} "
                        "does nothing; remove it."
                    )
                    if opt in type(self).model_fields:
                        message += f" Configure it in its own '{opt}:' section."
                    warnings.append(
                        TemplateWarning("option_has_no_switch", message, field=field_name)
                    )
        return tuple(warnings)

    def collect_warnings(self) -> tuple[TemplateWarning, ...]:
        """Compute every non-fatal finding about this template.

        Pure and deterministic. Does not need any database state, unlike
        :func:`check_capacity_utilization` (which needs the count of
        names already in use, not knowable at template-load time).

        Returns:
            A tuple of :class:`TemplateWarning`, in a fixed order:
            module-option warnings first (unknown, or without an on/off
            switch), then a capacity-below-floor warning (when not already
            a hard error), then a long-name-near-limit warning, then a
            role-never-announces warning, then a preset-deprecated warning,
            then a duty-cycle-overridden warning.
        """
        warnings = list(self._option_warnings())

        field, pattern, spec = self._limiting_name_pattern()
        if spec.capacity < self.name_min_capacity:
            warnings.append(
                TemplateWarning(
                    "capacity_below_floor",
                    f"{field} {pattern!r} over a "
                    f"{len(self.name_suffix_alphabet)}-character alphabet yields "
                    f"only {spec.capacity} names (configured floor "
                    f"{self.name_min_capacity}).",
                    field=field,
                )
            )

        long_spec = self.long_name_spec()
        if long_spec.widest_byte_length() > LONG_NAME_MAX_BYTES - 4:
            warnings.append(
                TemplateWarning(
                    "long_name_near_limit",
                    f"long_name_pattern {self.long_name_pattern!r} renders at "
                    f"{long_spec.widest_byte_length()} UTF-8 bytes, within 4 bytes "
                    f"of the {LONG_NAME_MAX_BYTES}-byte firmware limit.",
                    field="long_name_pattern",
                )
            )

        if self.device.role == _HIDDEN_ROLE:
            warnings.append(
                TemplateWarning(
                    "role_never_announces",
                    f"device.role {_HIDDEN_ROLE} never sends the periodic node info "
                    "broadcast, so other nodes may not learn its public key for a long "
                    "time: direct messages to it and remote admin of it can fail until "
                    "they do.",
                    field="device.role",
                )
            )

        preset = self.lora.modem_preset
        deprecation = DEPRECATED_PRESETS.get(preset or "")
        if self.lora.use_preset and deprecation is not None:
            warnings.append(
                TemplateWarning(
                    "preset_deprecated",
                    f"lora.modem_preset {preset} {deprecation}.",
                    field="lora.modem_preset",
                )
            )

        limit = duty_cycle_limit(self.lora.region)
        if self.lora.override_duty_cycle and limit is not None:
            warnings.append(
                TemplateWarning(
                    "duty_cycle_overridden",
                    f"lora.override_duty_cycle true makes the firmware stop enforcing "
                    f"{self.lora.region}'s duty-cycle limit of {limit}: the node can then "
                    "transmit for longer than the region's rules allow.",
                    field="lora.override_duty_cycle",
                )
            )

        return tuple(warnings)


def load_template(path: Path | str) -> TemplateConfig:
    """Read, parse, and validate a template YAML file.

    Args:
        path: Path to the template file.

    Returns:
        The validated :class:`TemplateConfig`.

    Raises:
        TemplateValidationError: If the path's leading ``~user`` cannot
            be expanded, the file does not exist, is not a regular
            file or not UTF-8, is not valid YAML, its top level is not a mapping, or
            its contents fail :class:`TemplateConfig` validation.
        MeshprovisionError: Any structured error a
            :class:`TemplateConfig` validator raised directly (for
            example :class:`~meshprovision.errors.NamePatternError`)
            propagates unchanged -- see the module docstring for why.
    """
    try:
        resolved = Path(path).expanduser()
    except RuntimeError as exc:
        raise TemplateValidationError(
            "Template path: its leading ~ names a user whose home directory could not be found.",
            field=None,
            hint="Use an absolute path or ~/ in --template-path or MESHPROVISION_TEMPLATE_PATH.",
        ) from exc
    if not resolved.is_file():
        if resolved.exists():
            raise TemplateValidationError(
                f"Template is not a regular file: {resolved}",
                field=None,
                hint=(
                    "Point --template-path or MESHPROVISION_TEMPLATE_PATH at the YAML file itself."
                ),
            )
        raise TemplateValidationError(
            f"Template file not found: {resolved}",
            field=None,
            hint=(
                f"Run `mesh init` to create a starter template at {resolved}, or point "
                "--template-path or MESHPROVISION_TEMPLATE_PATH at your template."
            ),
        )
    try:
        text = resolved.read_text(encoding="utf-8")
    except UnicodeDecodeError as exc:
        raise TemplateValidationError(f"{resolved} must be UTF-8 encoded.", field=None) from exc
    except OSError as exc:
        raise TemplateValidationError(
            f"Could not read template file {resolved}: {exc}", field=None
        ) from exc
    return load_template_text(text, source=str(resolved))


class _UniqueKeySafeLoader(yaml.SafeLoader):
    """``yaml.SafeLoader`` that refuses aliases and a mapping repeating one of its own keys.

    PyYAML keeps the last value, so a pasted second ``region:`` in the
    ``lora:`` block would silently change what the template means. A key
    a ``<<`` merge brings in may still be overridden, as YAML intends.

    An alias (``*name``) is refused, as in a backup: a few nested ones
    make a structure exponentially larger than the file (a "billion
    laughs"), which validating and quoting it in an error would walk in
    full. No documented template uses one.
    """

    def compose_node(self, parent: Any, index: Any) -> Any:
        """Compose one node, refusing an alias.

        Args:
            parent: The parent node, as PyYAML passes it.
            index: The node's index or key in ``parent``.

        Returns:
            The composed node.

        Raises:
            yaml.composer.ComposerError: If the node is an alias.
        """
        if self.check_event(yaml.AliasEvent):
            mark = self.peek_event().start_mark  # type: ignore[no-untyped-call]
            raise yaml.composer.ComposerError(
                None, None, "aliases (*name) are not allowed in a template", mark
            )
        return super().compose_node(parent, index)

    def compose_mapping_node(self, anchor: dict[Any, yaml.Node]) -> yaml.MappingNode:
        """Compose a mapping, refusing a key it already holds.

        Checked on the mapping as written, before any ``<<`` merge is
        flattened into it, so a merge chain never looks like a repeat.

        Args:
            anchor: The mapping's anchor, as PyYAML passes it (typed as its stubs do).

        Returns:
            The composed mapping node.

        Raises:
            yaml.composer.ComposerError: If a key repeats, naming both lines.
        """
        node = super().compose_mapping_node(anchor)
        first_lines: dict[tuple[str, str], int] = {}
        for key_node, _ in node.value:
            if not isinstance(key_node, yaml.ScalarNode) or key_node.tag == _MERGE_TAG:
                continue
            key = (key_node.tag, key_node.value)
            first = first_lines.get(key)
            if first is not None:
                raise yaml.composer.ComposerError(
                    "while composing a mapping",
                    node.start_mark,
                    f"found duplicate key {key_node.value!r} (first given on line {first})",
                    key_node.start_mark,
                )
            first_lines[key] = key_node.start_mark.line + 1
        return node


_MERGE_TAG: Final[str] = "tag:yaml.org,2002:merge"


def load_template_text(text: str, *, source: str = "<string>") -> TemplateConfig:
    """Parse and validate template YAML already read into memory.

    Args:
        text: The template's raw YAML text.
        source: Human-readable description of where ``text`` came from,
            used in error messages and log lines.

    Returns:
        The validated :class:`TemplateConfig`.

    Raises:
        TemplateValidationError: If ``text`` is empty or comments-only
            (a YAML document that parses to ``None``), is not valid
            YAML (a mapping that repeats a key, an alias, nesting too
            deep for the parser, or a value PyYAML cannot construct
            included), its top level
            is not a mapping, or its contents fail
            :class:`TemplateConfig` validation. An empty document is
            rejected rather than silently treated as ``{}``, since that
            would apply every field default (region, preset, role, name
            pattern) with no warning.
        MeshprovisionError: Any structured error a :class:`TemplateConfig`
            validator raised directly propagates unchanged -- see the
            module docstring for why this loader deliberately does not
            catch it.
    """
    try:
        data = yaml.load(text, Loader=_UniqueKeySafeLoader)  # noqa: S506 - a SafeLoader
    except yaml.YAMLError as exc:
        raise TemplateValidationError(f"{source} is not valid YAML: {exc}", field=None) from exc
    except RecursionError as exc:
        raise TemplateValidationError(
            f"{source} is not valid YAML: nested too deeply.", field=None
        ) from exc
    except (ValueError, OverflowError) as exc:
        # A scalar PyYAML resolved but cannot construct: a date such as
        # 2026-13-45, an integer with too many digits, or a sexagesimal
        # float too long to convert.
        raise TemplateValidationError(
            f"{source} is not valid YAML: a value cannot be read ({exc}).", field=None
        ) from exc
    except (LookupError, AttributeError) as exc:
        # What PyYAML raises for a value its explicit tag cannot hold (`!!bool foo`).
        raise TemplateValidationError(
            f"{source} is not valid YAML: a value does not fit its !! tag.", field=None
        ) from exc

    if data is None:
        raise TemplateValidationError(
            f"{source} is empty (no settings found)",
            field=None,
            hint=(
                "An empty template would silently apply built-in defaults (region, "
                "preset, role, name pattern) to every node. Restore your template, or "
                "run `mesh init` in a new directory for a starter file based on "
                "template.example.yaml."
            ),
        )
    if not isinstance(data, Mapping):
        raise TemplateValidationError(f"The top level of {source} must be a mapping.", field=None)

    try:
        cfg = TemplateConfig.model_validate(data)
    except ValidationError as exc:
        raise TemplateValidationError(format_validation_error(exc, source=source)) from exc

    # Debug only: CliContext.load_template prints each warning to the operator.
    for warning in cfg.collect_warnings():
        _logger.debug("%s", warning.message)

    return cfg
