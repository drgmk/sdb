from types import SimpleNamespace

import sdb_identity.review.sky_cache as sky_cache


def test_review_sky_cache_reuses_and_targetedly_invalidates(
    session_factory, monkeypatch,
):
    builds = []
    view = SimpleNamespace(
        sdbid="sdb-a",
        system_context={"nearby_sdb_targets": [{"sdbid": "sdb-b"}]},
        points=(),
    )

    def build(*args, **kwargs):
        builds.append((args, kwargs))
        return view

    monkeypatch.setattr(sky_cache, "build_review_sky_view", build)
    monkeypatch.setattr(
        sky_cache,
        "render_review_sky_html",
        lambda *args, **kwargs: f"document {len(builds)}",
    )
    cache = sky_cache.ReviewSkyCache(session_factory, asset_root=None)

    assert cache.render(
        "sdb-a", radius_arcsec=None, base_path="/review",
    ) == "document 1"
    assert cache.render(
        "sdb-a", radius_arcsec=None, base_path="/review",
    ) == "document 1"
    assert len(builds) == 1

    cache.invalidate_related(("sdb-unrelated",))
    cache.render("sdb-a", radius_arcsec=None, base_path="/review")
    assert len(builds) == 1

    cache.invalidate_related(("sdb-b",))
    assert cache.render(
        "sdb-a", radius_arcsec=None, base_path="/review",
    ) == "document 2"
    assert len(builds) == 2
