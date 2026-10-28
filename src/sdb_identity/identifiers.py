"""Identifier normalization shared by identity, catalog, and target lookup."""

from __future__ import annotations


def normalize_identifier(value: str) -> str:
    """Return the case-insensitive lookup form stored in external identifiers."""

    return " ".join(str(value).upper().split())


def identifier_lookup_forms(value: str) -> tuple[str, ...]:
    """Return equivalent local lookup forms for a displayed SIMBAD name.

    SIMBAD decorates some main identifiers with an object-class marker, for
    example ``* 49 Cet``, ``V* GX And``, or ``** alf Cen``. Users normally
    omit that marker. Keep the stored identifier unchanged while making both
    spellings equivalent at lookup time.
    """

    normalized = normalize_identifier(value)
    if not normalized:
        return ()
    base = normalized
    for prefix in ("V* ", "** ", "* "):
        if base.startswith(prefix):
            base = base[len(prefix):].strip()
            break
    return tuple(dict.fromkeys((
        normalized,
        base,
        f"* {base}",
        f"V* {base}",
        f"** {base}",
    )))
