"""Spectral product storage, decisions, and portable export."""

from .service import (
    SegmentSummary,
    SpectralInspection,
    SpectralImport,
    SpectralService,
    inspect_spectral_asset,
)
from .legacy import (
    LegacySpectrumDump,
    LegacySpectrumExclusion,
    LegacySpectrumRow,
    LegacyTargetMatch,
    import_legacy_spectra,
    read_legacy_spectrum_dump,
)
from .spitzer import (
    SpitzerDiscovery,
    SpitzerIndexSummary,
    SpitzerLogRead,
    SpitzerObservation,
    SpitzerObservationMatch,
    SpitzerTargetDiscovery,
    discover_spitzer_observations,
    discover_spitzer_targets,
    index_spitzer_observation_log,
    link_cassis_product_to_spitzer_runs,
    read_spitzer_observation_log,
    search_spitzer_observations,
    spitzer_discovery_status,
)

__all__ = [
    "SegmentSummary", "SpectralImport", "SpectralInspection",
    "SpectralService", "inspect_spectral_asset",
    "LegacySpectrumDump", "LegacySpectrumExclusion", "LegacySpectrumRow",
    "LegacyTargetMatch", "import_legacy_spectra",
    "read_legacy_spectrum_dump",
    "SpitzerDiscovery", "SpitzerIndexSummary", "SpitzerLogRead",
    "SpitzerObservation",
    "SpitzerObservationMatch", "SpitzerTargetDiscovery",
    "index_spitzer_observation_log",
    "discover_spitzer_observations", "discover_spitzer_targets",
    "link_cassis_product_to_spitzer_runs",
    "read_spitzer_observation_log", "search_spitzer_observations",
    "spitzer_discovery_status",
]
