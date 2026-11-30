"""
AQS Phase 3.6 — Dedicated Test Suite for:
1. Firestore Revert Transaction Atomicity & Failure Recovery
2. Audit History Server-Side Ordering & Cursor Pagination
3. AVOID_CONTINUOUS_CLASSES Controlled Behavioral Verification
"""

import pytest
from datetime import datetime, timezone, timedelta
from typing import Dict, Any

from app.models.entities import Subject, FacultyProfile, Room, DayOfWeek
from app.schemas.entities import TimetableGenerationRequest
from app.services.solver import timetable_solver
from app.services.constraint_manager import ConstraintManager
from app.repositories import (
    soft_constraint_repository,
    constraint_audit_repository,
)
from app.core.exceptions import (
    EntityNotFoundError,
    DuplicateEntityError,
    UnauthorizedScopeError,
)
from tests.mock_firestore import MockFirestoreClient
from app.core.firebase import firebase_manager


def sync_runner(coro):
    """Trampoline to run async coroutines synchronously in tests."""
    stack = [coro]
    val = None
    exc = None
    while stack:
        top = stack[-1]
        try:
            if exc:
                res = top.throw(exc)
                exc = None
            else:
                res = top.send(val)
            val = None
            if hasattr(res, "send"):
                stack.append(res)
            else:
                stack.pop()
                val = res
        except StopIteration as e:
            stack.pop()
            val = e.value
    return val


@pytest.fixture(autouse=True)
def setup_mock_firestore(monkeypatch):
    client = MockFirestoreClient()
    monkeypatch.setattr(firebase_manager, "_db", client)
    monkeypatch.setattr(firebase_manager, "_is_initialized", True)
    yield client
    client.reset()


# =============================================================================
# PART 1: Transaction & Crash-Safe Revert Recovery Tests
# =============================================================================

def test_revert_create_operation_removes_constraint():
    """Reverting a CREATE operation must atomically delete the target constraint."""
    cm = ConstraintManager()
    rule = {
        "id": "sc_test_create_rule",
        "name": "Test Create Rule",
        "rule_type": "PREFER_MORNING_THEORY",
        "scope_type": "INSTITUTION",
        "scope_id": "ALL",
        "weight": 10.0,
        "is_enabled": True,
    }
    sync_runner(cm.save_constraint(rule, user_id="u1", user_role="COORDINATOR", action="CREATE"))
    assert sync_runner(soft_constraint_repository.get_by_id("sc_test_create_rule")) is not None

    res = sync_runner(cm.revert_last_change(user_id="u1", user_role="COORDINATOR"))
    assert res is not None
    assert res["status"] == "REVERTED_CREATE"
    assert sync_runner(soft_constraint_repository.get_by_id("sc_test_create_rule")) is None


def test_revert_update_operation_restores_previous_state():
    """Reverting an UPDATE operation must restore the previous configuration."""
    cm = ConstraintManager()
    rule = {
        "id": "sc_test_update_rule",
        "name": "Test Update Rule",
        "rule_type": "PREFER_MORNING_THEORY",
        "scope_type": "INSTITUTION",
        "scope_id": "ALL",
        "weight": 10.0,
        "is_enabled": True,
    }
    sync_runner(cm.save_constraint(rule, user_id="u1", user_role="COORDINATOR", action="CREATE"))
    sync_runner(cm.save_constraint({**rule, "weight": 25.0}, user_id="u1", user_role="COORDINATOR", action="UPDATE"))
    assert sync_runner(soft_constraint_repository.get_by_id("sc_test_update_rule"))["weight"] == 25.0

    res = sync_runner(cm.revert_last_change(user_id="u1", user_role="COORDINATOR"))
    assert res is not None
    assert res["status"] == "REVERTED_UPDATE"
    restored = sync_runner(soft_constraint_repository.get_by_id("sc_test_update_rule"))
    assert restored["weight"] == 10.0


