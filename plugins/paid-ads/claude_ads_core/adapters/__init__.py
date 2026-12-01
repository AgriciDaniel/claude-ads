"""Capability-led adapters for normalized Claude Ads inputs."""

from .base import (
    MAX_EXPORT_BYTES,
    MAX_EXPORT_COLUMNS,
    MAX_EXPORT_ROWS,
    Adapter,
    AdapterCapabilities,
    AdapterError,
    BaseAdapter,
    Capability,
    MutationDisabledError,
)
from .csv_export import CSVExportError, GenericCSVExportAdapter
from .mappings_v1 import (
    LEGACY_PROFILES,
    NativeDateCheck,
    NativeExportProfile,
    NativeFieldMapping,
    NativeValueGuard,
    get_native_profile,
    get_native_profiles_for_platform,
)
from .native_export import NativeCSVExportAdapter, NativeExportError
from .ui_export import ForgivingExportAdapter, UIExportError, coerce_number, ingest_export, ingest_export_text

__all__ = [
    "LEGACY_PROFILES",
    "MAX_EXPORT_BYTES",
    "MAX_EXPORT_COLUMNS",
    "MAX_EXPORT_ROWS",
    "Adapter",
    "AdapterCapabilities",
    "AdapterError",
    "BaseAdapter",
    "CSVExportError",
    "Capability",
    "ForgivingExportAdapter",
    "GenericCSVExportAdapter",
    "MutationDisabledError",
    "NativeCSVExportAdapter",
    "NativeDateCheck",
    "NativeExportError",
    "NativeExportProfile",
    "NativeFieldMapping",
    "NativeValueGuard",
    "UIExportError",
    "coerce_number",
    "get_native_profile",
    "get_native_profiles_for_platform",
    "ingest_export",
    "ingest_export_text",
]
