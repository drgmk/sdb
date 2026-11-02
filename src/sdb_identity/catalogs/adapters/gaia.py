from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor, as_completed
from io import BytesIO
import math
import os
import re

from astropy.io.votable import parse_single_table
from astroquery.vizier import Vizier
import requests

from ...astroquery_config import (
    VizierMirrorError,
    configured_vizier_client,
    query_vizier_mirrors,
)
from ..registry import catalog_provider
from ..types import CatalogCandidate, CatalogQueryContext, MeasurementValue
from ..provenance import (
    CatalogProvenance,
    vizier_entry_url,
    vizier_readme_url,
    with_payload_provenance,
)
from ...providers import ProviderError
from .vizier import row_float, row_payload, row_text
from .review_metadata import add_review_metadata, PositionUncertainty, ReviewField


_GAIA_DR3_IDENTIFIER = re.compile(r"^Gaia\s+DR3\s+(\d+)$", re.IGNORECASE)
_PROVIDER = catalog_provider("gaia_dr3")
GAIA_TAP_URL_ENV = "SDB_GAIA_TAP_URL"
DEFAULT_GAIA_TAP_URL = "https://gea.esac.esa.int/tap-server/tap/sync"

# Riello et al. (2021), table 2 and equation 21.  The corrected BP/RP
# excess-factor relation is calibrated for -1 <= BP-RP <= 7, and the paper
# recommends applying the scatter-based quality cut only for G > 4.
_BP_RP_EXCESS_NSIGMA = 5.0


def corrected_bp_rp_excess_factor(
    bp_rp: float | None,
    excess_factor: float | None,
) -> float | None:
    """Return Gaia EDR3/DR3 C* when the published colour fit is valid."""
    if (
        bp_rp is None
        or excess_factor is None
        or not math.isfinite(bp_rp)
        or not math.isfinite(excess_factor)
        or not -1.0 <= bp_rp <= 7.0
    ):
        return None
    if bp_rp < 0.5:
        expected = 1.154360 + 0.033772 * bp_rp + 0.032277 * bp_rp**2
    elif bp_rp < 4.0:
        expected = (
            1.162004
            + 0.011464 * bp_rp
            + 0.049255 * bp_rp**2
            - 0.005879 * bp_rp**3
        )
    else:
        expected = 1.057572 + 0.140537 * bp_rp
    return excess_factor - expected


def corrected_bp_rp_excess_sigma(g_magnitude: float | None) -> float | None:
    """Return the fitted one-sigma C* scatter from Riello et al. (2021)."""
    if g_magnitude is None or not math.isfinite(g_magnitude) or g_magnitude <= 0:
        return None
    return 0.0059898 + 8.817481e-12 * g_magnitude**7.618399