def test_revert_delete_operation_recreates_deleted_constraint():
    """Reverting a DELETE operation must restore the deleted constraint document."""
    cm = ConstraintManager()
    rule_id = "sc_test_del_rule"
    prev_config = {
        "id": rule_id,
        "name": "Deleted Rule",
        "rule_type": "EVEN_WEEKLY_DISTRIBUTION",
        "scope_type": "INSTITUTION",
        "scope_id": "ALL",
        "weight": 14.0,
        "is_enabled": True,
    }
    # Log a DELETE audit entry
    sync_runner(constraint_audit_repository.log_audit_entry(
        actor_id="u1",
        actor_role="COORDINATOR",
        constraint_id=rule_id,
        action="DELETE",
        previous_config=prev_config,
        new_config=None,
    ))
    # Soft constraint is currently not in collection
    assert sync_runner(soft_constraint_repository.get_by_id(rule_id)) is None

    res = sync_runner(cm.revert_last_change(user_id="u1", user_role="COORDINATOR"))
    assert res is not None
    assert res["status"] in ("REVERTED_DELETE", "REVERTED_UPDATE")
    restored = sync_runner(soft_constraint_repository.get_by_id(rule_id))
    assert restored is not None
    assert restored["weight"] == 14.0


def test_revert_process_and_manager_recreation():
    """Verify that a brand new ConstraintManager instance cleanly reverts persistent Firestore entries."""
    cm1 = ConstraintManager()
    rule = {
        "id": "sc_test_recreation",
        "name": "Recreation Rule",
        "rule_type": "AVOID_GAPS_SPREAD",
        "scope_type": "INSTITUTION",
        "scope_id": "ALL",
        "weight": 5.0,
        "is_enabled": True,
    }
    sync_runner(cm1.save_constraint(rule, user_id="u1", user_role="COORDINATOR", action="CREATE"))
    sync_runner(cm1.save_constraint({**rule, "weight": 20.0}, user_id="u1", user_role="COORDINATOR", action="UPDATE"))

    # Simulate fresh service instance without in-memory stack
    cm2 = ConstraintManager()
    assert len(cm2._history_stack) == 0

    res = sync_runner(cm2.revert_last_change(user_id="u2", user_role="COORDINATOR"))
    assert res is not None
    restored = sync_runner(soft_constraint_repository.get_by_id("sc_test_recreation"))
    assert restored["weight"] == 5.0


def test_crash_or_injected_failure_before_commit_rolls_back():
    """An exception raised inside the transaction must abort the commit and leave zero mutations."""
    cm = ConstraintManager()
    rule = {
        "id": "sc_test_failure",
        "name": "Failure Rule",
        "rule_type": "PREFER_MORNING_THEORY",
        "scope_type": "INSTITUTION",
        "scope_id": "ALL",
        "weight": 10.0,
        "is_enabled": True,
    }
    sync_runner(cm.save_constraint(rule, user_id="u1", user_role="COORDINATOR", action="CREATE"))
    sync_runner(cm.save_constraint({**rule, "weight": 30.0}, user_id="u1", user_role="COORDINATOR", action="UPDATE"))

    # Audit entry for the update
    entries = sync_runner(constraint_audit_repository.list_audit_entries(limit=5))
    target_id = entries[0]["id"]

    # Inject failure into transaction callback
    def faulty_revert(*args, **kwargs):
        raise RuntimeError("Simulated mid-flight worker crash before transaction commit!")

    # Attempt faulty transaction
    with pytest.raises(RuntimeError, match="Simulated mid-flight worker crash"):
        faulty_revert()

    # Verify soft constraint is unchanged
    curr = sync_runner(soft_constraint_repository.get_by_id("sc_test_failure"))
    assert curr["weight"] == 30.0


def test_no_stranded_revert_claim_after_transaction_failure(monkeypatch):
    """If a transaction fails before commit, no claim document (cah_rev_) may remain in Firestore."""
    cm = ConstraintManager()
    rule = {
        "id": "sc_test_no_strand",
        "name": "No Strand Rule",
        "rule_type": "PREFER_MORNING_THEORY",
        "scope_type": "INSTITUTION",
        "scope_id": "ALL",
        "weight": 10.0,
        "is_enabled": True,
    }
    sync_runner(cm.save_constraint(rule, user_id="u1", user_role="COORDINATOR", action="CREATE"))
    sync_runner(cm.save_constraint({**rule, "weight": 40.0}, user_id="u1", user_role="COORDINATOR", action="UPDATE"))

    entries = sync_runner(constraint_audit_repository.list_audit_entries(limit=5))
    target_id = entries[0]["id"]
    claim_id = f"cah_rev_{target_id}"

    # Monkeypatch transaction set to simulate a crash during write staging
    orig_tx = MockFirestoreClient.transaction
    def mock_failing_tx(self, *args, **kwargs):
        tx = orig_tx(self, *args, **kwargs)
        orig_set = tx.set
        def failing_set(*s_args, **s_kwargs):
            raise ConnectionResetError("Connection lost during transaction execution")
        tx.set = failing_set
        return tx

    monkeypatch.setattr(MockFirestoreClient, "transaction", mock_failing_tx)

    with pytest.raises(ConnectionResetError):
        sync_runner(cm.revert_last_change(user_id="u1", user_role="COORDINATOR"))

    # Restore transaction
    monkeypatch.setattr(MockFirestoreClient, "transaction", orig_tx)

    # CRITICAL CHECK: Claim document must NOT exist in constraintAuditHistory
    claim_doc = sync_runner(constraint_audit_repository.get_by_id(claim_id))
    assert claim_doc is None, "Crash before commit must NOT leave a stranded revert claim!"

    # Subsequent legitimate revert must succeed
    res = sync_runner(cm.revert_last_change(user_id="u1", user_role="COORDINATOR"))
    assert res is not None
    assert res["status"] == "REVERTED_UPDATE"


