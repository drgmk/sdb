import re
from types import SimpleNamespace

import pytest
from requests import Session

from sdb_identity.live_providers import AstroquerySimbad
from sdb_identity.simbad_transport import SimbadQueryOverflow, SimbadTapTransport


class LimitedTap:
    """Return TAP status separately from the rows, as PyVO does."""

    def __init__(self, row_limit):
        self._session = Session()
        self.row_limit = row_limit
        self.calls = []

    def run_sync(self, query, *, maxrec):
        if "WHERE i.id IN" in query:
            names = tuple(re.findall(r"'([^']*)'", query))
            self.calls.append(("names", names))
            rows = []
            for name in names:
                if name.startswith("HD "):
                    oid = int(name[3:])
                    rows.append(dict(
                        input_id=name, main_id=name, ra=10.0 + oid,
                        dec=-20.0, oid=oid,
                    ))
        elif "WHERE oidref IN" in query:
            oids = tuple(map(int, re.findall(r"\d+", query)))
            self.calls.append(("aliases", oids))
            rows = [
                {"oidref": oid, "id": alias}
                for oid in oids for alias in (f"HD {oid}", f"HIP {oid}")
            ]
        else:
            raise AssertionError(query)

        limit = min(maxrec, self.row_limit)
        overflow = len(rows) > limit

        def to_table():
            assert not overflow, "The incomplete table must not be consumed"
            return rows

        return SimpleNamespace(
            status=("OVERFLOW" if overflow else "OK", None), to_table=to_table,
        )


def provider_with_limit(row_limit):
    tap = LimitedTap(row_limit)
    client = SimpleNamespace(_session=Session(), tap=tap)
    provider = AstroquerySimbad(transport=SimbadTapTransport(client=client))
    return provider, tap


def test_simbad_bounds_both_bulk_queries():
    provider, tap = provider_with_limit(10_000)
    provider.bulk_chunk_size = 2

    result = provider.resolve_many(("HD 1", "HD 2", "HD 3", "Missing", "HD 2"))

    assert tap.calls == [
        ("names", ("HD 1", "HD 2")),
        ("names", ("HD 3", "Missing")),
        ("aliases", (1, 2)),
        ("aliases", (3,)),
    ]
    assert result["HD 3"].identifiers == ("HD 3", "HIP 3")
    assert result["Missing"] is None


def test_simbad_splits_overflowing_name_and_alias_queries():
    provider, tap = provider_with_limit(2)

    result = provider.resolve_many(("HD 1", "HD 2", "HD 3", "Missing"))

    assert tap.calls == [
        ("names", ("HD 1", "HD 2", "HD 3", "Missing")),
        ("names", ("HD 1", "HD 2")),
        ("names", ("HD 3", "Missing")),
        ("aliases", (1, 2, 3)),
        ("aliases", (1,)),
        ("aliases", (2, 3)),
        ("aliases", (2,)),
        ("aliases", (3,)),
    ]
    for oid in (1, 2, 3):
        assert result[f"HD {oid}"].identifiers == (f"HD {oid}", f"HIP {oid}")
    assert result["Missing"] is None


def test_simbad_overflow_for_single_object_is_retryable():
    provider, tap = provider_with_limit(1)

    with pytest.raises(SimbadQueryOverflow, match="bulk identifier query") as error:
        provider.resolve_many(("HD 1",))

    assert error.value.transient
    assert tap.calls == [("names", ("HD 1",)), ("aliases", (1,))]
