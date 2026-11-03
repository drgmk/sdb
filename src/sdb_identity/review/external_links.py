"""External archive links shared by the review workspace and sky page."""

from __future__ import annotations

from urllib.parse import urlencode

from ..external_services import simbad_identifier_route


def target_external_resources(
    identifier: str,
    *,
    ra_deg: object,
    dec_deg: object,
    route_root: str = "",
) -> list[dict[str, str]]:
    """Return the standard target links used across the review interface."""
    resources = [{
        "label": "SIMBAD",
        "title": "SIMBAD",
        "url": simbad_identifier_route(identifier, root=route_root),
    }]
    if ra_deg is None or dec_deg is None:
        return resources
    ra = str(float(ra_deg))
    dec = str(float(dec_deg))
    coordinate = f"{ra} {dec}"
    comma_coordinate = f"{ra},{dec}"
    resources.extend([
        {
            "label": "CDS",
            "title": "CDS Portal",
            "url": (
                "https://cdsportal.u-strasbg.fr/?"
                + urlencode({"target": coordinate})
            ),
        },
        {
            "label": "CASSIS",
            "title": "Cornell Atlas of Spitzer IRS Sources",
            "url": (
                "https://cassis.sirtf.com/atlas/cgi/radec.py?"
                + urlencode({"ra": ra, "dec": dec, "radius": 20})
            ),
        },
        {
            "label": "Finder",
            "title": "IRSA Finder Chart",
            "url": (
                "https://irsa.ipac.caltech.edu/applications/finderchart/"
                "servlet/api?"
                + urlencode({
                    "mode": "getResult",
                    "locstr": comma_coordinate,
                })
            ),
        },
        {
            "label": "Spitzer",
            "title": "Spitzer Heritage Archive",
            "url": (
                "https://sha.ipac.caltech.edu/applications/Spitzer/SHA/?"
                + urlencode({
                    "api": "search",
                    "searchoption": "POSITION",
                    "sr": "180s",
                    "WorldPt": f"{ra};{dec};EQ_J2000",
                    "execute": "true",
                })
            ),
        },
        {
            "label": "MAST",
            "title": "MAST Portal",
            "url": (
                "https://mast.stsci.edu/portal/Mashup/Clients/Mast/"
                "Portal.html?"
                + urlencode({"searchQuery": comma_coordinate})
            ),
        },
        {
            "label": "ESASky",
            "title": "ESASky",
            "url": (
                "https://sky.esa.int/?"
                + urlencode({
                    "action": "goto",
                    "fov": "0.25",
                    "cooframe": "J2000",
                    "sci": "true",
                    "hips": "AllWISE color",
                    "target": coordinate,
                })
            ),
        },
    ])
    return resources
