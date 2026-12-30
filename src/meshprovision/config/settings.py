"""Application settings, loaded from environment variables and ``.env``.

:class:`Settings` is a frozen ``pydantic`` model covering everything the
``mesh`` console script needs before it can do anything else: where the
ODS database and provisioning template live, where the HTTP response
cache is stored, how long cached entries stay fresh, the operator's
contact string (required by lorastats.pl), the lorastats regions to query,
and the logging verbosity.

:func:`load_settings` builds a :class:`Settings` instance by layering,
from lowest to highest precedence: an optional ``.env`` file, the process
environment, and explicit programmatic overrides. ``os.environ`` itself
is never mutated -- every layer is read into a plain ``dict`` first, so
loading settings twice in the same process (as tests routinely do) never
leaks state between calls.

Within the ``config`` group, :mod:`meshprovision.config.template` imports
:func:`format_validation_error` from here, and this module imports only
:mod:`meshprovision.config.env_trust` (the upward ``.env`` search and its
trust checks), never ``meshprovision.config.template``. Outside it, it
imports :func:`meshprovision.datasources.lorastats.validate_regions`, so a
malformed ``MESHPROVISION_LORASTATS_REGIONS`` fails at load time like any
other invalid setting.
"""

from __future__ import annotations

import io
import ipaddress
import logging
import os
import re
from collections.abc import Mapping
from pathlib import Path
from types import MappingProxyType
from typing import Final, Literal, TypeAlias
from urllib.parse import urlsplit

import dotenv
import platformdirs
from pydantic import BaseModel, ConfigDict, Field, ValidationError, field_validator

from meshprovision.config.env_trust import find_env_file, read_discovered_env_file
from meshprovision.datasources.lorastats import validate_regions
from meshprovision.errors import (
    CONTACT_POLICY,
    MISSING_CONTACT_HINT,
    MissingContactError,
    NodeIdError,
    SettingsError,
)
from meshprovision.nodeid import NodeId
from meshprovision.termsafe import terminal_safe

_logger = logging.getLogger(__name__)

__all__ = [
    "APP_NAME",
    "DEFAULT_CACHE_TTL",
    "DEFAULT_DB_PATH",
    "DEFAULT_LOG_LEVEL",
    "DEFAULT_TEMPLATE_PATH",
    "ENV_FIELD_MAP",
    "ENV_PREFIX",
    "FROM_ENVIRONMENT",
    "PROCESS_ENV_ONLY",
    "LogLevel",
    "Settings",
    "contact_problem",
    "default_cache_dir",
    "find_env_file",
    "format_validation_error",
    "load_settings",
]

APP_NAME: Final[str] = "meshprovision"
"""Application name used for the platform cache directory and elsewhere."""

ENV_PREFIX: Final[str] = "MESHPROVISION_"
"""Prefix shared by every environment variable meshprovision reads."""

DEFAULT_DB_PATH: Final[Path] = Path("data/nodes_db.ods")
"""Default path to the ODS node database, relative to the CWD."""

DEFAULT_TEMPLATE_PATH: Final[Path] = Path("config/template.yaml")
"""Default path to the provisioning template, relative to the CWD."""

DEFAULT_CACHE_TTL: Final[float] = 300.0
"""Default HTTP response cache time-to-live, in seconds."""

LogLevel: TypeAlias = Literal["DEBUG", "INFO", "WARNING", "ERROR", "CRITICAL"]
"""The set of logging verbosities accepted by :attr:`Settings.log_level`."""

DEFAULT_LOG_LEVEL: Final[LogLevel] = "WARNING"
"""Default logging verbosity."""

ENV_FIELD_MAP: Final[Mapping[str, str]] = MappingProxyType(
    {
        "MESHPROVISION_DB_PATH": "db_path",
        "MESHPROVISION_TEMPLATE_PATH": "template_path",
        "MESHPROVISION_CACHE_DIR": "cache_dir",
        "MESHPROVISION_CACHE_TTL": "cache_ttl",
        "MESHPROVISION_CONTACT": "contact",
        "MESHPROVISION_LORASTATS_REGIONS": "lorastats_regions",
        "MESHPROVISION_LOG_LEVEL": "log_level",
        "MESHPROVISION_NO_HINTS": "no_hints",
        "MESHPROVISION_NO_AUTO_RECORD": "no_auto_record",
        "MESHPROVISION_GATEWAY": "gateway",
        "MESHPROVISION_GATEWAY_HOST": "gateway_host",
        "MESHPROVISION_GATEWAY_PORT": "gateway_port",
        "MESHPROVISION_GATEWAY_BLE_ADDRESS": "gateway_ble_address",
    }
)
"""Maps every supported ``MESHPROVISION_*`` environment variable to the
:class:`Settings` field it populates."""

