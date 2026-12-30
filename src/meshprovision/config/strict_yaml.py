"""Read the YAML files the operator writes, refusing what YAML would quietly accept.

Shared by the template (:mod:`meshprovision.config.template`) and the
fleets beside it (:mod:`meshprovision.config.fleets`).
"""

from __future__ import annotations

from typing import Any, Final

import yaml

from meshprovision.errors import TemplateValidationError

__all__ = ["load_yaml"]

_MERGE_TAG: Final[str] = "tag:yaml.org,2002:merge"


class _UniqueKeySafeLoader(yaml.SafeLoader):
    """``yaml.SafeLoader`` that refuses aliases and a mapping repeating one of its own keys.

    PyYAML keeps the last value, so a pasted second ``region:`` in a
    ``lora:`` block would silently change what the file means. A key
    a ``<<`` merge brings in may still be overridden, as YAML intends.

    An alias (``*name``) is refused, as in a backup: a few nested ones
    make a structure exponentially larger than the file (a "billion
    laughs"), which validating and quoting it in an error would walk in
    full. No documented file uses one.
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
            raise yaml.composer.ComposerError(None, None, "aliases (*name) are not allowed", mark)
        return super().compose_node(parent, index)

    def compose_mapping_node(self, anchor: Any) -> yaml.MappingNode:
        """Compose a mapping, refusing a key it already holds.

        Checked on the mapping as written, before any ``<<`` merge is
        flattened into it, so a merge chain never looks like a repeat.

        Args:
            anchor: The mapping's anchor, as PyYAML passes it (typed loosely: the stubs of
                PyYAML differ between releases).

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


def load_yaml(text: str, *, source: str) -> object:
    """Parse one YAML document.

    Args:
        text: The raw YAML text.
        source: Human-readable description of where ``text`` came from,
            used in error messages.

    Returns:
        What the document holds, ``None`` when it is empty or only comments.

    Raises:
        TemplateValidationError: If ``text`` is not valid YAML: a mapping
            that repeats a key, an alias, nesting too deep for the parser,
            or a value PyYAML cannot construct included.
    """
    try:
        return yaml.load(text, Loader=_UniqueKeySafeLoader)  # noqa: S506 - a SafeLoader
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