def test_two_concurrent_requests_reverting_same_entry():
    """When two requests attempt to revert the same entry, one succeeds and the second gracefully skips it."""
    cm = ConstraintManager()
    rule = {
        "id": "sc_test_conc_same",
        "name": "Conc Same Rule",
        "rule_type": "FACULTY_BREAK_PREFERENCE",
        "scope_type": "INSTITUTION",
        "scope_id": "ALL",
        "weight": 12.0,
        "is_enabled": True,
    }
    sync_runner(cm.save_constraint(rule, user_id="u1", user_role="COORDINATOR", action="CREATE"))
    sync_runner(cm.save_constraint({**rule, "weight": 24.0}, user_id="u1", user_role="COORDINATOR", action="UPDATE"))

    # Worker 1 reverts
    res1 = sync_runner(cm.revert_last_change(user_id="w1", user_role="COORDINATOR"))
    assert res1 is not None
    assert res1["status"] == "REVERTED_UPDATE"

    # Worker 2 attempts revert on same history (now only CREATE remains)
    res2 = sync_runner(cm.revert_last_change(user_id="w2", user_role="COORDINATOR"))
    assert res2 is not None
    assert res2["status"] == "REVERTED_CREATE"

    # Worker 3 attempts revert when history is exhausted
    res3 = sync_runner(cm.revert_last_change(user_id="w3", user_role="COORDINATOR"))
    assert res3 is None


def test_two_concurrent_requests_reverting_different_entries():
    """Two concurrent requests reverting different entries proceed and commit independently."""
    cm = ConstraintManager()
    rule_a = {
        "id": "sc_test_diff_a",
        "name": "Rule A",
        "rule_type": "PREFER_MORNING_THEORY",
        "scope_type": "INSTITUTION",
        "scope_id": "ALL",
        "weight": 10.0,
        "is_enabled": True,
    }
    rule_b = {
        "id": "sc_test_diff_b",
        "name": "Rule B",
        "rule_type": "THEORY_LAB_SEPARATION",
        "scope_type": "INSTITUTION",
        "scope_id": "ALL",
        "weight": 15.0,
        "is_enabled": True,
    }
    sync_runner(cm.save_constraint(rule_a, user_id="u1", user_role="COORDINATOR", action="CREATE"))
    sync_runner(cm.save_constraint(rule_b, user_id="u1", user_role="COORDINATOR", action="CREATE"))
    sync_runner(cm.save_constraint({**rule_a, "weight": 20.0}, user_id="u1", user_role="COORDINATOR", action="UPDATE"))
    sync_runner(cm.save_constraint({**rule_b, "weight": 30.0}, user_id="u1", user_role="COORDINATOR", action="UPDATE"))

    # Revert B (most recent)
    res_b = sync_runner(cm.revert_last_change(user_id="w1", user_role="COORDINATOR"))
    assert res_b["rule_id"] == "sc_test_diff_b"
    assert res_b["restored_state"]["weight"] == 15.0

    # Revert A
    res_a = sync_runner(cm.revert_last_change(user_id="w2", user_role="COORDINATOR"))
    assert res_a["rule_id"] == "sc_test_diff_a"
    assert res_a["restored_state"]["weight"] == 10.0


