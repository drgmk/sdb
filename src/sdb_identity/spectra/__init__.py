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

__all__ = [
    "SegmentSummary", "SpectralImport", "SpectralInspection",
    "SpectralService", "inspect_spectral_asset",
    "LegacySpectrumDump", "LegacySpectrumExclusion", "LegacySpectrumRow",
    "LegacyTargetMatch", "import_legacy_spectra",
    "read_legacy_spectrum_dump",
]