PROCESS_ENV_ONLY: Final[frozenset[str]] = frozenset(
    {"MESHPROVISION_KNOWN_BAD_KEYS", "MESHPROVISION_LOCK_TIMEOUT"}
)
"""``MESHPROVISION_*`` variables read straight from the process environment by
:mod:`meshprovision.crypto.known_bad_keys` and :mod:`meshprovision.db.locking`
-- never from ``.env``, and not :class:`Settings` fields."""


FROM_ENVIRONMENT: Final[str] = "environment"
""":attr:`Settings.contact_source` for a contact from the process environment."""


_RESERVED_CONTACT_DOMAINS: Final[frozenset[str]] = frozenset(
    {
        "example.com",
        "example.org",
        "example.net",
        "example",
        "test",
        "invalid",
        "localhost",
        "local",
        "internal",
        "home.arpa",
    }
)
"""Domains reserved for documentation and testing (RFC 2606, RFC 6761), for
local networks only (``.local``, RFC 6762; ``home.arpa``, RFC 8375; ``.internal``), or
this machine. A contact under one of them, or under a subdomain of one,
never reaches anyone."""

_EMAIL_DOMAIN_RE: Final[re.Pattern[str]] = re.compile(
    r"[A-Za-z0-9.-]+|\[(?:IPv6:)?([0-9A-Fa-f:.]+)\]"
)
"""An email address's whole domain part: a host name, or a bracketed IP
address literal (RFC 5321, ``[192.0.2.1]`` or ``[IPv6:2001:db8::1]``)."""

_TRAILING_COMMENT_RE: Final[re.Pattern[str]] = re.compile(r"\s+\([^()]*\)\Z")
"""A trailing RFC 5322 comment after an email address, ``me@host (Jan)``."""


def _ip_literal(host: str) -> ipaddress.IPv4Address | ipaddress.IPv6Address | None:
    """Parse ``host`` as an IP address, or return ``None`` for a host name."""
    try:
        return ipaddress.ip_address(host)
    except ValueError:
        return None


def _email_domain(text: str) -> str:
    """Return what follows an email contact's last ``@``, without ``>`` or a comment."""
    domain = _TRAILING_COMMENT_RE.sub("", text.rsplit("@", 1)[1])
    return domain.removesuffix(">") if "<" in text else domain


def _text_after_domain(text: str) -> bool:
    """Tell whether an email contact has more than a domain after its last ``@``."""
    if text.lower().startswith(("http://", "https://")) or "@" not in text:
        return False
    domain = _email_domain(text)
    match = _EMAIL_DOMAIN_RE.match(domain)
    return match is not None and match.end() < len(domain)


def _contact_host(text: str) -> str | None:
    """Return the host an email address or URL contact names, ``""`` for none.

    Returns ``None`` when ``text`` is neither an email address nor an
    ``http(s)://`` URL.
    """
    if text.lower().startswith(("http://", "https://")):
        try:
            return urlsplit(text).hostname or ""
        except ValueError:
            return ""
    if "@" not in text:
        return None
    domain = _email_domain(text)
    match = _EMAIL_DOMAIN_RE.fullmatch(domain)
    if match is None:
        return ""
    return match.group(1) or match.group(0)


