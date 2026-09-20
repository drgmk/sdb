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
    SpitzerIndexSummary,
    SpitzerLogRead,
    SpitzerObservation,
    SpitzerObservationMatch,
    index_spitzer_observation_log,
    read_spitzer_observation_log,
    search_spitzer_observations,
)

__all__ = [
    "SegmentSummary", "SpectralImport", "SpectralInspection",
    "SpectralService", "inspect_spectral_asset",
    "LegacySpectrumDump", "LegacySpectrumExclusion", "LegacySpectrumRow",
    "LegacyTargetMatch", "import_legacy_spectra",
    "read_legacy_spectrum_dump",
    "SpitzerIndexSummary", "SpitzerLogRead", "SpitzerObservation",
    "SpitzerObservationMatch", "index_spitzer_observation_log",
    "read_spitzer_observation_log", "search_spitzer_observations",
]
