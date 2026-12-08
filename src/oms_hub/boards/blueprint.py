"""Feb 2025 NBOME blueprint reference and the miss -> blueprint rollup."""

from __future__ import annotations

import json
from collections.abc import Mapping
from dataclasses import dataclass
from functools import lru_cache
from importlib import resources
from types import MappingProxyType

UNKNOWN = "unknown"
OPP_OMT = "opp_omt"


@dataclass(frozen=True)
class Category:
    code: str
    label: str
    min_pct: int


@dataclass(frozen=True)
class Blueprint:
    version: str
    dim1: tuple[Category, ...]
    dim2: tuple[Category, ...]
    system_to_dim2: Mapping[str, str]


def _resource_name(version: str) -> str:
    return f"blueprint_{version.replace('-', '_')}.json"


@lru_cache(maxsize=None)
def load_blueprint(version: str = "2025-02") -> Blueprint:
    """Load a blueprint version packaged with oms_hub.boards."""
    resource = resources.files("oms_hub.boards").joinpath(_resource_name(version))
    if not resource.is_file():
        raise ValueError(f"unknown blueprint version: {version!r}")
    data = json.loads(resource.read_text(encoding="utf-8"))
    return Blueprint(
        version=data["version"],
        dim1=tuple(Category(**c) for c in data["dim1"]),
        dim2=tuple(Category(**c) for c in data["dim2"]),
        system_to_dim2=MappingProxyType(dict(data["system_to_dim2"])),
    )


def dim1_for(is_omm: bool, discipline: str, override: str | None) -> str:
    """Dimension 1 code: manual override, else OMM -> opp_omt, else unknown."""
    if override is not None:
        return override
    if is_omm or discipline == "OMM":
        return OPP_OMT
    return UNKNOWN


def dim2_for(system: str, override: str | None) -> str:
    """Dimension 2 code: manual override, else the system rollup, else unknown."""
    if override is not None:
        return override
    return load_blueprint().system_to_dim2.get(system, UNKNOWN)
