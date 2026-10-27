"""SQLAlchemy model registry. Importing this package registers all tables."""

from .base import Base
from . import access, identity, samples, alma, catalogs, metadata, hierarchy, photometry, batch, curated, reference, exports, spectra  # noqa: F401

__all__ = ["Base"]
