from sdb_identity.service import AddRequest, IdentityService
from sdb_identity.spatial import target_position_candidates


def test_target_position_candidates_handles_ra_wraparound(session_factory):
    identity = IdentityService(session_factory)
    west = identity.add(AddRequest(ra_deg=359.9999, dec_deg=-20.0))
    east = identity.add(AddRequest(ra_deg=0.0001, dec_deg=-20.0))
    identity.add(AddRequest(ra_deg=1.0, dec_deg=-20.0))

    with session_factory() as session:
        rows = target_position_candidates(
            session,
            ra_deg=0.0,
            dec_deg=-20.0,
            radius_arcsec=2.0,
        )

    assert {row.sdbid for row in rows} == {west.sdbid, east.sdbid}


def test_target_spatial_query_uses_bounding_index(session_factory):
    IdentityService(session_factory).add(
        AddRequest(ra_deg=10.0, dec_deg=-20.0)
    )
    with session_factory() as session:
        plan = " ".join(
            str(value)
            for row in session.connection().exec_driver_sql(
                "EXPLAIN QUERY PLAN SELECT * FROM targets "
                "WHERE dec2000_deg BETWEEN -20.1 AND -19.9 "
                "AND ra2000_deg BETWEEN 9.9 AND 10.1"
            )
            for value in row
        )

    assert "ix_targets_dec_ra" in plan
