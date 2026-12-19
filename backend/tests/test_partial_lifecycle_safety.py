from types import SimpleNamespace

import pytest
from fastapi import HTTPException

from app.core.dependencies import AuthContext
from app.core.exceptions import ConcurrencyConflictError, RelationshipValidationError
from app.core.firebase import firebase_manager
from app.models.entities import TimetableStatus, UserRole
from app.routers import timetables as timetable_router
from app.repositories import timetable_repository
from app.schemas.entities import (
    TimetableCreate,
    TimetableDraftSaveRequest,
    TimetableUpdate,
)
from app.services.timetable_integrity import schedule_state_fingerprint
from tests.mock_firestore import MockFirestoreClient


def _run(coro):
    try:
        coro.send(None)
    except StopIteration as result:
        return result.value
    raise AssertionError("Fixture coroutine unexpectedly suspended.")


def _slot_row():
    return {
        "id": "slot_partial_safety_1",
        "timetable_id": "tt_partial_safety",
        "day": "MONDAY",
        "slot_number": 1,
        "period": 1,
        "start_time": "09:00",
        "end_time": "10:00",
        "subject_id": "sub_partial_safety",
        "faculty_id": "fac_partial_safety",
        "co_faculty_ids": [],
        "room_id": "room_partial_safety",
        "department_id": "dept_cse",
        "section": "A",
        "scheduling_unit_id": "unit_partial_safety",
        "session_duration_slots": 1,
        "required_faculty_count": 1,
        "is_locked": False,
    }


def _install_valid_lifecycle_fixtures(monkeypatch, header, slot):
    class Repo:
        def __init__(self, rows):
            self.rows = rows

        async def list_all_paginated(self, filters=None, **kwargs):
            if not filters:
                return list(self.rows)
            return [
                row for row in self.rows
                if all(row.get(key) == value for key, value in filters.items())
            ]

        async def get_finalized_preferences_for_coordinator(self, **_kwargs):
            return []

        async def get_preferences_for_generation(self, **_kwargs):
            return []

    repos = {
        "timetable_repository": Repo([header]),
        "timetable_slot_repository": Repo([slot]),
        "subject_repository": Repo([{
            "id": "sub_partial_safety",
            "code": "CS101",
            "course_name": "Foundations",
            "department_id": "dept_cse",
            "lecture_hours": 1,
            "weekly_hours": 1,
        }]),
        "faculty_repository": Repo([{
            "id": "fac_partial_safety",
            "name": "Fixture Instructor",
            "email": "fixture@example.edu",
            "department_id": "dept_cse",
            "max_weekly_hours": 16,
        }]),
        "room_repository": Repo([{
            "id": "room_partial_safety",
            "name": "Fixture Room",
            "capacity": 60,
        }]),
        "lab_repository": Repo([]),
        "institutional_duty_repository": Repo([]),
        "allotment_repository": Repo([{
            "id": "alt_partial_safety",
            "academic_year": "2026-2027",
            "semester": 3,
            "section": "A",
            "subject_id": "sub_partial_safety",
            "faculty_id": "fac_partial_safety",
        }]),
        "subject_preference_repository": Repo([]),
        "common_institutional_event_repository": Repo([]),
        "institutional_assignment_repository": Repo([]),
    }
    for name, repo in repos.items():
        monkeypatch.setattr(timetable_router, name, repo)

    monkeypatch.setattr(
        timetable_router.timetable_solver,
        "_build_candidate_pool_and_eligibility",
        lambda **kwargs: (["fac_partial_safety"], []),
    )
    monkeypatch.setattr(
        timetable_router.schedule_validator,
        "validate_slots",
        lambda **kwargs: SimpleNamespace(is_valid=True, clashes=[]),
    )


def test_complete_verified_draft_can_be_finalized(monkeypatch):
    slot = _slot_row()
    header = {
        "id": "tt_partial_safety",
        "academic_year": "2026-2027",
        "semester": 3,
        "semester_type": "ODD",
        "department_id": "dept_cse",
        "section": "A",
        "status": "DRAFT",
        "is_complete": True,
        "required_session_count": 1,
        "scheduled_session_count": 1,
        "unscheduled_session_count": 0,
        "required_hours": 1,
        "scheduled_hours": 1,
        "unscheduled_sessions": [],
    }
    header["schedule_state_fingerprint"] = schedule_state_fingerprint([slot])
    _install_valid_lifecycle_fixtures(monkeypatch, header, slot)

    class TimetableRepo:
        async def get_or_raise(self, _timetable_id):
            return header

        async def list_all_paginated(self, filters=None, **kwargs):
            return [header]

        async def update(self, _timetable_id, values):
            return {**header, **values}

        async def transition_status_if_unchanged(
            self, _timetable_id, status_value, **_kwargs
        ):
            return {**header, "status": status_value}

    monkeypatch.setattr(timetable_router, "timetable_repository", TimetableRepo())

    async def no_op(*_args, **_kwargs):
        return None

    monkeypatch.setattr(timetable_router.cache_manager, "invalidate_timetable", no_op)
    auth = AuthContext(
        uid="coord_fixture",
        email="coord@example.edu",
        role=UserRole.DEPARTMENT_COORDINATOR,
        department_id="dept_cse",
        is_active=True,
    )
    result = _run(timetable_router.update_timetable(
        "tt_partial_safety",
        TimetableUpdate(status=TimetableStatus.FINALIZED),
        auth_ctx=auth,
    ))
    assert result["status"] == TimetableStatus.FINALIZED.value