def contact_problem(contact: str) -> str | None:
    """Say why a contact string cannot identify the operator, if it cannot.

    lorastats.pl bans IP addresses that send a dummy contact, so a contact
    must be an email address or an ``http(s)://`` URL in printable ASCII
    (it travels in an HTTP header), its domain must have two labels or
    more, none empty and the last not a number, and must not be a reserved
    example domain (``example.com``,
    ``*.example``, ``*.test``, ``*.invalid``, ``localhost``, ...), and an
    IP address in it must be a public one. Only reserved domains are
    recognised as placeholders: any other domain is taken to be yours.

    Args:
        contact: The contact string, as configured.

    Returns:
        ``None`` for a usable contact; otherwise a one-sentence reason.
    """
    text = contact.strip()
    if any(char < " " or char == "\x7f" for char in text):
        return "Contact has a line break or other control character, which no header can carry."
    if not text.isascii():
        return (
            f"Contact '{text}' has characters other than ASCII, which an HTTP header cannot "
            "carry: write the domain in punycode (xn--...) and drop diacritics from any name."
        )
    if _text_after_domain(text):
        return (
            f"Contact '{text}': the text after the last '@' must be only a domain; "
            "add a name as `Name <me@host>`."
        )
    host = _contact_host(text)
    if host is None:
        return f"Contact '{text}' is neither an email address nor an http(s):// URL."
    if not host.strip("."):
        return f"Contact '{text}' has no valid domain."
    address = _ip_literal(host)
    if address is not None:
        if address.is_global:
            return None
        return (
            f"Contact '{text}' names a loopback, private or reserved address, which reaches nobody."
        )
    labels = host.lower().rstrip(".").split(".")
    if "" in labels or labels[-1].isdigit():
        # An empty label (x..pl, .x.pl) or a number as the top-level label
        # (999.1.1.1, 1.2.3: not an IP address, as that was tried above)
        # names no host on the internet.
        return f"Contact '{text}' has no valid domain."
    if any(".".join(labels[i:]) in _RESERVED_CONTACT_DOMAINS for i in range(len(labels))):
        return (
            f"Contact '{text}' is a placeholder: its domain is reserved for examples "
            "and reaches nobody."
        )
    if len(labels) < 2:
        return f"Contact '{text}' has a single-label domain, which reaches nobody."
    return None


def default_cache_dir() -> Path | None:
    """Return the platform-appropriate user cache directory.

    Uses ``platformdirs`` so the location follows OS convention (for
    example ``~/.cache/meshprovision`` on Linux) without meshprovision
    having to special-case any platform itself.

    Returns:
        The default cache directory for meshprovision, or ``None`` when
        there is no home directory to put it under (``HOME`` and
        ``XDG_CACHE_HOME`` unset for a user with no passwd entry, as under
        some cron jobs and containers): only a command that uses the cache
        then fails (see :meth:`Settings.require_cache_dir`).
    """
    try:
        return Path(platformdirs.user_cache_dir(APP_NAME, appauthor=False))
    except RuntimeError:
        return None


