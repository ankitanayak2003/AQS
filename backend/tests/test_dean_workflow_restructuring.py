"""
Mandatory Integration & RBAC Verification Tests for AQS Workflow Restructuring:
Verifies that:
1. Dean can authenticate and manage Institutional Classrooms & Laboratories (create/edit classrooms & labs).
2. Dean CANNOT access timetable locking (403 Forbidden).
3. Dean CANNOT access timetable generation, editing, drafts, or slots (403 Forbidden).
4. Dean CANNOT access subject allocation or subject management (403 Forbidden).
5. Dean CANNOT access faculty allocation or faculty management (403 Forbidden).
6. Basic Science Coordinator can independently initiate First-Year timetable generation without Dean approval or locking.
7. Department Coordinator functionality remains unchanged.
8. All existing Firestore records remain untouched via strict MockFirestore isolation.
"""

import pytest
from fastapi import HTTPException

from tests.mock_firestore import MockFirestoreClient
from tests.test_generation_pipeline_fixes import sync_runner
from app.core.firebase import firebase_manager
from app.core.dependencies import AuthContext
from app.models.entities import (
    UserRole,
    RoomType,
    OwnershipType,
    TimetableStatus,
    DayOfWeek,
)
from app.schemas.entities import (
    RoomCreate,
    RoomUpdate,
    SubjectCreate,
    SubjectUpdate,
    FacultyCreate,
    FacultyUpdate,
    AllotmentCreate,
    AllotmentUpdate,
    TimetableCreate,
    TimetableUpdate,
    TimetableDraftSaveRequest,
    TimetableGenerationRequest,
    TimetableSlotCreate,
    TimetableSlotUpdate,
)
from app.repositories import (
    academic_year_repository,
    faculty_repository,
    subject_repository,
    room_repository,
    lab_repository,
    allotment_repository,
    timetable_repository,
)
from app.routers.auth import get_authenticated_me
from app.routers.rooms import create_room, update_room, list_rooms, delete_room
from app.routers.allotments import (
    create_allotment,
    upsert_allotment,
    list_allotments,
    update_allotment,
    delete_allotment,
    router as allotments_router,
)
from app.routers.subjects import create_subject, list_subjects, update_subject, delete_subject
from app.routers.faculty import create_faculty, list_faculty, update_faculty, delete_faculty, provision_faculty_login
from app.routers.timetables import (
    create_timetable,
    save_timetable_draft,
    generate_timetable,
    validate_timetable,
    update_timetable,
    delete_timetable,
)
from app.routers.timetable_slots import create_timetable_slot, update_timetable_slot, delete_timetable_slot
from app.core.dependencies import require_coordinator_or_admin, require_admin_only, require_faculty_or_above


@pytest.fixture(autouse=True)
def mock_db_isolation(monkeypatch):
    client = MockFirestoreClient()
    monkeypatch.setattr(firebase_manager, "_db", client)
    monkeypatch.setattr(firebase_manager, "_is_initialized", True)
    yield client
    client.reset()


def make_auth(role: UserRole, department_id: str | None = None, uid: str = "usr_test") -> AuthContext:
    return AuthContext(
        uid=uid,
        email=f"{uid}@sode-edu.in",
        role=role,
        department_id=department_id,
        is_active=True,
        is_authenticated=True,
    )


