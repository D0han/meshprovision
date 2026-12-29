"""Every dataclass of the package can be defined on Python 3.11 too.

There a ``MappingProxyType`` is not hashable, so ``dataclass`` refuses it as a default and the
module cannot be imported. From 3.12 on it is accepted, so only this test shows it there.
"""

from __future__ import annotations

import dataclasses
import importlib
import inspect
import pkgutil
from types import MappingProxyType

import pytest

import meshprovision

pytestmark = pytest.mark.unit


def _refused_on_3_11(cls: type) -> list[str]:
    return [
        f"{cls.__module__}.{cls.__qualname__}.{field.name}"
        for field in dataclasses.fields(cls)
        if isinstance(field.default, MappingProxyType)
    ]


def test_no_dataclass_field_has_a_mapping_proxy_as_its_default() -> None:
    names = [
        found.name
        for found in pkgutil.walk_packages(meshprovision.__path__, "meshprovision.")
        if not found.name.endswith("__main__")
    ]
    classes = {
        cls
        for name in names
        for _, cls in inspect.getmembers(importlib.import_module(name), inspect.isclass)
        if dataclasses.is_dataclass(cls) and cls.__module__.startswith("meshprovision.")
    }

    assert len(classes) > 100
    assert [name for cls in classes for name in _refused_on_3_11(cls)] == []