class Settings(BaseModel):
    """Top-level application settings.

    Immutable once constructed (``frozen=True``): callers that need a
    modified copy use :meth:`with_overrides` rather than mutating fields
    in place, matching the project's immutability convention.

    Attributes:
        db_path: Path to the ODS node database.
        template_path: Path to the provisioning template YAML file.
        cache_dir: Directory the HTTP response cache is stored under;
            ``None`` when no default could be found (read it through
            :meth:`require_cache_dir`).
        cache_ttl: HTTP response cache time-to-live, in seconds.
        contact: Operator contact string sent to lorastats.pl in the
            ``User-Agent`` header. ``None`` when unset -- there is
            deliberately no default value.
        contact_source: Where :attr:`contact` came from, for hints:
            :data:`FROM_ENVIRONMENT`, or the absolute path of the
            ``.env`` file. ``None`` when not known (set directly).
        lorastats_regions: The lorastats regions ``mesh status`` queries
            when no ``--region`` is given, validated and NFC-normalized by
            :func:`~meshprovision.datasources.lorastats.validate_regions`.
            ``None`` when unset, meaning the list lorastats.pl's own site
            navigation names (see
            :mod:`~meshprovision.datasources.lorastats_regions`).
        log_level: Logging verbosity for the ``mesh`` console script.
            Defaults to ``"WARNING"`` -- a plain run stays quiet on
            stderr; ``-v`` raises this project's own loggers to
            ``INFO``, ``-vv``/``-vvv`` to ``DEBUG`` (see
            :func:`~meshprovision.cli.logging_setup.resolve_log_level`).
        no_hints: Whether commands leave out what to do next (see
            :mod:`meshprovision.cli.next_steps`).
        no_auto_record: Whether mesh leaves the database alone when a node or a
            website says what a node runs (see :mod:`meshprovision.cli.recording`).
        gateway: The hex digits of the node ``mesh probe`` asks through when no ``--gateway``
            is given, ``None`` when unset.
        gateway_host: How to reach that node, as ``--host``.
        gateway_port: The same, as ``--port``.
        gateway_ble_address: The same, as ``--ble-address``.
    """

    model_config = ConfigDict(
        frozen=True,
        extra="forbid",
        str_strip_whitespace=True,
        validate_default=True,
    )

    db_path: Path = DEFAULT_DB_PATH
    template_path: Path = DEFAULT_TEMPLATE_PATH
    cache_dir: Path | None = Field(default_factory=default_cache_dir)
    cache_ttl: float = Field(default=DEFAULT_CACHE_TTL, ge=0.0)
    contact: str | None = None
    contact_source: str | None = None
    lorastats_regions: tuple[str, ...] | None = None
    log_level: LogLevel = DEFAULT_LOG_LEVEL
    no_hints: bool = False
    no_auto_record: bool = False
    gateway: str | None = None
    gateway_host: str | None = None
    gateway_port: str | None = None
    gateway_ble_address: str | None = None

    @field_validator("gateway", mode="after")
    @classmethod
    def _parse_gateway(cls, value: str | None) -> str | None:
        """Return the hex digits of the gateway's node id.

        Args:
            value: The id as typed, ``None`` when unset.

        Raises:
            ValueError: If it is no node id.
        """
        if value is None:
            return None
        try:
            return NodeId.parse(value).hex
        except NodeIdError as exc:
            raise ValueError("it is not a node id, 8 hex digits such as deadbe0a") from exc

    @field_validator("db_path", "template_path", "cache_dir", mode="after")
    @classmethod
    def _expand(cls, value: Path | None) -> Path | None:
        """Expand a leading ``~`` in a path field.

        Relative paths are left relative to the current working
        directory (documented in the bundled ``env.example``); only
        user-home expansion happens here.

        Args:
            value: The path as parsed so far; ``None`` only for a
                :attr:`cache_dir` with no default, kept as it is.

        Returns:
            The path with any leading ``~`` expanded.

        Raises:
            ValueError: If the leading ``~user`` names no user here, so
                the error names the variable instead of a traceback.
        """
        if value is None:
            return None
        try:
            return Path(value).expanduser()
        except RuntimeError as exc:
            raise ValueError(UNEXPANDABLE_HOME) from exc

    @field_validator("contact", mode="before")
    @classmethod
    def _blank_contact_is_unset(cls, value: object) -> object:
        """Treat a blank or whitespace-only contact string as unset.

        ``MESHPROVISION_CONTACT=`` in ``.env`` is the documented shape of
        the bundled ``env.example`` for "not configured yet"; this
        validator turns that into ``None`` so :meth:`require_contact`
        sees it as unset rather than as an empty, technically-present
        value.

        Args:
            value: The raw value supplied for ``contact``.

        Returns:
            ``None`` when ``value`` is a blank/whitespace-only string;
            otherwise ``value`` unchanged.
        """
        if isinstance(value, str):
            stripped = value.strip()
            return stripped or None
        return value

    @field_validator("lorastats_regions", mode="before")
    @classmethod
    def _parse_regions(cls, value: object) -> object:
        """Split and validate a comma-separated lorastats region list.

        ``MESHPROVISION_LORASTATS_REGIONS=Zachód,PL`` arrives as one
        string. Blank entries are dropped; a list with no entry left is
        unset (the defaults apply), like a blank value of any other
        setting.

        Args:
            value: The raw value supplied for ``lorastats_regions``.

        Returns:
            ``None`` for a list without a non-blank entry, the validated
            regions for a string or a sequence of strings, otherwise
            ``value`` unchanged (for pydantic to reject).

        Raises:
            ValueError: If an entry is not a valid region (see
                :func:`~meshprovision.datasources.lorastats.validate_regions`).
        """
        entries = value.split(",") if isinstance(value, str) else value
        if not isinstance(entries, list | tuple) or not all(isinstance(e, str) for e in entries):
            return value
        if not any(entry.strip() for entry in entries):
            return None
        try:
            return validate_regions(entries)
        except SettingsError as exc:
            raise ValueError(exc.message) from exc

    @field_validator("log_level", mode="before")
    @classmethod
    def _upper(cls, value: object) -> object:
        """Normalize a log level string to stripped upper case.

        Args:
            value: The raw value supplied for ``log_level``.

        Returns:
            The stripped, upper-cased string when ``value`` is a string;
            otherwise ``value`` unchanged.
        """
        if isinstance(value, str):
            return value.strip().upper()
        return value

    def require_cache_dir(self) -> Path:
        """Return the cache directory, raising when there is none.

        Returns:
            :attr:`cache_dir`.

        Raises:
            SettingsError: If :attr:`cache_dir` is ``None``: no
                ``MESHPROVISION_CACHE_DIR`` and no home directory.
        """
        if self.cache_dir is None:
            raise SettingsError(
                "No cache directory: MESHPROVISION_CACHE_DIR is unset and there is no home "
                "directory to put the default one under.",
                hint="Set MESHPROVISION_CACHE_DIR (or HOME) and re-run.",
            )
        return self.cache_dir

    def require_contact(self) -> str:
        """Return the operator contact string, raising when unset.

        Returns:
            The configured, non-blank contact string.

        Raises:
            MissingContactError: If :attr:`contact` is ``None``.
            SettingsError: If :attr:`contact` is a placeholder (see
                :func:`contact_problem`).
        """
        if self.contact is None:
            raise MissingContactError()
        problem = contact_problem(self.contact)
        if problem is not None:
            raise SettingsError(f"MESHPROVISION_CONTACT: {problem}", hint=self.contact_hint())
        return self.contact

    def contact_hint(self) -> str:
        """Say how to fix the contact where it is actually set.

        The environment overrides ``.env``, so editing ``.env`` cannot fix
        a contact exported in the shell.

        Returns:
            A hint naming :attr:`contact_source`.
        """
        if self.contact_source == FROM_ENVIRONMENT:
            where = (
                "MESHPROVISION_CONTACT is set in your environment, which overrides .env: "
                "unset it, or export your own email address or URL."
            )
        elif self.contact_source is not None:
            where = (
                f"Set MESHPROVISION_CONTACT in {self.contact_source} to your own email "
                "address or URL."
            )
        else:
            return MISSING_CONTACT_HINT
        return f"{where} {CONTACT_POLICY}"

    def user_agent(
        self, *, version: str | None = None, require_contact: bool = True, sends: bool = True
    ) -> str:
        """Build the ``User-Agent`` string sent to lorastats.pl.

        Args:
            version: Package version to embed. Defaults to
                ``meshprovision.__version__``.
            require_contact: Whether a missing :attr:`contact` should
                raise. Set to ``False`` on paths that never query
                lorastats, where contact-bearing identification is not
                required.
            sends: ``False`` for a client that sends nothing (``--no-fetch``):
                the agent is then the bare product token, and the contact
                is neither required nor checked.

        Returns:
            A string of the form ``"meshprovision/<version> (+<contact>)"``,
            or bare ``"meshprovision/<version>"`` when nothing is sent, or
            ``require_contact`` is ``False`` and no contact is configured.

        Raises:
            MissingContactError: If :attr:`contact` is unset **and**
                ``require_contact`` is ``True`` -- this is the single
                startup gate lorastats.pl access requires.
            SettingsError: If :attr:`contact` is set but is a
                placeholder (see :func:`contact_problem`), whatever
                ``require_contact`` says, unless nothing is sent.
        """
        if version is None:
            from meshprovision import __version__ as package_version

            version = package_version
        if not sends or (not require_contact and self.contact is None):
            return f"meshprovision/{version}"
        contact = self.require_contact()
        return f"meshprovision/{version} (+{contact})"

    def with_overrides(self, **changes: object) -> Settings:
        """Return a new :class:`Settings` with the given fields replaced.

        The project's immutability convention: this never mutates
        ``self``. The copy is re-validated (not just shallow-copied) so
        an override that would violate a field constraint is caught
        immediately.

        Args:
            **changes: Field name/value pairs to replace.

        Returns:
            A new, independently validated :class:`Settings` instance.
        """
        copied = self.model_copy(update=changes, deep=False)
        return Settings.model_validate(copied.model_dump())


