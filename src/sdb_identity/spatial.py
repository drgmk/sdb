"""Bounded positional candidate queries over SDB targets."""

from __future__ import annotations

import math

from sqlalchemy import or_, select
from sqlalchemy.orm import Session

from .models.identity import Target


def target_position_candidates(
    session: Session,
    *,
    ra_deg: float,
    dec_deg: float,
    radius_arcsec: float,
    exclude_target_id: int | None = None,
) -> tuple[Target, ...]:
    """Return a conservative indexed box around one sky position.

    Callers must still apply their exact angular-separation test.  The RA
    interval is deliberately widened at the most polar edge of the box so a
    spherical cone is never clipped by the cheap SQL preselection.
    """

    radius_deg = float(radius_arcsec) / 3600.0
    if not math.isfinite(radius_deg) or radius_deg < 0:
        raise ValueError("spatial radius must be a finite non-negative value")
    ra = float(ra_deg) % 360.0
    dec = float(dec_deg)
    if not math.isfinite(ra) or not math.isfinite(dec) or not -90.0 <= dec <= 90.0:
        raise ValueError("spatial position must contain finite sky coordinates")

    dec_min = max(-90.0, dec - radius_deg)
    dec_max = min(90.0, dec + radius_deg)
    query = select(Target).where(Target.dec2000_deg.between(dec_min, dec_max))
    if exclude_target_id is not None:
        query = query.where(Target.id != int(exclude_target_id))

    polar_edge = max(abs(dec_min), abs(dec_max))
    if polar_edge < 89.999999:
        cos_edge = math.cos(math.radians(polar_edge))
        ra_half_width = min(180.0, radius_deg / max(cos_edge, 1e-9))
        if ra_half_width < 180.0:
            low = ra - ra_half_width
            high = ra + ra_half_width
            if low < 0.0:
                query = query.where(or_(
                    Target.ra2000_deg >= low + 360.0,
                    Target.ra2000_deg <= high,
                ))
            elif high >= 360.0:
                query = query.where(or_(
                    Target.ra2000_deg >= low,
                    Target.ra2000_deg <= high - 360.0,
                ))
            else:
                query = query.where(Target.ra2000_deg.between(low, high))

    return tuple(session.scalars(query.order_by(Target.id)))
