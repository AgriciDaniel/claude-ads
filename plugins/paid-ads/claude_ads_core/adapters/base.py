"""Adapter protocol, bounded file helpers, and safe read-only defaults."""

from __future__ import annotations

import math
import os
import stat
from abc import ABC, abstractmethod
from dataclasses import asdict, dataclass
from decimal import Decimal
from os import PathLike
from pathlib import Path
from typing import Any, Literal, Mapping, Protocol, Sequence, runtime_checkable

from ..contracts import ContractError, validate_contract
from ..models import AccountSnapshot

CapabilityMode = Literal["export-read", "live-read", "draft-write", "live-write"]
CapabilityStatus = Literal["declared", "implemented", "fixture-verified", "live-verified", "disabled"]

MAX_EXPORT_BYTES = 50 * 1024 * 1024
MAX_EXPORT_ROWS = 500_000
MAX_EXPORT_COLUMNS = 128


class AdapterError(RuntimeError):
    """Base exception for adapter failures."""


class MutationDisabledError(AdapterError):
    """Raised when an adapter is asked to mutate without write capability."""


def decimal_to_float(value: Decimal, error_cls: type[AdapterError] = AdapterError) -> float:
    """Convert a Decimal to a finite float or fail closed."""

    number = float(value)
    if not math.isfinite(number):
        raise error_cls("numeric value is outside the supported finite range")
    return number


def read_bounded_bytes(
    source: str | PathLike[str],
    *,
    error_cls: type[AdapterError] = AdapterError,
    max_bytes: int = MAX_EXPORT_BYTES,
) -> bytes:
    """Read a regular file within the bounded byte limit without stat-then-read TOCTOU."""

    path = Path(source)
    flags = os.O_RDONLY | getattr(os, "O_CLOEXEC", 0) | getattr(os, "O_NONBLOCK", 0)
    try:
        fd = os.open(path, flags)
    except OSError as exc:
        raise error_cls(f"cannot inspect export: {exc}") from exc
    try:
        st = os.fstat(fd)
        if not stat.S_ISREG(st.st_mode):
            raise error_cls(f"export is not a regular file: {path}")
        if st.st_size > max_bytes:
            raise error_cls(f"export exceeds {max_bytes} byte limit")
        with os.fdopen(fd, "rb", closefd=False) as handle:
            data = handle.read(max_bytes + 1)
    except error_cls:
        raise
    except OSError as exc:
        raise error_cls(f"cannot read export: {exc}") from exc
    finally:
        os.close(fd)
    if len(data) > max_bytes:
        raise error_cls(f"export exceeds {max_bytes} byte limit")
    return data


def decode_export_bytes(
    raw: bytes,
    *,
    error_cls: type[AdapterError] = AdapterError,
    allow_utf16: bool = False,
) -> str:
    """Decode UTF-8 (with optional BOM) or UTF-16 export bytes safely."""

    if allow_utf16 and (raw.startswith(b"\xff\xfe") or raw.startswith(b"\xfe\xff")):
        try:
            return raw.decode("utf-16")
        except UnicodeError as exc:
            raise error_cls(f"cannot read export: {exc}") from exc
    try:
        return raw.decode("utf-8-sig")
    except UnicodeError as exc:
        raise error_cls(f"cannot read export: {exc}") from exc


def finalize_account_snapshot(
    snapshot: AccountSnapshot,
    *,
    error_cls: type[AdapterError] = AdapterError,
) -> AccountSnapshot:
    """Validate and return an AccountSnapshot, failing closed on contract violations."""

    try:
        validate_contract("account-snapshot", snapshot)
    except ContractError as exc:
        raise error_cls(f"normalized snapshot violates AccountSnapshot contract: {exc}") from exc
    return snapshot


@dataclass(frozen=True)
class Capability:
    """One independently discoverable adapter capability."""

    capability_id: str
    mode: CapabilityMode
    status: CapabilityStatus
    disabled_reason: str | None = None

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass(frozen=True)
class AdapterCapabilities:
    """Runtime capability discovery result for one adapter."""

    schema_version: Literal["1.0.0"]
    adapter_id: str
    platform: str
    default_mutation_mode: Literal["read-only"]
    capabilities: tuple[Capability, ...]

    @property
    def writes_enabled(self) -> bool:
        return any(
            item.mode in {"draft-write", "live-write"}
            and item.status in {"implemented", "fixture-verified", "live-verified"}
            for item in self.capabilities
        )

    def to_dict(self) -> dict[str, Any]:
        return {
            "schema_version": self.schema_version,
            "adapter_id": self.adapter_id,
            "platform": self.platform,
            "default_mutation_mode": self.default_mutation_mode,
            "writes_enabled": self.writes_enabled,
            "capabilities": [item.to_dict() for item in self.capabilities],
        }


@runtime_checkable
class Adapter(Protocol):
    """Common interface for export, live-read, and future write adapters."""

    def discover_capabilities(self) -> AdapterCapabilities: ...

    def read_snapshot(self, source: str | PathLike[str]) -> AccountSnapshot: ...

    def draft_changes(self, requested_changes: Sequence[Mapping[str, Any]]) -> Mapping[str, Any]: ...

    def apply_changes(self, mutation_plan: Mapping[str, Any]) -> Mapping[str, Any]: ...

    def verify_changes(self, mutation_record: Mapping[str, Any]) -> Mapping[str, Any]: ...

    def rollback(self, mutation_record: Mapping[str, Any]) -> Mapping[str, Any]: ...


class BaseAdapter(ABC):
    """Base adapter whose mutation surface is denied unless overridden."""

    platform: str
    adapter_id: str

    @abstractmethod
    def discover_capabilities(self) -> AdapterCapabilities:
        """Return executable capabilities rather than inferred platform support."""

    @abstractmethod
    def read_snapshot(self, source: str | PathLike[str]) -> AccountSnapshot:
        """Read authorized data and normalize it to an AccountSnapshot."""

    def _mutation_disabled(self, operation: str) -> MutationDisabledError:
        return MutationDisabledError(
            f"{self.adapter_id} is read-only; {operation} requires a separately verified write adapter"
        )

    def draft_changes(self, requested_changes: Sequence[Mapping[str, Any]]) -> Mapping[str, Any]:
        raise self._mutation_disabled("draft_changes")

    def apply_changes(self, mutation_plan: Mapping[str, Any]) -> Mapping[str, Any]:
        raise self._mutation_disabled("apply_changes")

    def verify_changes(self, mutation_record: Mapping[str, Any]) -> Mapping[str, Any]:
        raise self._mutation_disabled("verify_changes")

    def rollback(self, mutation_record: Mapping[str, Any]) -> Mapping[str, Any]:
        raise self._mutation_disabled("rollback")