def _unrecognized_env_keys(source: Mapping[str, object]) -> set[str]:
    """Return every key in ``source`` that looks like a mistyped ``MESHPROVISION_*`` variable.

    Args:
        source: A ``.env``/environment mapping to scan the keys of.

    Returns:
        Every key starting with :data:`ENV_PREFIX` that is not a name in
        :data:`ENV_FIELD_MAP` or :data:`PROCESS_ENV_ONLY`.
    """
    return {
        k
        for k in source
        if k.startswith(ENV_PREFIX) and k not in ENV_FIELD_MAP and k not in PROCESS_ENV_ONLY
    }


def _read_dotenv(path: Path, *, discovered: bool) -> dict[str, str | None] | None:
    """Parse one ``.env`` file, refusing one that is not UTF-8.

    Args:
        path: The ``--env-file`` value, or the discovered ``.env``.
        discovered: True when ``path`` came from the upward search, so it
            must pass :func:`read_discovered_env_file`'s trust checks.

    Returns:
        The parsed values, or ``None`` for an explicit path that is not
        a file (an explicit ``--env-file`` that does not exist is
        ignored, as before).

    Raises:
        SettingsError: If the file is not valid UTF-8, or a discovered
            file is refused by :func:`read_discovered_env_file`.
    """
    try:
        if discovered:
            text = read_discovered_env_file(path)
        elif path.is_file():
            text = path.read_text(encoding="utf-8")
        else:
            return None
    except UnicodeDecodeError as exc:
        raise SettingsError(
            f"{path} must be UTF-8 encoded.",
            hint="Re-save the file as UTF-8 (most editors offer the encoding on Save As).",
        ) from exc
    return dotenv.dotenv_values(stream=io.StringIO(text))


