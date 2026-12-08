from __future__ import annotations

import json

import pytest
from sqlalchemy import func, select, text

from sdb_identity.cli import main
from sdb_identity.access import UserService
from sdb_identity.database import make_session_factory
from sdb_identity.dirty import pending_export_targets
from sdb_identity.models.samples import (
    SampleDeletion,
    SampleGrant,
    SampleMembershipAction,
)
from sdb_identity.samples.service import SampleService
from sdb_identity.samples.acquisition import SampleAcquisitionService
from sdb_identity.samples.checks import SampleTargetCheckService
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

    with pytest.raises(ValueError, match="already the owner"):
        samples.grant("private-list", "owner@example.com")

    samples.revoke("private-list", "reader@example.com")
    assert samples.grants("private-list") == []

    changed = samples.set_access(
        "private-list",
        owner_username="owner@example.com",
        visibility="public",
    )
    assert changed.visibility == "public"


def test_sample_delete_removes_dependencies_and_retains_audit(session_factory):
    first, second = _targets(session_factory)
    users = UserService(session_factory)
    users.add("owner@example.com")
    users.add("reader@example.com")
    samples = SampleService(session_factory)
    sample = samples.create(
        "temporary",
        sample_date="2026-10-28",
        note="Failed import",
        owner_username="owner@example.com",
    )
    samples.grant("temporary", "reader@example.com")
    samples.add("temporary", first.sdbid, actor="owner", reason="selected")
    samples.add("temporary", second.sdbid, actor="owner", reason="selected")
    samples.remove(
        "temporary", second.sdbid, actor="owner", reason="not required"
    )

    result = samples.delete(
        "temporary", actor="owner@example.com", reason="Remove failed sample"
    )

    assert result.sample_id == sample.id
    assert result.member_count == 1
    assert result.membership_action_count == 3
    assert result.grant_count == 1
    assert samples.list() == []
    with session_factory() as session:
        audit = session.get(SampleDeletion, result.deletion_id)
        assert audit.name == "temporary"
        assert audit.sample_date.isoformat() == "2026-10-28"
        assert audit.note == "Failed import"
        assert audit.owner_username == "owner@example.com"
        assert audit.actor == "owner@example.com"
        assert audit.reason == "Remove failed sample"
        assert session.scalar(select(func.count(SampleGrant.sample_id))) == 0
        assert session.scalar(
            select(func.count(SampleMembershipAction.id))
        ) == 0


def test_sample_delete_uses_suggested_reason(session_factory):
    samples = SampleService(session_factory)
    samples.create("empty")

    result = samples.delete("empty", actor="grant")

    assert result.reason == "Deleted sample empty"


def test_sample_delete_if_empty_preserves_nonempty_then_deletes_empty(
    session_factory,
):
    target, _ = _targets(session_factory)
    samples = SampleService(session_factory)
    samples.create("temporary")
    samples.add("temporary", target.sdbid, actor="grant", reason="selected")

    retained = samples.delete_if_empty("temporary", actor="grant")

    assert retained.deleted is False
    assert retained.member_count == 1
    assert retained.deletion is None
    assert [value.name for value in samples.list()] == ["temporary"]

    samples.remove("temporary", target.sdbid, actor="grant", reason="done")
    removed = samples.delete_if_empty("temporary", actor="grant")

    assert removed.deleted is True
    assert removed.member_count == 0
    assert removed.deletion is not None
    assert removed.deletion.reason == "Deleted empty sample temporary"
    assert removed.deletion.membership_action_count == 2
    assert samples.list() == []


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


def test_sample_target_check_finds_decorated_simbad_name_locally(
    session_factory,
):
    with session_factory.begin() as session:
        from sdb_identity.identifiers import normalize_identifier
        from sdb_identity.models.identity import ExternalIdentifier, Target

        target = Target(
            sdbid="sdbid-v3-49-cet", ra2000_deg=10.0, dec2000_deg=-20.0,
        )
        session.add(target)
        session.flush()
        session.add(ExternalIdentifier(
            target_id=target.id, value="* 49 Cet",
            normalized_value=normalize_identifier("* 49 Cet"),
            source="simbad",
        ))

    result = SampleTargetCheckService(session_factory).check(
        ("49 Cet", "New Star")
    )

    assert result.existing_count == 1
    assert result.new_count == 1
    assert result.ambiguous_count == 0
    assert result.items[0].matches[0].main_id == "* 49 Cet"


def test_sample_acquisition_does_not_leave_new_empty_sample(session_factory):
    UserService(session_factory).add("alice@example.com")

    class FailedImporter:
        def import_many(self, names, *, providers, command):
            return TargetImportResult(
                requested_count=1,
                succeeded_count=0,
                created_count=0,
                existing_count=0,
                failed_count=1,
                providers=tuple(providers),
                items=(TargetImportItem(
                    requested_name="Unknown", status="failed",
                    error="SIMBAD unavailable",
                ),),
                update_summary=None,
                hierarchy_matches=(),
            )

    result = SampleAcquisitionService(
        session_factory, FailedImporter(),
    ).acquire(
        "empty-list", ("Unknown",), owner_username="alice@example.com",
        providers=("simbad",), actor="alice@example.com",
    )

    assert result.created_sample is False
    assert "empty-list" not in {
        value.name for value in SampleService(session_factory).list()
    }