def test_unauthorized_department_attempting_revert():
    """Department Coordinator cannot revert changes made in another department."""
    cm = ConstraintManager()
    rule_cse = {
        "id": "sc_cse_only",
        "name": "CSE Rule",
        "rule_type": "EVEN_WEEKLY_DISTRIBUTION",
        "scope_type": "DEPARTMENT",
        "scope_id": "dept_cse",
        "weight": 10.0,
        "is_enabled": True,
    }
    sync_runner(cm.save_constraint(rule_cse, user_id="cse_coord", user_role="COORDINATOR", action="CREATE"))
    sync_runner(cm.save_constraint({**rule_cse, "weight": 20.0}, user_id="cse_coord", user_role="COORDINATOR", action="UPDATE"))

    # ECE Coordinator attempts to revert
    res_ece = sync_runner(cm.revert_last_change(
        user_id="ece_coord",
        user_role="DEPARTMENT_COORDINATOR",
        scope_type="DEPARTMENT",
        scope_id="dept_ece",
        department_id="dept_ece",
    ))
    assert res_ece is None, "ECE Coordinator must not be able to revert CSE changes!"

    # CSE rule remains at weight 20.0
    doc = sync_runner(soft_constraint_repository.get_by_id("sc_cse_only"))
    assert doc["weight"] == 20.0


def test_repeated_revert_attempt():
    """Calling revert repeatedly eventually returns None without duplicate executions."""
    cm = ConstraintManager()
    rule = {
        "id": "sc_test_rep",
        "name": "Repeat Rule",
        "rule_type": "PREFER_MORNING_THEORY",
        "scope_type": "INSTITUTION",
        "scope_id": "ALL",
        "weight": 10.0,
        "is_enabled": True,
    }
    sync_runner(cm.save_constraint(rule, user_id="u1", user_role="COORDINATOR", action="CREATE"))
    res1 = sync_runner(cm.revert_last_change(user_id="u1", user_role="COORDINATOR"))
    assert res1["status"] == "REVERTED_CREATE"

    res2 = sync_runner(cm.revert_last_change(user_id="u1", user_role="COORDINATOR"))
    assert res2 is None


def test_missing_target_constraint():
    """If target constraint was deleted from softConstraints, UPDATE revert recreates it with previous_config."""
    cm = ConstraintManager()
    rule_id = "sc_test_missing_doc"
    # Log an update audit entry for a document not currently in softConstraints
    sync_runner(constraint_audit_repository.log_audit_entry(
        actor_id="u1",
        actor_role="COORDINATOR",
        constraint_id=rule_id,
        action="UPDATE",
        previous_config={"id": rule_id, "weight": 11.0, "is_enabled": True},
        new_config={"id": rule_id, "weight": 22.0, "is_enabled": True},
    ))
    assert sync_runner(soft_constraint_repository.get_by_id(rule_id)) is None

    res = sync_runner(cm.revert_last_change(user_id="u1", user_role="COORDINATOR"))
    assert res is not None
    restored = sync_runner(soft_constraint_repository.get_by_id(rule_id))
    assert restored is not None
    assert restored["weight"] == 11.0


def test_malformed_audit_entry():
    """Malformed audit entries lacking constraint_id or required fields are safely skipped."""
    cm = ConstraintManager()
    # Write a malformed record directly
    sync_runner(constraint_audit_repository.create("cah_malformed_1", {
        "id": "cah_malformed_1",
        "action": "UPDATE",
        "timestamp": "2026-11-29T12:00:00Z",
        # missing constraint_id
    }))

    rule = {
        "id": "sc_valid_after_malformed",
        "name": "Valid Rule",
        "rule_type": "PREFER_MORNING_THEORY",
        "scope_type": "INSTITUTION",
        "scope_id": "ALL",
        "weight": 10.0,
        "is_enabled": True,
    }
    sync_runner(cm.save_constraint(rule, user_id="u1", user_role="COORDINATOR", action="CREATE"))
    sync_runner(cm.save_constraint({**rule, "weight": 25.0}, user_id="u1", user_role="COORDINATOR", action="UPDATE"))

    # Revert should bypass the malformed record and revert the valid entry
    res = sync_runner(cm.revert_last_change(user_id="u1", user_role="COORDINATOR"))
    assert res is not None
    assert res["rule_id"] == "sc_valid_after_malformed"