def load_settings(
    *,
    env_file: Path | str | None = None,
    environ: Mapping[str, str] | None = None,
    overrides: Mapping[str, object] | None = None,
    search_dotenv: bool = True,
) -> Settings:
    """Build a :class:`Settings` instance from ``.env``, the environment, and overrides.

    Layers, from lowest to highest precedence: values from a ``.env``
    file (explicit ``env_file``, or the nearest one found via
    :func:`find_env_file` when ``search_dotenv`` is true), then
    ``environ`` (defaulting to ``os.environ``), then ``overrides``.
    ``os.environ`` is never mutated.

    A ``.env`` file found via :func:`find_env_file` is only trusted if
    it is a regular file (a symlink's target counts) owned by the current
    user and not world-writable nor writable by a foreign or shared group,
    nor by another user or group through a POSIX ACL (see
    :func:`read_discovered_env_file`); an explicit ``env_file`` is
    operator-chosen and is loaded as-is.

    A blank value for any field (including ``MESHPROVISION_CONTACT=`` in
    ``.env``) is treated as "not set" rather than as an empty string,
    letting the field's own default (or lack of one) apply.

    A ``.env``/environment key that starts with :data:`ENV_PREFIX` but
    doesn't name a field in :data:`ENV_FIELD_MAP` (a typo, most often)
    is logged as a warning rather than silently ignored -- the affected
    field still falls back to its default either way, but the operator
    at least has a trail back to the cause. A :data:`PROCESS_ENV_ONLY`
    name is not a typo: from the environment it is silently left to its
    reader, and in ``.env`` (where it has no effect) it gets a warning
    saying so.

    Args:
        env_file: An explicit ``.env`` file to read. When given, it is
            used instead of searching; a path that is not an existing
            file contributes nothing (the ``mesh`` CLI refuses one up
            front, except for ``mesh init``).
        environ: The environment mapping to read ``MESHPROVISION_*``
            variables from. Defaults to ``os.environ``.
        overrides: Explicit field overrides, highest precedence. A
            ``None`` value in this mapping is ignored rather than
            treated as an explicit override.
        search_dotenv: Whether to search for the nearest ``.env`` file
            when ``env_file`` is not given.

    Returns:
        A validated :class:`Settings` instance.

    Raises:
        SettingsError: If a discovered ``.env`` file is refused (see
            :func:`read_discovered_env_file`), or the layered values fail
            :class:`Settings` validation.
    """
    values: dict[str, str] = {}
    origins: dict[str, str] = {}
    unrecognized: set[str] = set()
    if search_dotenv or env_file is not None:
        dotenv_path = Path(env_file) if env_file is not None else find_env_file()
        dotenv_values = (
            None if dotenv_path is None else _read_dotenv(dotenv_path, discovered=env_file is None)
        )
        if dotenv_values is not None and dotenv_path is not None:
            values.update({k: v for k, v in dotenv_values.items() if v is not None})
            origins.update(dict.fromkeys(values, str(dotenv_path.absolute())))
            unrecognized.update(_unrecognized_env_keys(dotenv_values))
            env_only = sorted(PROCESS_ENV_ONLY.intersection(dotenv_values))
            if env_only:
                _logger.warning(
                    "%s in .env %s ignored: read from the process environment only; "
                    "export it instead.",
                    ", ".join(env_only),
                    "is" if len(env_only) == 1 else "are",
                )

    source_environ = environ if environ is not None else os.environ
    from_environ = {k: v for k, v in source_environ.items() if k in ENV_FIELD_MAP}
    values.update(from_environ)
    origins.update(dict.fromkeys(from_environ, FROM_ENVIRONMENT))
    unrecognized.update(_unrecognized_env_keys(source_environ))

    if unrecognized:
        _logger.warning(
            "Unrecognized %s variable(s), ignored: %s. Run `mesh init` or see the bundled "
            "env.example for every supported name.",
            ENV_PREFIX.rstrip("_"),
            ", ".join(sorted(unrecognized)),
        )

    data: dict[str, object] = {}
    for env_name, field in ENV_FIELD_MAP.items():
        raw = values.get(env_name)
        if raw is not None and raw.strip():
            data[field] = raw.strip()

    if "contact" in data:
        # Terminal-safe: a project path with a non-UTF-8 byte decodes to a
        # lone surrogate, which a str field refuses (and a terminal cannot show).
        data["contact_source"] = terminal_safe(origins["MESHPROVISION_CONTACT"])
    if overrides:
        data.update({k: v for k, v in overrides.items() if v is not None})
        if overrides.get("contact") is not None and overrides.get("contact_source") is None:
            data.pop("contact_source", None)

    try:
        return Settings.model_validate(data)
    except ValidationError as exc:
        raise _settings_error(exc, origins, overrides or {}) from exc