def test_sample_acquisition_commits_members_before_provider_follow_up(
    session_factory,
):
    target, _ = _targets(session_factory)
    UserService(session_factory).add("alice@example.com")

    class InterruptedImporter:
        def identify_many(self, names, *, command):
            return TargetImportResult(
                requested_count=1,
                succeeded_count=1,
                created_count=0,
                existing_count=1,
                failed_count=0,
                providers=(),
                items=(TargetImportItem(
                    requested_name="HD 123", status="existing",
                    target_id=target.target_id, sdbid=target.sdbid,
                ),),
                update_summary=None,
                hierarchy_matches=(),
            )

        def follow_up_many(self, identified, *, providers):
            members = SampleService(session_factory).members("durable-list")
            assert [value.sdbid for value in members] == [target.sdbid]
            raise TimeoutError("provider refresh interrupted")

    with pytest.raises(TimeoutError, match="provider refresh interrupted"):
        SampleAcquisitionService(
            session_factory, InterruptedImporter(),
        ).acquire(
            "durable-list", ("HD 123",),
            owner_username="alice@example.com",
            providers=("simbad", "2mass"),
            actor="alice@example.com",
        )

    summary = {value.name: value for value in SampleService(session_factory).list()}
    assert summary["durable-list"].member_count == 1


def test_sample_acquisition_requires_owner_only_for_new_sample(
    session_factory,
):
    target, _ = _targets(session_factory)

    class ExistingImporter:
        def import_many(self, names, *, providers, command):
            return TargetImportResult(
                requested_count=1,
                succeeded_count=1,
                created_count=0,
                existing_count=1,
                failed_count=0,
                providers=tuple(providers),
                items=(TargetImportItem(
                    requested_name="HD 123", status="existing",
                    target_id=target.target_id, sdbid=target.sdbid,
                ),),
                update_summary=None,
                hierarchy_matches=(),
            )

    service = SampleAcquisitionService(session_factory, ExistingImporter())
    with pytest.raises(ValueError, match="owner is required"):
        service.acquire(
            "new-ownerless", ("HD 123",), owner_username=None,
            providers=("simbad",), actor="admin",
        )

    SampleService(session_factory).create("legacy-ownerless")
    result = service.acquire(
        "legacy-ownerless", ("HD 123",), owner_username=None,
        providers=("simbad",), actor="admin",
    )
    assert result.added_members == 1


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
    sessions = make_session_factory(db_path)
    UserService(sessions).add("grant")
    target = IdentityService(sessions).add(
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


def test_sample_cli_delete_requires_confirmation_and_reports_counts(
    db_path, capsys,
):
    sessions = make_session_factory(db_path)
    UserService(sessions).add("grant")
    target = IdentityService(sessions).add(AddRequest(ra_deg=10, dec_deg=-20))
    samples = SampleService(sessions)
    samples.create("discard")
    samples.add("discard", target.sdbid, actor="grant", reason="selected")

    assert main([
        "--database", str(db_path), "sample", "delete", "discard",
        "--actor", "grant",
    ]) == 2
    assert "requires --yes" in capsys.readouterr().err
    assert [value.name for value in samples.list()] == ["discard"]

    assert main([
        "--database", str(db_path), "sample", "delete", "discard",
        "--actor", "grant", "--reason", "No longer needed", "--yes",
    ]) == 0
    result = json.loads(capsys.readouterr().out)
    assert result["name"] == "discard"
    assert result["member_count"] == 1
    assert result["membership_action_count"] == 1
    assert result["grant_count"] == 0
    assert result["reason"] == "No longer needed"
    assert samples.list() == []


def test_sample_cli_delete_if_empty_reports_retained_and_deleted(
    db_path, capsys,
):
    sessions = make_session_factory(db_path)
    UserService(sessions).add("grant")
    target = IdentityService(sessions).add(AddRequest(ra_deg=10, dec_deg=-20))
    samples = SampleService(sessions)
    samples.create("working")
    samples.add("working", target.sdbid, actor="grant", reason="selected")

    assert main([
        "--database", str(db_path), "sample", "delete-if-empty", "working",
        "--actor", "grant",
    ]) == 0
    retained = json.loads(capsys.readouterr().out)
    assert retained == {
        "deleted": False, "deletion": None,
        "member_count": 1, "name": "working",
    }

    samples.remove("working", target.sdbid, actor="grant", reason="done")
    assert main([
        "--database", str(db_path), "sample", "delete-if-empty", "working",
        "--actor", "grant",
    ]) == 0
    removed = json.loads(capsys.readouterr().out)
    assert removed["deleted"] is True
    assert removed["deletion"]["name"] == "working"
    assert samples.list() == []


def test_sample_cli_check_is_local_and_reports_existing_and_new(
    db_path, tmp_path, capsys,
):
    target = IdentityService(make_session_factory(db_path)).add(
        AddRequest(ra_deg=10, dec_deg=-20)
    )
    path = tmp_path / "targets.txt"
    path.write_text(f"{target.sdbid}\nNew Star\n", encoding="utf-8")

    assert main([
        "--database", str(db_path), "--compact-json",
        "sample", "check", str(path),
    ]) == 0
    result = json.loads(capsys.readouterr().out)

    assert result["existing_count"] == 1
    assert result["new_count"] == 1
    assert [item["status"] for item in result["items"]] == [
        "existing", "new",
    ]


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