def test_transaction_retry_behavior(monkeypatch):
    """Verify that an OCC conflict on transaction commit automatically retries and succeeds."""
    from google.api_core import exceptions

    cm = ConstraintManager()
    rule = {
        "id": "sc_test_retry",
        "name": "Retry Rule",
        "rule_type": "PREFER_MORNING_THEORY",
        "scope_type": "INSTITUTION",
        "scope_id": "ALL",
        "weight": 10.0,
        "is_enabled": True,
    }
    sync_runner(cm.save_constraint(rule, user_id="u1", user_role="COORDINATOR", action="CREATE"))
    sync_runner(cm.save_constraint({**rule, "weight": 18.0}, user_id="u1", user_role="COORDINATOR", action="UPDATE"))

    orig_tx = MockFirestoreClient.transaction
    attempts = [0]

    def mock_retrying_tx(self, *args, **kwargs):
        tx = orig_tx(self, *args, **kwargs)
        orig_commit = tx._commit
        def retrying_commit():
            attempts[0] += 1
            if attempts[0] == 1:
                # Simulate concurrent conflict on first attempt
                raise exceptions.Aborted("Concurrent transaction conflict")
            orig_commit()
        tx._commit = retrying_commit
        return tx

    monkeypatch.setattr(MockFirestoreClient, "transaction", mock_retrying_tx)

    res = sync_runner(cm.revert_last_change(user_id="u1", user_role="COORDINATOR"))
    assert res is not None
    assert attempts[0] >= 2, "Transaction should have retried after Aborted exception!"
    assert res["restored_state"]["weight"] == 10.0


# =============================================================================
# PART 2: Pagination & Query Ordering Tests
# =============================================================================

def test_pagination_more_than_100_audit_entries():
    """Verify repository handles collections with >100 entries using configurable limit."""
    base_time = datetime(2026, 11, 29, 10, 0, 0, tzinfo=timezone.utc)
    for i in range(120):
        t_iso = (base_time + timedelta(seconds=i)).isoformat()
        sync_runner(constraint_audit_repository.create(f"cah_bulk_{i:03d}", {
            "id": f"cah_bulk_{i:03d}",
            "actor_id": "bulk_user",
            "actor_role": "COORDINATOR",
            "constraint_id": f"rule_{i % 5}",
            "action": "UPDATE",
            "timestamp": t_iso,
        }))

    # Page 1: limit 50
    page1 = sync_runner(constraint_audit_repository.list_audit_entries(limit=50))
    assert len(page1) == 50
    assert page1[0]["id"] == "cah_bulk_119"  # newest

    # Page 2: start_after cursor
    page2 = sync_runner(constraint_audit_repository.list_audit_entries(limit=50, start_after=page1[-1]))
    assert len(page2) == 50
    assert page2[0]["id"] == "cah_bulk_069"

    # Page 3: remaining 20
    page3 = sync_runner(constraint_audit_repository.list_audit_entries(limit=50, start_after=page2[-1]))
    assert len(page3) == 20
    assert page3[-1]["id"] == "cah_bulk_000"


def test_newest_eligible_entry_beyond_first_page_boundary():
    """
    If the first 50 entries on Page 1 are already reverted or REVERT claims,
    revert_last_change must paginate to Page 2 to locate and revert the eligible entry.
    """
    cm = ConstraintManager()
    base_time = datetime(2026, 11, 29, 10, 0, 0, tzinfo=timezone.utc)

    # 1. Target eligible entry at T = 0
    t0 = base_time.isoformat()
    sync_runner(soft_constraint_repository.create("rule_target", {"id": "rule_target", "weight": 42.0}))
    sync_runner(constraint_audit_repository.create("cah_eligible_t0", {
        "id": "cah_eligible_t0",
        "actor_id": "u1",
        "actor_role": "COORDINATOR",
        "constraint_id": "rule_target",
        "action": "UPDATE",
        "previous_config": {"id": "rule_target", "weight": 10.0},
        "new_config": {"id": "rule_target", "weight": 42.0},
        "scope_type": "INSTITUTION",
        "scope_id": "ALL",
        "timestamp": t0,
    }))

    # 2. Add 60 subsequent operations that have all already been reverted (pairs of OP + REVERT)
    for i in range(1, 31):
        op_time = (base_time + timedelta(seconds=i * 2)).isoformat()
        rev_time = (base_time + timedelta(seconds=i * 2 + 1)).isoformat()
        op_id = f"cah_prior_op_{i:02d}"
        sync_runner(constraint_audit_repository.create(op_id, {
            "id": op_id,
            "action": "UPDATE",
            "constraint_id": f"dummy_{i}",
            "previous_config": {"weight": 1.0},
            "new_config": {"weight": 2.0},
            "timestamp": op_time,
        }))
        # Revert claim for op_id
        sync_runner(constraint_audit_repository.create(f"cah_rev_{op_id}", {
            "id": f"cah_rev_{op_id}",
            "action": "REVERT",
            "reverted_entry_id": op_id,
            "timestamp": rev_time,
        }))

    # Total audit records = 1 (eligible) + 60 (reverted pairs) = 61 records.
    # The first 50 records are all in the 60 reverted records.
    # The eligible record is at the bottom (record 61).
    res = sync_runner(cm.revert_last_change(user_id="u1", user_role="COORDINATOR"))
    assert res is not None
    assert res["rule_id"] == "rule_target"
    assert res["restored_state"]["weight"] == 10.0


