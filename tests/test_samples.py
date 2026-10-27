from __future__ import annotations

import json

import pytest
from sqlalchemy import func, select, text

from sdb_identity.cli import main
from sdb_identity.access import UserService
from sdb_identity.database import make_session_factory
from sdb_identity.dirty import pending_export_targets
from sdb_identity.models.samples import SampleMembershipAction
from sdb_identity.samples.service import SampleService
from sdb_identity.samples.acquisition import SampleAcquisitionService
from sdb_identity.service import AddRequest, IdentityService
from sdb_identity.target_import import TargetImportItem, TargetImportResult


def _targets(session_factory):
    service = IdentityService(session_factory)
    return (
        service.add(AddRequest(ra_deg=10, dec_deg=-20)),
        service.add(AddRequest(ra_deg=30, dec_deg=-40)),
    )


def test_samples_group_targets_many_to_many_with_metadata(session_factory):
    first, second = _targets(session_factory)
    samples = SampleService(session_factory)
    samples.create("nearby", sample_date="2026-07-06", note="Initial sample")
    samples.create("follow-up")

    samples.add("nearby", first.sdbid, actor="grant", reason="sample definition")
    samples.add("nearby", second.sdbid, actor="grant", reason="sample definition")
    samples.add("follow-up", first.sdbid, actor="grant", reason="observe again")

    summaries = {value.name: value for value in samples.list()}
    assert summaries["nearby"].member_count == 2
    assert summaries["nearby"].sample_date.isoformat() == "2026-07-06"
    assert summaries["nearby"].note == "Initial sample"
    assert [target.id for target in samples.members("follow-up")] == [first.target_id]


def test_sample_owner_visibility_and_explicit_grants(session_factory):
    users = UserService(session_factory)
    users.add("owner@example.com")
    users.add("reader@example.com")
    samples = SampleService(session_factory)

    sample = samples.create(
        "private-list",
        owner_username="owner@example.com",
        visibility="private",
    )
    assert sample.owner_username == "owner@example.com"
    assert sample.visibility == "private"

    grant = samples.grant("private-list", "reader@example.com")
    assert grant.username == "reader@example.com"
    assert samples.grants("private-list") == ["reader@example.com"]

    samples.revoke("private-list", "reader@example.com")
    assert samples.grants("private-list") == []

    changed = samples.set_access(
        "private-list",
        owner_username="owner@example.com",
        visibility="public",
    )
    assert changed.visibility == "public"


def test_sample_owner_must_be_an_enabled_registered_user(session_factory):
    users = UserService(session_factory)
    users.add("disabled@example.com")
    users.set_disabled("disabled@example.com", True)
    samples = SampleService(session_factory)

    with pytest.raises(KeyError, match="user not found"):
        samples.create("missing-owner", owner_username="missing@example.com")
    with pytest.raises(ValueError, match="user is disabled"):
        samples.create("disabled-owner", owner_username="disabled@example.com")


def test_sample_acquisition_creates_owned_sample_and_adds_successes(
    session_factory,
):
    target, _ = _targets(session_factory)
    UserService(session_factory).add("alice@example.com")

    class FakeImporter:
        def import_many(self, names, *, providers, command):
            assert tuple(names) == ("HD 123", "missing")
            assert tuple(providers) == ("simbad", "2mass")
            return TargetImportResult(
                requested_count=2,
                succeeded_count=1,
                created_count=0,
                existing_count=1,
                failed_count=1,
                providers=("simbad", "2mass"),
                items=(
                    TargetImportItem(
                        requested_name="HD 123",
                        status="existing",
                        target_id=target.target_id,
                        sdbid=target.sdbid,
                    ),
                    TargetImportItem(
                        requested_name="missing",
                        status="failed",
                        error="not found",
                    ),
                ),
                update_summary=None,
                hierarchy_matches=(),
            )

    result = SampleAcquisitionService(
        session_factory, FakeImporter(),
    ).acquire(
        "alice-list",
        ("HD 123", "missing"),
        owner_username="alice@example.com",
        providers=("simbad", "2mass"),
        actor="alice@example.com",
    )

    assert result.created_sample is True
    assert result.added_members == 1
    assert result.failed_count == 1
    summary = {value.name: value for value in SampleService(session_factory).list()}
    assert summary["alice-list"].owner_username == "alice@example.com"
    assert [value.sdbid for value in SampleService(session_factory).members(
        "alice-list"
    )] == [target.sdbid]


