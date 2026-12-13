from .policies import (
    extract_policy,
    AggregationPolicy,
    HDAMode,
    HDAFunction,
    has_hda_policy,
)
from .naming import build_index, build_table_name


def __getattr__(name: str):
    if name == "HDAManager":
        from .manager import HDAManager
        return HDAManager
    if name == "HDAManagerFactory":
        from .factory import HDAManagerFactory
        return HDAManagerFactory
    if name == "HDAStorage":
        from .storage import HDAStorage
        return HDAStorage
    raise AttributeError(f"module 'faaster.hda' has no attribute {name!r}")


__all__ = [
    "HDAManager",
    "HDAManagerFactory",
    "AggregationPolicy",
    "HDAMode",
    "HDAFunction",
    "extract_policy",
    "has_hda_policy",
    "HDAStorage",
    "build_index",
    "build_table_name",
]