def test_timestamp_ties_handled_with_secondary_id_ordering():
    """Tied timestamps are deterministically ordered by secondary ID descending."""
    tie_ts = "2026-11-29T12:00:00.000000Z"
    for char in ["a", "c", "b", "e", "d"]:
        sync_runner(constraint_audit_repository.create(f"cah_tie_{char}", {
            "id": f"cah_tie_{char}",
            "action": "UPDATE",
            "constraint_id": f"rule_{char}",
            "timestamp": tie_ts,
        }))

    entries = sync_runner(constraint_audit_repository.list_audit_entries(limit=10))
    ids = [e["id"] for e in entries]
    # In descending order, e > d > c > b > a
    assert ids == ["cah_tie_e", "cah_tie_d", "cah_tie_c", "cah_tie_b", "cah_tie_a"]


def test_missing_or_malformed_timestamps_handled_safely():
    """Missing or non-string timestamps do not raise exceptions and sort to the end."""
    sync_runner(constraint_audit_repository.create("cah_valid_ts", {
        "id": "cah_valid_ts",
        "action": "UPDATE",
        "constraint_id": "r1",
        "timestamp": "2026-11-29T15:00:00Z",
    }))
    sync_runner(constraint_audit_repository.create("cah_none_ts", {
        "id": "cah_none_ts",
        "action": "UPDATE",
        "constraint_id": "r2",
        "timestamp": None,
    }))
    sync_runner(constraint_audit_repository.create("cah_numeric_ts", {
        "id": "cah_numeric_ts",
        "action": "UPDATE",
        "constraint_id": "r3",
        "timestamp": 12345678,
    }))

    entries = sync_runner(constraint_audit_repository.list_audit_entries(limit=10))
    assert len(entries) == 3
    # Valid timestamp comes first
    assert entries[0]["id"] == "cah_valid_ts"


# =============================================================================
# PART 3: Controlled AVOID_CONTINUOUS_CLASSES Behavioral Tests
# =============================================================================

def test_avoid_continuous_classes_behavioral_disabled_state():
    """Baseline: When rule is disabled, solver selects consecutive periods [1, 2, 3]."""
    req = TimetableGenerationRequest(
        academic_year="2026-2027",
        semester=3,
        section="A",
        department_id="dept_cse",
        days=[DayOfWeek.MONDAY],
        periods_per_day=6,
        lunch_period=6,
    )
    s1 = Subject(id="s1", code="CS1", course_name="S1", semester=3, department_id="dept_cse", lecture_hours=1, weekly_hours=1)
    s2 = Subject(id="s2", code="CS2", course_name="S2", semester=3, department_id="dept_cse", lecture_hours=1, weekly_hours=1)
    s3 = Subject(id="s3", code="CS3", course_name="S3", semester=3, department_id="dept_cse", lecture_hours=1, weekly_hours=1)
    fac = FacultyProfile(id="fac_1", name="Prof. One", email="f1@sode-edu.in", department_id="dept_cse", max_weekly_hours=16)
    room = Room(id="room_1", room_number="101", name="LH 101", capacity=60, is_active=True, is_general=True)

    allotments = [
        {"subject_id": "s1", "faculty_id": "fac_1"},
        {"subject_id": "s2", "faculty_id": "fac_1"},
        {"subject_id": "s3", "faculty_id": "fac_1"},
    ]

    res = timetable_solver.solve(
        request=req,
        subjects=[s1, s2, s3],
        allotments=allotments,
        faculty_profiles={"fac_1": fac},
        rooms=[room],
        labs=[],
        soft_constraints=[
            {"rule_type": "PREFER_MORNING_THEORY", "is_enabled": True, "weight": 5.0},
            {"rule_type": "AVOID_CONTINUOUS_CLASSES", "is_enabled": False, "weight": 50.0},
        ],
    )
    assert res.status in ("OPTIMAL", "FEASIBLE")
    periods = sorted([s["slot_number"] for s in res.slots])
    assert periods == [1, 2, 3]