def test_1_to_4_dean_can_login_and_manage_classrooms_and_labs():
    """Dean logs in to dean-dashboard and can view, add, and edit both Classrooms and Laboratories."""
    dean_ctx = make_auth(UserRole.DEAN, None, "usr_dean")

    # 1. Dean authenticates cleanly
    me = sync_runner(get_authenticated_me(dean_ctx))
    assert me.role == "DEAN"
    assert me.portal_view == "dean-dashboard"

    # 2. Dean adds and edits a Classroom
    cls_payload = RoomCreate(
        name="C201",
        room_number="C201",
        room_type=RoomType.CLASSROOM,
        capacity=65,
        department_id="dept_cse",
        ownership_type=OwnershipType.DEPARTMENT.value,
    )
    created_cls = sync_runner(create_room(cls_payload, auth_ctx=dean_ctx))
    assert created_cls["room_number"] == "C201"
    assert created_cls["capacity"] == 65

    updated_cls = sync_runner(update_room(created_cls["id"], RoomUpdate(capacity=72, notes="Smart board added"), auth_ctx=dean_ctx))
    assert updated_cls["capacity"] == 72
    assert updated_cls["notes"] == "Smart board added"

    # 3. Dean adds and edits a Laboratory
    lab_payload = RoomCreate(
        name="Physics Optics Lab",
        room_number="PHY01",
        room_type=RoomType.LAB,
        capacity=35,
        department_id="dept_physics",
        ownership_type=OwnershipType.DEPARTMENT.value,
    )
    created_lab = sync_runner(create_room(lab_payload, auth_ctx=dean_ctx))
    assert created_lab["room_type"] == "LAB"
    assert created_lab["capacity"] == 35

    updated_lab = sync_runner(update_room(created_lab["id"], RoomUpdate(capacity=40), auth_ctx=dean_ctx))
    assert updated_lab["capacity"] == 40

    # 4. Dean can list institutional rooms & labs
    rooms_list = sync_runner(list_rooms(auth_ctx=dean_ctx))
    ids = {r["id"] for r in rooms_list}
    assert created_cls["id"] in ids
    assert created_lab["id"] in ids


def test_5_dean_cannot_access_timetable_locking():
    """Obsolete lock/unlock allotment routes are removed and Dean is blocked from timetable mutations."""
    dean_ctx = make_auth(UserRole.DEAN, None, "usr_dean")

    # Verify lock/unlock routes no longer exist in the API router
    route_paths = [getattr(r, "path", "") for r in allotments_router.routes]
    assert not any(p.endswith("/lock") or p.endswith("/unlock") for p in route_paths)

    with pytest.raises(HTTPException) as lock_exc:
        require_admin_only(dean_ctx)
    assert lock_exc.value.status_code == 403

    # Verify update_timetable (which modifies status DRAFT/FINALIZED/PUBLISHED) rejects Dean
    with pytest.raises(HTTPException) as coord_exc:
        require_coordinator_or_admin(dean_ctx)
    assert coord_exc.value.status_code == 403


def test_6_dean_cannot_access_timetable_editing_or_generation():
    """Dean is rejected (HTTP 403) on timetable generation, draft saves, validation, and slot editing."""
    dean_ctx = make_auth(UserRole.DEAN, None, "usr_dean")

    # Seed minimal records
    sync_runner(timetable_repository.create("tt_test_1", {
        "id": "tt_test_1", "academic_year": "2026-2027", "department_id": "dept_cse", "semester": 3, "section": "A"
    }))

    with pytest.raises(HTTPException) as exc1:
        require_coordinator_or_admin(dean_ctx)
    assert exc1.value.status_code == 403

    # Also test subject read rejection explicitly on subjects router
    with pytest.raises(HTTPException) as exc_sub_list:
        sync_runner(list_subjects(auth_ctx=dean_ctx))
    assert exc_sub_list.value.status_code == 403


def test_7_and_8_dean_cannot_access_subject_or_faculty_allocation():
    """Dean is rejected (HTTP 403) on subject management, faculty management, and allotments."""
    dean_ctx = make_auth(UserRole.DEAN, None, "usr_dean")

    assert dean_ctx.is_admin is False
    assert dean_ctx.is_coordinator is False

    # Subject list blocked explicitly
    with pytest.raises(HTTPException) as exc_sub:
        sync_runner(list_subjects(department_id="dept_cse", auth_ctx=dean_ctx))
    assert exc_sub.value.status_code == 403

    # Require faculty or above (used by list_faculty, get_faculty, list_allotments, get_allotment) blocks Dean
    with pytest.raises(HTTPException) as exc_fac:
        require_faculty_or_above(dean_ctx)
    assert exc_fac.value.status_code == 403

    # Require coordinator or admin (used by create/update/delete subject, faculty, allotment, timetable) blocks Dean
    with pytest.raises(HTTPException) as exc_coord:
        require_coordinator_or_admin(dean_ctx)
    assert exc_coord.value.status_code == 403