@pytest.mark.parametrize(
    "header",
    [
        {"id": "tt_legacy", "status": "DRAFT"},
        {
            "id": "tt_partial",
            "status": "DRAFT",
            "is_complete": False,
            "required_session_count": 2,
            "scheduled_session_count": 1,
            "unscheduled_session_count": 1,
        },
    ],
)
def test_legacy_and_partial_drafts_fail_lifecycle_gate(header):
    with pytest.raises(HTTPException) as exc:
        _run(timetable_router._assert_timetable_ready_for_lifecycle(header))
    assert exc.value.status_code == 422


def test_changed_persisted_slots_fail_fingerprint_gate(monkeypatch):
    slot = _slot_row()
    header = {
        "id": "tt_partial_safety",
        "is_complete": True,
        "required_session_count": 1,
        "scheduled_session_count": 1,
        "unscheduled_session_count": 0,
        "required_hours": 1,
        "scheduled_hours": 1,
        "unscheduled_sessions": [],
        "schedule_state_fingerprint": schedule_state_fingerprint([slot]),
    }
    edited = {**slot, "slot_number": 2, "period": 2}

    class Repo:
        async def list_all_paginated(self, filters=None, **kwargs):
            return [header] if not filters else [edited]

    monkeypatch.setattr(timetable_router, "timetable_repository", Repo())
    monkeypatch.setattr(timetable_router, "timetable_slot_repository", Repo())

    with pytest.raises(HTTPException) as exc:
        _run(timetable_router._assert_timetable_ready_for_lifecycle(header))
    assert exc.value.status_code == 422


def test_create_and_draft_endpoints_cannot_set_published_status():
    auth = AuthContext(
        uid="coord_fixture",
        email="coord@example.edu",
        role=UserRole.ADMIN,
        is_active=True,
    )
    with pytest.raises(HTTPException) as create_exc:
        _run(timetable_router.create_timetable(
            TimetableCreate(
                id="tt_bypass_create",
                academic_year="2026-2027",
                semester=3,
                department_id="dept_cse",
                section="A",
                status=TimetableStatus.PUBLISHED,
            ),
            auth_ctx=auth,
        ))
    assert create_exc.value.status_code == 422

    with pytest.raises(HTTPException) as draft_exc:
        _run(timetable_router.save_timetable_draft(
            TimetableDraftSaveRequest(
                timetable_id="tt_bypass_draft",
                academic_year="2026-2027",
                semester=3,
                department_id="dept_cse",
                section="A",
                status=TimetableStatus.PUBLISHED,
            ),
            auth_ctx=auth,
        ))
    assert draft_exc.value.status_code == 422


def test_partial_persistence_cannot_replace_existing_complete_timetable(monkeypatch):
    client = MockFirestoreClient()
    monkeypatch.setattr(firebase_manager, "_db", client)
    monkeypatch.setattr(firebase_manager, "_is_initialized", True)
    client.collection("timetables").document("tt_preserve").set({
        "id": "tt_preserve",
        "status": "DRAFT",
        "is_complete": True,
    })
    client.collection("timetableSlots").document("slot_preserve").set({
        "id": "slot_preserve",
        "timetable_id": "tt_preserve",
        "subject_id": "sub_existing",
    })

    with pytest.raises(RelationshipValidationError):
        _run(timetable_repository.save_generated_schedule(
            {
                "id": "tt_preserve",
                "status": "DRAFT",
                "is_complete": False,
            },
            [{
                "id": "slot_partial",
                "timetable_id": "tt_preserve",
                "subject_id": "sub_partial",
            }],
            is_complete=False,
        ))

    assert client.collection("timetables").document("tt_preserve").get().to_dict()["is_complete"] is True
    assert client.collection("timetableSlots").document("slot_preserve").get().exists
    assert not client.collection("timetableSlots").document("slot_partial").get().exists


def test_status_transition_uses_current_slot_fingerprint(monkeypatch):
    client = MockFirestoreClient()
    monkeypatch.setattr(firebase_manager, "_db", client)
    monkeypatch.setattr(firebase_manager, "_is_initialized", True)
    slot = _slot_row()
    fingerprint = schedule_state_fingerprint([slot])
    client.collection("timetables").document("tt_transition").set({
        "id": "tt_transition",
        "status": "DRAFT",
        "version": 4,
        "is_complete": True,
        "schedule_state_fingerprint": fingerprint,
    })
    client.collection("timetableSlots").document(slot["id"]).set({
        **slot,
        "timetable_id": "tt_transition",
    })

    async def no_op():
        return None

    monkeypatch.setattr(timetable_repository, "_bump_sched_epoch", no_op)
    updated = _run(timetable_repository.transition_status_if_unchanged(
        "tt_transition",
        "FINALIZED",
        expected_version=4,
        expected_fingerprint=fingerprint,
    ))
    assert updated["status"] == "FINALIZED"
    assert updated["version"] == 5

    edited = {**slot, "slot_number": 2, "period": 2}
    client.collection("timetableSlots").document(slot["id"]).set(edited)
    with pytest.raises(ConcurrencyConflictError):
        _run(timetable_repository.transition_status_if_unchanged(
            "tt_transition",
            "PUBLISHED",
            expected_version=5,
            expected_fingerprint=fingerprint,
        ))