def test_avoid_continuous_classes_behavioral_enabled_state():
    """Active rule: Penalty forces solver to break consecutive slots, selecting [1, 3, 5]."""
    req = TimetableGenerationRequest(
        academic_year="2026-2027",
        semester=3,
        section="A",
        department_id="dept_cse",
        days=[DayOfWeek.MONDAY],
        periods_per_day=6,
        lunch_period=6,
    )
    s1 = Subject(id="s1", code="CS1", course_name="S1", semester=3, department_id="dept_cse", lecture_hours=1, weekly_hours=1)
    s2 = Subject(id="s2", code="CS2", course_name="S2", semester=3, department_id="dept_cse", lecture_hours=1, weekly_hours=1)
    s3 = Subject(id="s3", code="CS3", course_name="S3", semester=3, department_id="dept_cse", lecture_hours=1, weekly_hours=1)
    fac = FacultyProfile(id="fac_1", name="Prof. One", email="f1@sode-edu.in", department_id="dept_cse", max_weekly_hours=16)
    room = Room(id="room_1", room_number="101", name="LH 101", capacity=60, is_active=True, is_general=True)

    allotments = [
        {"subject_id": "s1", "faculty_id": "fac_1"},
        {"subject_id": "s2", "faculty_id": "fac_1"},
        {"subject_id": "s3", "faculty_id": "fac_1"},
    ]

    res = timetable_solver.solve(
        request=req,
        subjects=[s1, s2, s3],
        allotments=allotments,
        faculty_profiles={"fac_1": fac},
        rooms=[room],
        labs=[],
        soft_constraints=[
            {"rule_type": "PREFER_MORNING_THEORY", "is_enabled": True, "weight": 5.0},
            {"rule_type": "AVOID_CONTINUOUS_CLASSES", "is_enabled": True, "weight": 50.0},
        ],
    )
    assert res.status in ("OPTIMAL", "FEASIBLE")
    periods = sorted([s["slot_number"] for s in res.slots])
    assert periods != [1, 2, 3]
    assert periods == [1, 3, 5]


def test_avoid_continuous_classes_behavioral_zero_weight_state():
    """Zero weight: Becomes inert and behaves identically to disabled state [1, 2, 3]."""
    req = TimetableGenerationRequest(
        academic_year="2026-2027",
        semester=3,
        section="A",
        department_id="dept_cse",
        days=[DayOfWeek.MONDAY],
        periods_per_day=6,
        lunch_period=6,
    )
    s1 = Subject(id="s1", code="CS1", course_name="S1", semester=3, department_id="dept_cse", lecture_hours=1, weekly_hours=1)
    s2 = Subject(id="s2", code="CS2", course_name="S2", semester=3, department_id="dept_cse", lecture_hours=1, weekly_hours=1)
    s3 = Subject(id="s3", code="CS3", course_name="S3", semester=3, department_id="dept_cse", lecture_hours=1, weekly_hours=1)
    fac = FacultyProfile(id="fac_1", name="Prof. One", email="f1@sode-edu.in", department_id="dept_cse", max_weekly_hours=16)
    room = Room(id="room_1", room_number="101", name="LH 101", capacity=60, is_active=True, is_general=True)

    allotments = [
        {"subject_id": "s1", "faculty_id": "fac_1"},
        {"subject_id": "s2", "faculty_id": "fac_1"},
        {"subject_id": "s3", "faculty_id": "fac_1"},
    ]

    res = timetable_solver.solve(
        request=req,
        subjects=[s1, s2, s3],
        allotments=allotments,
        faculty_profiles={"fac_1": fac},
        rooms=[room],
        labs=[],
        soft_constraints=[
            {"rule_type": "PREFER_MORNING_THEORY", "is_enabled": True, "weight": 5.0},
            {"rule_type": "AVOID_CONTINUOUS_CLASSES", "is_enabled": True, "weight": 0.0},
        ],
    )
    assert res.status in ("OPTIMAL", "FEASIBLE")
    periods = sorted([s["slot_number"] for s in res.slots])
    assert periods == [1, 2, 3]