UNEXPANDABLE_HOME: Final[str] = (
    "its leading ~ names a user whose home directory could not be found; "
    "use an absolute path or ~/ for your own home"
)
"""Why a path's ``~`` or ``~user`` prefix cannot be expanded (never echoes the value)."""

_ENV_NAME_OF_FIELD: Final[Mapping[str, str]] = MappingProxyType(
    {field: env_name for env_name, field in ENV_FIELD_MAP.items()}
)


def _settings_error(
    exc: ValidationError, origins: Mapping[str, str], overrides: Mapping[str, object]
) -> SettingsError:
    """Turn a :class:`Settings` validation failure into an error naming each variable.

    Each problem names the ``MESHPROVISION_*`` variable the user set, not
    the field, and where its value came from: the environment (which
    overrides ``.env``), the ``.env`` file by its path, or the command
    line. Like :func:`format_validation_error`, it never echoes a value.

    Args:
        exc: The validation failure.
        origins: Where each variable's value came from, by variable name
            (:data:`FROM_ENVIRONMENT` or a ``.env`` path).
        overrides: The command-line overrides, by field name.

    Returns:
        The error to raise.
    """
    lines = [f"Settings failed validation ({exc.error_count()} problem(s)):"]
    for err in exc.errors():
        field = str(err["loc"][0]) if err["loc"] else ""
        env_name = _ENV_NAME_OF_FIELD.get(field)
        if overrides.get(field) is not None or env_name is None:
            name = f"{field or '<root>'} (from the command line)"
        elif origins.get(env_name) == FROM_ENVIRONMENT:
            name = f"{env_name} (from the environment)"
        elif env_name in origins:
            name = f"{env_name} (from {origins[env_name]})"
        else:
            name = env_name
        lines.append(f"  {name}: {err['msg'].removeprefix('Value error, ')}")
    return SettingsError(
        "\n".join(lines),
        hint=(
            "Fix or unset it; every variable is described in "
            "docs/configuration.md#environment-variables."
        ),
    )


def format_validation_error(exc: ValidationError, *, source: str) -> str:
    r"""Render a pydantic :class:`ValidationError` as operator-readable text.

    Deliberately omits each error's ``input`` value: a template or
    environment value could be sensitive (a path containing a username,
    or worse), so nothing that was actually submitted is echoed back.

    Args:
        exc: The validation error to render.
        source: Human-readable description of what was being validated
            (a file path, or ``"environment/.env"``).

    Returns:
        A multi-line string: a header naming ``source`` and the problem
        count, followed by one indented ``field.path: message`` line per
        error. A control character in a path (an unknown key may hold a
        newline) is escaped.
    """
    lines = [f"{source} failed validation ({exc.error_count()} problem(s)):"]
    for err in exc.errors():
        loc = terminal_safe(".".join(str(part) for part in err["loc"])) or "<root>"
        lines.append(f"  {loc}: {err['msg']}")
    return "\n".join(lines)