class GaiaDr3Adapter:
    """Retrieve native Gaia DR3 photometry for an established Gaia source."""

    # Catalog identity and source-ID-based query policy.
    name = _PROVIDER.key
    display_name = _PROVIDER.display_name
    release = _PROVIDER.catalog
    query_epoch = _PROVIDER.query_epoch
    timeout_seconds = 30.0
    query_many_workers = 4
    bibcode = _PROVIDER.bibliography
    # Native photometric bands and their flux/quality support columns.
    bands = (
        ("GAIA.G", "Gmag", "e_Gmag", "FG", "e_FG", "o_Gmag", None, None),
        (
            "GAIA.BP", "BPmag", "e_BPmag", "FBP", "e_FBP", "o_BPmag",
            "NBPcont", "NBPblend",
        ),
        (
            "GAIA.RP", "RPmag", "e_RPmag", "FRP", "e_FRP", "o_RPmag",
            "NRPcont", "NRPblend",
        ),
    )
    band_wavelengths_micron = _PROVIDER.bands
    # Provider columns exposed directly to match review.
    review_fields = (
        ReviewField(
            "single_star_probability", "single-star probability",
            ("PSS", "classprob_dsc_combmod_star"),
        ),
    )
    position_uncertainty = PositionUncertainty(
        major_columns=("e_RA_ICRS", "ra_error"),
        minor_columns=("e_DE_ICRS", "dec_error"),
        scale_to_arcsec=0.001,
        kind="coordinate_errors",
    )

    @staticmethod
    def display_source_id(source_id: str) -> str:
        value = " ".join(str(source_id).strip().split())
        matched = _GAIA_DR3_IDENTIFIER.match(value)
        return f"Gaia DR3 {matched.group(1) if matched else value}"

    @staticmethod
    def source_id_matches_identifiers(
        source_id: str,
        identifiers: tuple[str, ...],
    ) -> bool:
        return any(
            matched is not None and matched.group(1) == str(source_id).strip()
            for matched in (_GAIA_DR3_IDENTIFIER.match(value.strip()) for value in identifiers)
        )

    def create_client(self, server: str | None = None):
        return configured_vizier_client(
            Vizier,
            server=server,
            columns=["**"],
            row_limit=1,
        )

    @staticmethod
    def source_id(context: CatalogQueryContext) -> str | None:
        for identifier in context.identifiers:
            matched = _GAIA_DR3_IDENTIFIER.match(identifier.strip())
            if matched:
                return matched.group(1)
        if (
            context.astrometry.source == "gaia_dr3"
            and context.astrometry.source_id
            and str(context.astrometry.source_id).isdigit()
        ):
            return str(context.astrometry.source_id)
        return None

    def query(self, context: CatalogQueryContext) -> list[CatalogCandidate]:
        # Single-source VizieR lookup. Identity has already selected the Gaia
        # source; this adapter does not perform another positional association.
        source_id = self.source_id(context)
        if source_id is None:
            return []
        try:
            return self._query_vizier(source_id)
        except ProviderError as vizier_error:
            try:
                return self._query_esa(source_id)
            except ProviderError as esa_error:
                raise ProviderError(
                    f"Gaia DR3 services failed; {vizier_error}; {esa_error}",
                    transient=True,
                ) from esa_error

    def _query_vizier(self, source_id: str) -> list[CatalogCandidate]:
        try:
            tables = query_vizier_mirrors(
                self.create_client,
                lambda client: self._query_constraints(client, source_id),
            )
        except VizierMirrorError as error:
            raise ProviderError(
                f"{self.display_name} VizieR query failed: {error}",
                transient=True,
            ) from error
        if not tables:
            return []
        candidates = [
            self._with_provenance(
                self.parse_row(row), service="VizieR", table_id=self.release,
            )
            for row in tables[0]
        ]
        return [
            candidate for candidate in candidates
            if candidate.source_id == source_id
        ]

    def _query_constraints(self, client, source_id: str):
        client.TIMEOUT = self.timeout_seconds
        return client.query_constraints(catalog=self.release, Source=source_id)

    def _query_esa(self, source_id: str) -> list[CatalogCandidate]:
        columns = (
            "source_id,ra,dec,ra_error,dec_error,"
            "phot_g_mean_mag,phot_g_mean_flux,phot_g_mean_flux_error,"
            "phot_g_n_obs,phot_bp_mean_mag,phot_bp_mean_flux,"
            "phot_bp_mean_flux_error,phot_bp_n_obs,"
            "phot_bp_n_contaminated_transits,phot_bp_n_blended_transits,"
            "phot_rp_mean_mag,phot_rp_mean_flux,phot_rp_mean_flux_error,"
            "phot_rp_n_obs,phot_rp_n_contaminated_transits,"
            "phot_rp_n_blended_transits,bp_rp,phot_bp_rp_excess_factor,"
            "classprob_dsc_combmod_star"
        )
        query = (
            f"SELECT {columns} FROM gaiadr3.gaia_source "
            f"WHERE source_id={source_id}"
        )
        url = os.environ.get(GAIA_TAP_URL_ENV, DEFAULT_GAIA_TAP_URL)
        try:
            response = requests.get(
                url,
                params={
                    "REQUEST": "doQuery",
                    "LANG": "ADQL",
                    "FORMAT": "votable",
                    "QUERY": query,
                },
                timeout=(self.timeout_seconds, self.timeout_seconds),
            )
            response.raise_for_status()
            table = parse_single_table(BytesIO(response.content)).to_table()
        except Exception as error:
            raise ProviderError(
                f"Gaia DR3 ESA TAP query failed: {error}", transient=True
            ) from error
        candidates = [
            self._with_provenance(
                self.parse_row(self._esa_row(row)),
                service="Gaia archive",
                table_id="gaiadr3.gaia_source",
            )
            for row in table
        ]
        return [
            candidate for candidate in candidates
            if candidate.source_id == source_id
        ]

    @staticmethod
    def _esa_row(row) -> dict[str, object]:
        value = row_payload(row)

        def magnitude_error(flux_name: str, error_name: str) -> float | None:
            flux = row_float(value, flux_name)
            error = row_float(value, error_name)
            if flux is None or error is None or flux <= 0:
                return None
            return 2.5 / math.log(10.0) * error / flux

        aliases = {
            "Source": row_text(value, "source_id"),
            "RA_ICRS": row_float(value, "ra"),
            "DE_ICRS": row_float(value, "dec"),
            "e_RA_ICRS": row_float(value, "ra_error"),
            "e_DE_ICRS": row_float(value, "dec_error"),
            "Gmag": row_float(value, "phot_g_mean_mag"),
            "e_Gmag": magnitude_error(
                "phot_g_mean_flux", "phot_g_mean_flux_error"
            ),
            "FG": row_float(value, "phot_g_mean_flux"),
            "e_FG": row_float(value, "phot_g_mean_flux_error"),
            "o_Gmag": row_float(value, "phot_g_n_obs"),
            "BPmag": row_float(value, "phot_bp_mean_mag"),
            "e_BPmag": magnitude_error(
                "phot_bp_mean_flux", "phot_bp_mean_flux_error"
            ),
            "FBP": row_float(value, "phot_bp_mean_flux"),
            "e_FBP": row_float(value, "phot_bp_mean_flux_error"),
            "o_BPmag": row_float(value, "phot_bp_n_obs"),
            "NBPcont": row_float(value, "phot_bp_n_contaminated_transits"),
            "NBPblend": row_float(value, "phot_bp_n_blended_transits"),
            "RPmag": row_float(value, "phot_rp_mean_mag"),
            "e_RPmag": magnitude_error(
                "phot_rp_mean_flux", "phot_rp_mean_flux_error"
            ),
            "FRP": row_float(value, "phot_rp_mean_flux"),
            "e_FRP": row_float(value, "phot_rp_mean_flux_error"),
            "o_RPmag": row_float(value, "phot_rp_n_obs"),
            "NRPcont": row_float(value, "phot_rp_n_contaminated_transits"),
            "NRPblend": row_float(value, "phot_rp_n_blended_transits"),
            "BP-RP": row_float(value, "bp_rp"),
            "E(BP/RP)": row_float(value, "phot_bp_rp_excess_factor"),
            "PSS": row_float(value, "classprob_dsc_combmod_star"),
        }
        value.update({key: item for key, item in aliases.items() if item is not None})
        return value

    def query_many(
        self, contexts: tuple[CatalogQueryContext, ...]
    ) -> dict[int, list[CatalogCandidate]]:
        result = {context.target_id: [] for context in contexts}
        selected = tuple(
            context for context in contexts if self.source_id(context) is not None
        )
        if not selected:
            return result
        # Use the same bounded VizieR source-ID lookup as the single-target path.
        # Astroquery's asynchronous Gaia TAP jobs do not honour the adapter's
        # HTTP timeout while polling and can otherwise strand a whole batch.
        max_workers = max(1, min(self.query_many_workers, len(selected)))
        with ThreadPoolExecutor(max_workers=max_workers) as executor:
            futures = {
                executor.submit(self.query, context): context
                for context in selected
            }
            for future in as_completed(futures):
                context = futures[future]
                try:
                    result[context.target_id] = future.result()
                except ProviderError:
                    raise
                except Exception as error:
                    raise ProviderError(
                        f"{self.display_name} VizieR query_many failed for "
                        f"{context.sdbid}: {error}",
                        transient=True,
                    ) from error
        return result

    @classmethod
    def _with_provenance(
        cls,
        candidate: CatalogCandidate,
        *,
        service: str,
        table_id: str,
    ) -> CatalogCandidate:
        provenance = (CatalogProvenance(
            service=service,
            catalog_id=cls.release,
            table_id=table_id,
            identifier_column="Source",
            identifier_value=candidate.source_id,
            access_url=vizier_entry_url(
                cls.release, "Source", candidate.source_id
            ),
            readme_url=vizier_readme_url(cls.release.rsplit("/", 1)[0]),
        ),)
        payload = with_payload_provenance(candidate.payload, provenance)
        return CatalogCandidate(
            source_id=candidate.source_id,
            ra_deg=candidate.ra_deg,
            dec_deg=candidate.dec_deg,
            epoch=candidate.epoch,
            payload=payload,
            measurements=candidate.measurements,
            attributes=candidate.attributes,
            detection_key=candidate.detection_key,
            provenance=provenance,
        )

    @classmethod
    def parse_row(cls, row) -> CatalogCandidate:
        # Stable source identity and Gaia DR3 epoch-2016 position.
        source_id = row_text(row, "Source", "source_id")
        ra = row_float(row, "RA_ICRS", "RAdeg", "ra")
        dec = row_float(row, "DE_ICRS", "DEdeg", "dec")
        if not source_id or ra is None or dec is None:
            raise ProviderError(
                f"{cls.display_name} response omitted identifier or coordinates"
            )

        # Native magnitudes plus provider flux/observation/blend diagnostics.
        g_magnitude = row_float(row, "Gmag")
        bp_magnitude = row_float(row, "BPmag")
        rp_magnitude = row_float(row, "RPmag")
        bp_rp = row_float(row, "BP-RP", "bp_rp")
        if bp_rp is None and bp_magnitude is not None and rp_magnitude is not None:
            bp_rp = bp_magnitude - rp_magnitude
        excess = row_float(row, "E(BP/RP)", "bp_rp_excess_factor")
        corrected_excess = corrected_bp_rp_excess_factor(bp_rp, excess)
        corrected_excess_sigma = corrected_bp_rp_excess_sigma(g_magnitude)
        bp_rp_excluded = bool(
            g_magnitude is not None
            and g_magnitude > 4.0
            and corrected_excess is not None
            and corrected_excess_sigma is not None
            and abs(corrected_excess)
            >= _BP_RP_EXCESS_NSIGMA * corrected_excess_sigma
        )
        measurements = []
        for (
            band,
            magnitude_column,
            error_column,
            flux_column,
            flux_error_column,
            observations_column,
            contamination_column,
            blend_column,
        ) in cls.bands:
            magnitude = row_float(row, magnitude_column)
            if magnitude is None:
                continue
            flux = row_float(row, flux_column)
            flux_error = row_float(row, flux_error_column)
            observations = row_float(row, observations_column)
            contaminated = (
                row_float(row, contamination_column) if contamination_column else None
            )
            blended = row_float(row, blend_column) if blend_column else None
            note_parts = []
            if flux is not None:
                note_parts.append(f"flux:{flux:.8g} e-/s")
            if flux_error is not None:
                note_parts.append(f"e_flux:{flux_error:.8g} e-/s")
            quality_parts = []
            if observations is not None:
                quality_parts.append(f"n_obs={int(observations)}")
            if contaminated is not None:
                quality_parts.append(f"n_cont={int(contaminated)}")
            if blended is not None:
                quality_parts.append(f"n_blend={int(blended)}")
            provider_flagged = bool((contaminated or 0) > 0 or (blended or 0) > 0)
            bp_rp_band = band in {"GAIA.BP", "GAIA.RP"}
            excess_note = []
            if excess is not None:
                excess_note.append(f"BP/RP excess:{excess:.6g}")
            if corrected_excess is not None:
                excess_note.append(f"C*:{corrected_excess:.6g}")
            if corrected_excess_sigma is not None:
                excess_note.append(f"sigma_C*:{corrected_excess_sigma:.6g}")
            measurements.append(
                MeasurementValue(
                    band=band,
                    value=magnitude,
                    error=row_float(row, error_column) or 0.0,
                    systematic_error=0.01,
                    unit="mag",
                    bibcode=cls.bibcode,
                    quality=";".join(quality_parts) or None,
                    note1="; ".join(note_parts),
                    note2="; ".join(excess_note),
                    excluded=bp_rp_excluded and bp_rp_band,
                    exclusion_reason=(
                        "Gaia DR3 corrected BP/RP flux excess is at least "
                        f"{_BP_RP_EXCESS_NSIGMA:g} sigma"
                        if bp_rp_excluded and bp_rp_band else None
                    ),
                    blend_state="blended" if provider_flagged else "clear",
                    blend_reason="provider_flagged" if provider_flagged else None,
                )
            )
        # Preserve the complete provider row and normalized review metadata.
        payload = add_review_metadata(
            row_payload(row),
            fields=cls.review_fields,
            position_uncertainty=cls.position_uncertainty,
        )
        return CatalogCandidate(
            source_id=source_id,
            ra_deg=ra,
            dec_deg=dec,
            epoch=2016.0,
            payload=payload,
            measurements=tuple(measurements),
        )

    def score_candidate(
        self,
        context: CatalogQueryContext,
        candidate: CatalogCandidate,
        separation_arcsec: float,
    ) -> float:
        return 1.0 if candidate.source_id == self.source_id(context) else 0.0

    @staticmethod
    def normalize(candidate: CatalogCandidate) -> tuple[MeasurementValue, ...]:
        return candidate.measurements