def test_membership_removal_and_readdition_preserve_history(session_factory):
    first, _ = _targets(session_factory)
    samples = SampleService(session_factory)
    samples.create("variable")
    samples.add("variable", first.target_id, actor="grant", reason="selected")
    samples.remove("variable", first.target_id, actor="grant", reason="selection revised")
    assert samples.members("variable") == []
    samples.add("variable", first.target_id, actor="grant", reason="selection restored")

    with session_factory() as session:
        actions = list(session.scalars(select(SampleMembershipAction.action)))
        current = session.execute(text(
            "SELECT sdbid FROM current_sample_memberships WHERE sample_name='variable'"
        )).scalar_one()
    assert actions == ["add", "remove", "add"]
    assert current == first.sdbid


def test_sample_import_is_atomic_when_a_target_is_missing(
    session_factory, tmp_path,
):
    first, _ = _targets(session_factory)
    samples = SampleService(session_factory)
    samples.create("imported")
    path = tmp_path / "members.csv"
    path.write_text(f"sdbid\n{first.sdbid}\nnot-a-target\n", encoding="utf-8")

    with pytest.raises(KeyError, match="target not found"):
        samples.import_members(
            "imported", path, actor="grant", reason="project list",
        )

    with session_factory() as session:
        assert session.scalar(select(func.count(SampleMembershipAction.id))) == 0


def test_sample_cli_create_add_and_list_members(db_path, capsys):
    target = IdentityService(make_session_factory(db_path)).add(
        AddRequest(ra_deg=10, dec_deg=-20)
    )

    assert main([
        "--database", str(db_path), "sample", "create", "survey",
        "--date", "2026-07-06", "--note", "Working selection",
    ]) == 0
    capsys.readouterr()
    assert main([
        "--database", str(db_path), "sample", "add", "survey", target.sdbid,
        "--actor", "grant", "--reason", "selected",
    ]) == 0
    capsys.readouterr()
    assert main([
        "--database", str(db_path), "sample", "members", "survey",
    ]) == 0
    member = json.loads(capsys.readouterr().out)
    assert member == {"sdbid": target.sdbid, "target_id": target.target_id}


def test_dirty_targets_can_be_limited_to_current_sample_members(session_factory):
    first, second = _targets(session_factory)
    samples = SampleService(session_factory)
    samples.create("selected")
    samples.add("selected", first.target_id, actor="grant", reason="selected")

    assert [value[0].id for value in pending_export_targets(
        session_factory, sample="selected",
    )] == [first.target_id]

    samples.remove("selected", first.target_id, actor="grant", reason="removed")
    samples.add("selected", second.target_id, actor="grant", reason="replacement")
    assert [value[0].id for value in pending_export_targets(
        session_factory, sample="selected",
    )] == [second.target_id]


def test_export_sample_selection_limits_acknowledgement(db_path, tmp_path, capsys):
    sessions = make_session_factory(db_path)
    first, second = _targets(sessions)
    samples = SampleService(sessions)
    samples.create("selected")
    samples.add("selected", first.target_id, actor="grant", reason="selected")

    assert main([
        "--database", str(db_path), "export", "--sample", "selected",
        "--output-dir", str(tmp_path / "exports"), "--workers", "1",
    ]) == 0
    output = json.loads(capsys.readouterr().out)
    assert (output["exported"], output["failed"], output["package_count"]) == (
        1, 0, 1,
    )
    assert (
        tmp_path / "exports" / first.sdbid / f"{first.sdbid}-rawphot.txt"
    ).is_file()
    assert [value[0].id for value in pending_export_targets(sessions)] == [
        second.target_id,
    ]