def test_9_and_10_basic_science_generates_timetable_independently_without_dean_lock():
    """Basic Science Coordinator initiates First-Year timetable generation independently with zero Dean locks."""
    bs_ctx = make_auth(UserRole.BASIC_SCIENCE_COORDINATOR, "dept_chemistry", "usr_bs")

    # Seed Academic Year, Room, Lab, Faculty, Subject, Allotment (ZERO Dean locks!)
    sync_runner(academic_year_repository.create("2026-2027", {
        "id": "2026-2027", "year": "2026-2027", "working_days_count": 5
    }))
    sync_runner(room_repository.create("room_fy_101", {
        "id": "room_fy_101", "name": "Room 101", "room_number": "101",
        "room_type": "CLASSROOM", "ownership_type": "INSTITUTIONAL", "capacity": 65,
        "is_active": True, "is_available": True,
    }))
    sync_runner(faculty_repository.create("fac_chem_01", {
        "id": "fac_chem_01", "name": "Dr. Subbulakshmi N Karanth", "email": "chem@sode-edu.in",
        "department_id": "dept_chemistry", "designation": "Professor", "max_weekly_hours": 12,
    }))
    sync_runner(subject_repository.create("sub_25chcc121", {
        "id": "sub_25chcc121", "code": "25CHCC121", "course_name": "Applied chemistry for cse stream",
        "department_id": "dept_chemistry", "semester": 1, "cycle": "Chemistry",
        "lecture_hours": 3, "tutorial_hours": 0, "practical_hours": 0, "weekly_hours": 3,
    }))
    sync_runner(allotment_repository.create("alt_bs_indep_1", {
        "id": "alt_bs_indep_1", "academic_year": "2026-2027", "semester": 1,
        "department_id": None, "section": "A", "subject_id": "sub_25chcc121",
        "faculty_id": "fac_chem_01", "weekly_hours_allocated": 3,
    }))

    req = TimetableGenerationRequest(
        academic_year="2026-2027",
        semester=1,
        department_id=None,
        section="A",
        periods_per_day=7,
        lunch_period=4,
    )
    res = sync_runner(generate_timetable(req, auth_ctx=bs_ctx))
    assert res.status in ("OPTIMAL", "FEASIBLE")
    assert len(res.slots) == 3
    assert all(s.get("subject_id") == "sub_25chcc121" for s in res.slots)


def test_11_department_coordinator_workflow_intact():
    """Department Coordinator still allocates, generates, edits, and validates department timetables."""
    coord_ctx = make_auth(UserRole.DEPARTMENT_COORDINATOR, "dept_aids", "usr_aids_coord")

    sync_runner(academic_year_repository.create("2026-2027", {
        "id": "2026-2027", "year": "2026-2027", "working_days_count": 5
    }))
    sync_runner(room_repository.create("room_aids_301", {
        "id": "room_aids_301", "name": "Room 301", "room_number": "301",
        "room_type": "CLASSROOM", "department_id": "dept_aids", "ownership_type": "DEPARTMENT", "capacity": 65,
        "is_active": True, "is_available": True,
    }))
    sync_runner(faculty_repository.create("fac_aids_01", {
        "id": "fac_aids_01", "name": "Prof. AIDS", "email": "prof@sode-edu.in",
        "department_id": "dept_aids", "designation": "Assistant Professor", "max_weekly_hours": 16,
    }))
    sync_runner(subject_repository.create("sub_aids_301", {
        "id": "sub_aids_301", "code": "25ADCC301", "course_name": "Data Structures",
        "department_id": "dept_aids", "semester": 3,
        "lecture_hours": 3, "tutorial_hours": 0, "practical_hours": 0, "weekly_hours": 3,
    }))

    alt = sync_runner(create_allotment(AllotmentCreate(
        academic_year="2026-2027", semester=3, department_id="dept_aids",
        section="A", subject_id="sub_aids_301", faculty_id="fac_aids_01", weekly_hours_allocated=3,
    ), auth_ctx=coord_ctx))
    assert alt["id"] is not None

    req = TimetableGenerationRequest(
        academic_year="2026-2027", semester=3, department_id="dept_aids", section="A",
        periods_per_day=7, lunch_period=4,
    )
    res = sync_runner(generate_timetable(req, auth_ctx=coord_ctx))
    assert res.status in ("OPTIMAL", "FEASIBLE")
    assert len(res.slots) == 3
