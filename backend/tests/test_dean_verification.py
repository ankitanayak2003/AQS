
"""
Mandatory Integration & Security Tests for Dean Final Timetable Verification Page.

Covers all Section 11 requirements:
1. Dean access to read-only verification snapshot, timetables, faculty schedules,
   facility utilization, and verification report.
2. Lifecycle enforcement: only FINALIZED and PUBLISHED timetables are shown;
   DRAFT and LOCKED timetables are strictly excluded.
3. Inclusion of Basic Science (Physics/Chemistry cycles) and Engineering departments.
4. Dynamic filtering by academic_year, semester, department_id, and section.
5. Cross-department faculty timetable & workload computation.
6. Classroom and laboratory utilization & available periods calculation.
7. B1/B2 lab batch separation and 2-period laboratory blocks.
8. Conflict detection (faculty double-booking & lab overlap, classroom double-booking,
   laboratory simultaneous allocation) vs consistency/incomplete data detection
   (missing subject/faculty/facility, inconsistent batch, empty timetable).
9. Graceful resilience when referenced Firestore docs are missing/deleted.
10. Strict read-only enforcement on Dean endpoints & coordinator/faculty isolation.
"""

import pytest
from fastapi import HTTPException

from tests.mock_firestore import MockFirestoreClient
from tests.test_generation_pipeline_fixes import sync_runner
from app.core.firebase import firebase_manager
from app.core.cache import cache_manager
from app.core.dependencies import AuthContext
from app.models.entities import TimetableStatus, UserRole
from app.repositories import (
    department_repository,
    faculty_repository,
    lab_repository,
    room_repository,
    subject_repository,
    timetable_repository,
    timetable_slot_repository,
)
from app.routers.dean_verification import (
    get_dean_verification_report,
    get_dean_verification_snapshot,
    get_dean_verification_summary,
    list_facility_utilization_for_dean,
    list_faculty_schedules_for_dean,
    list_finalized_timetables_for_dean,
    router as dean_verification_router,
)
from app.routers.timetables import TimetableUpdate, update_timetable
from app.routers.timetable_slots import create_timetable_slot
from app.schemas.entities import TimetableSlotCreate


@pytest.fixture(autouse=True)
def mock_db_isolation(monkeypatch):
    client = MockFirestoreClient()
    monkeypatch.setattr(firebase_manager, "get_db", lambda: client)
    monkeypatch.setattr(firebase_manager, "_is_initialized", True)
    monkeypatch.setattr(firebase_manager, "_db", client)
    sync_runner(cache_manager._memory_cache.clear())
    monkeypatch.setattr(cache_manager, "_is_redis_ready", False)
    return client


def _dean_ctx() -> AuthContext:
    return AuthContext(
        uid="dean_uid_01",
        email="dean@smvitm.edu.in",
        role=UserRole.DEAN,
        assigned_roles=[UserRole.DEAN.value],
        department_id=None,
        is_active=True,
        is_authenticated=True,
    )


def _seed_institutional_fixture(db):
    async def _seed():
        await department_repository.create("dept_aids", {
            "id": "dept_aids",
            "name": "Artificial Intelligence & Data Science",
            "code": "AIDS",
        })
        await department_repository.create("dept_cse", {
            "id": "dept_cse",
            "name": "Computer Science & Engineering",
            "code": "CSE",
        })
        await department_repository.create("dept_math", {
            "id": "dept_math",
            "name": "Mathematics",
            "code": "MATH",
        })

        # Subjects
        await subject_repository.create("sub_ds", {
            "id": "sub_ds",
            "course_code": "25CSCC350",
            "course_name": "Data Structures",
            "department_id": "dept_aids",
            "semester": 3,
            "subject_type": "THEORY",
        })
        await subject_repository.create("sub_dslab", {
            "id": "sub_dslab",
            "course_code": "25CSCL360",
            "course_name": "Data Structures Lab",
            "department_id": "dept_aids",
            "semester": 3,
            "subject_type": "LAB",
        })
        await subject_repository.create("sub_math1", {
            "id": "sub_math1",
            "course_code": "25MAT11",
            "course_name": "Engineering Mathematics I",
            "department_id": "dept_math",
            "semester": 1,
            "subject_type": "THEORY",
        })
        await subject_repository.create("sub_phy1", {
            "id": "sub_phy1",
            "course_code": "25PHY12",
            "course_name": "Applied Physics for CSE Stream",
            "department_id": None,
            "semester": 1,
            "subject_type": "THEORY",
        })

        # Faculty
        await faculty_repository.create("fac_math_01", {
            "id": "fac_math_01",
            "name": "Dr. Lolita Priya",
            "designation": "Associate Professor",
            "department_id": "dept_math",
            "email": "lolita@smvitm.edu.in",
        })
        await faculty_repository.create("fac_aids_01", {
            "id": "fac_aids_01",
            "name": "Dr. Deepika B V",
            "designation": "Assistant Professor",
            "department_id": "dept_aids",
            "email": "deepika@smvitm.edu.in",
        })
        await faculty_repository.create("fac_aids_02", {
            "id": "fac_aids_02",
            "name": "Ms. Shalaka",
            "designation": "Assistant Professor",
            "department_id": "dept_aids",
            "email": "shalaka@smvitm.edu.in",
        })

        # Classrooms & Labs
        await room_repository.create("room_ab04", {
            "id": "room_ab04",
            "name": "Lecture Hall AB04",
            "room_number": "AB04",
            "room_type": "CLASSROOM",
            "department_id": "dept_aids",
            "capacity": 60,
        })
        await room_repository.create("room_phy101", {
            "id": "room_phy101",
            "name": "First Year Hall 101",
            "room_number": "101",
            "room_type": "CLASSROOM",
            "department_id": None,
            "capacity": 60,
        })
        await lab_repository.create("lab_ai", {
            "id": "lab_ai",
            "name": "AI & Data Analytics Lab",
            "room_no": "F103",
            "department_id": "dept_aids",
            "capacity": 30,
        })
        await lab_repository.create("lab_core", {
            "id": "lab_core",
            "name": "Core Computing Lab",
            "room_no": "F104",
            "department_id": "dept_cse",
            "capacity": 30,
        })

        # Timetables covering DRAFT -> PUBLISHED / FINALIZED, plus DRAFT and LOCKED
        await timetable_repository.create("tt_aids_pub", {
            "id": "tt_aids_pub",
            "academic_year": "2026-2027",
            "semester": 3,
            "semester_type": "ODD",
            "department_id": "dept_aids",
            "section": "A",
            "status": TimetableStatus.DRAFT.value,
            "updated_at": "2026-12-08T10:00:00Z",
        })
        await timetable_repository.create("tt_phy_fin", {
            "id": "tt_phy_fin",
            "academic_year": "2026-2027",
            "semester": 1,
            "semester_type": "ODD",
            "department_id": None,
            "cycle": "Physics Cycle",
            "section": "A",
            "status": TimetableStatus.FINALIZED.value,
            "updated_at": "2026-12-08T11:00:00Z",
        })
        await timetable_repository.create("tt_cse_draft", {
            "id": "tt_cse_draft",
            "academic_year": "2026-2027",
            "semester": 3,
            "semester_type": "ODD",
            "department_id": "dept_cse",
            "section": "A",
            "status": TimetableStatus.DRAFT.value,
        })
        await timetable_repository.create("tt_cse_locked", {
            "id": "tt_cse_locked",
            "academic_year": "2026-2027",
            "semester": 5,
            "semester_type": "ODD",
            "department_id": "dept_cse",
            "section": "B",
            # Simulate a legacy historical LOCKED doc in Firestore (must still be excluded)
            "status": "LOCKED",
        })

        # Finalized slots:
        # 1) AIDS theory P1 Monday (cross-dept faculty Dr. Lolita)
        await timetable_slot_repository.create("s_aids_mon_1", {
            "id": "s_aids_mon_1",
            "timetable_id": "tt_aids_pub",
            "day": "Monday",
            "slot_number": 1,
            "period": 1,
            "duration_slots": 1,
            "subject_id": "sub_math1",
            "faculty_id": "fac_math_01",
            "room_id": "room_ab04",
            "is_lab": False,
        })
        # 2) Basic Science Physics theory P2 Monday (Dr. Lolita teaches across AIDS & BS)
        await timetable_slot_repository.create("s_phy_mon_2", {
            "id": "s_phy_mon_2",
            "timetable_id": "tt_phy_fin",
            "day": "Monday",
            "slot_number": 2,
            "period": 2,
            "duration_slots": 1,
            "subject_id": "sub_math1",
            "faculty_id": "fac_math_01",
            "room_id": "room_phy101",
            "is_lab": False,
        })
        # 3) AIDS Lab B1 & B2 parallel 2-period practical on Thursday P1-P2
        await timetable_slot_repository.create("s_aids_thu_b1", {
            "id": "s_aids_thu_b1",
            "timetable_id": "tt_aids_pub",
            "day": "Thursday",
            "slot_number": 1,
            "period": 1,
            "duration_slots": 2,
            "subject_id": "sub_dslab",
            "faculty_id": "fac_aids_01",
            "lab_id": "lab_ai",
            "is_lab": True,
            "batch": "B1",
        })
        await timetable_slot_repository.create("s_aids_thu_b2", {
            "id": "s_aids_thu_b2",
            "timetable_id": "tt_aids_pub",
            "day": "Thursday",
            "slot_number": 1,
            "period": 1,
            "duration_slots": 2,
            "subject_id": "sub_dslab",
            "faculty_id": "fac_aids_02",
            "lab_id": "lab_core",
            "is_lab": True,
            "batch": "B2",
        })
        # Promote AIDS timetable to PUBLISHED after slots are placed
        await timetable_repository.update("tt_aids_pub", {
            "status": TimetableStatus.PUBLISHED.value,
        })

    sync_runner(_seed())

    # 4) Seed Draft colliding slot directly into mock Firestore
    # (verifies draft clashes do not leak into finalized verification report)
    db.collection("timetableSlots").document("s_draft_leak").set({
        "id": "s_draft_leak",
        "timetable_id": "tt_cse_draft",
        "day": "Monday",
        "slot_number": 1,
        "period": 1,
        "duration_slots": 1,
        "subject_id": "sub_ds",
        "faculty_id": "fac_math_01",
        "room_id": "room_ab04",
    })


def test_lifecycle_filtering_excludes_draft_and_locked(mock_db_isolation):
    _seed_institutional_fixture(mock_db_isolation)
    dean = _dean_ctx()

    snapshot = sync_runner(get_dean_verification_snapshot(auth_ctx=dean))
    tt_ids = {t["id"] for t in snapshot["timetables"]}

    assert tt_ids == {"tt_aids_pub", "tt_phy_fin"}
    assert "tt_cse_draft" not in tt_ids
    assert "tt_cse_locked" not in tt_ids

    # Draft collision on Monday P1 must NOT trigger any false conflict
    assert snapshot["verification_report"]["overall_status"] == "VERIFIED_CLEAN"
    assert snapshot["verification_report"]["summary"]["total_conflicts"] == 0


def test_dynamic_summary_and_filters_for_basic_science_and_departments(mock_db_isolation):
    _seed_institutional_fixture(mock_db_isolation)
    dean = _dean_ctx()

    summary = sync_runner(get_dean_verification_summary(auth_ctx=dean))
    assert summary["finalized_timetables_count"] == 2
    assert summary["departments_represented_count"] == 2
    assert summary["faculty_represented_count"] == 3
    assert summary["classrooms_utilized_count"] == 2
    assert summary["labs_utilized_count"] == 2
    # Monday P1 (AIDS) + Monday P2 (PHY) + Thursday P1 & P2 (AIDS) = 4 distinct section period slots
    assert summary["total_scheduled_periods"] == 4

    # Filter specifically for Basic Science Physics Cycle
    bs_tts = sync_runner(
        list_finalized_timetables_for_dean(department_id="BASIC_SCIENCE", auth_ctx=dean)
    )
    assert len(bs_tts) == 1
    assert bs_tts[0]["cycle"] == "Physics Cycle"
    assert bs_tts[0]["department_name"] == "Basic Science & Foundational Engineering"

    # Filter AIDS semester 3 section A
    aids_tts = sync_runner(
        list_finalized_timetables_for_dean(
            academic_year="2026-2027",
            semester=3,
            department_id="dept_aids",
            section="A",
            auth_ctx=dean,
        )
    )
    assert len(aids_tts) == 1
    assert aids_tts[0]["id"] == "tt_aids_pub"


def test_b1_b2_batches_and_cross_department_faculty_workload(mock_db_isolation):
    _seed_institutional_fixture(mock_db_isolation)
    dean = _dean_ctx()

    # Check B1 & B2 lab slots remain separate with duration 2
    tts = sync_runner(
        list_finalized_timetables_for_dean(department_id="dept_aids", auth_ctx=dean)
    )
    lab_slots = [s for s in tts[0]["slots"] if s["is_lab"]]
    assert len(lab_slots) == 2
    assert {s["batch"] for s in lab_slots} == {"B1", "B2"}
    assert all(s["duration"] == 2 for s in lab_slots)
    assert {s["facility_id"] for s in lab_slots} == {"lab_ai", "lab_core"}

    # Check Dr. Lolita Priya across AIDS + Basic Science (1h + 1h = 2h teaching)
    fac_list = sync_runner(
        list_faculty_schedules_for_dean(faculty_id="fac_math_01", auth_ctx=dean)
    )
    assert len(fac_list) == 1
    lolita = fac_list[0]
    assert len(lolita["slots"]) == 2
    assert {s["department_id"] for s in lolita["slots"]} == {"dept_aids", "BASIC_SCIENCE"}
    assert lolita["workload"]["teaching_workload"] == 2.0
    assert lolita["workload"]["max_allowed_hours"] == 14  # Associate Professor


def test_classroom_and_laboratory_utilization_and_available_periods(mock_db_isolation):
    _seed_institutional_fixture(mock_db_isolation)
    dean = _dean_ctx()

    labs = sync_runner(
        list_facility_utilization_for_dean(facility_type="LABORATORY", auth_ctx=dean)
    )
    ai_lab = next(r for r in labs if r["facility_id"] == "lab_ai")
    assert ai_lab["occupied_periods_by_day"]["Thursday"] == [1, 2]
    assert ai_lab["available_periods_by_day"]["Thursday"] == [3, 4, 5, 6, 7]
    assert ai_lab["occupied_period_count"] == 2

    rooms = sync_runner(
        list_facility_utilization_for_dean(facility_type="CLASSROOM", auth_ctx=dean)
    )
    ab04 = next(r for r in rooms if r["facility_id"] == "room_ab04")
    assert ab04["occupied_periods_by_day"]["Monday"] == [1]
    assert ab04["occupied_period_count"] == 1


def test_verification_report_detects_conflicts_and_missing_data_without_mutation(mock_db_isolation):
    _seed_institutional_fixture(mock_db_isolation)
    dean = _dean_ctx()

    # Add a finalized CSE timetable containing:
    # 1) Faculty lab overlap conflict with Dr. Deepika on Thursday Period 2 (overlaps lab P1-P2!)
    # 2) Classroom conflict with room_ab04 on Monday Period 1
    # 3) Laboratory conflict on lab_ai Thursday Period 2
    # 4) Missing subject & deleted faculty resilience case (seeded directly as raw docs)
    db = mock_db_isolation
    db.collection("timetables").document("tt_cse_pub").set({
        "id": "tt_cse_pub",
        "academic_year": "2026-2027",
        "semester": 3,
        "semester_type": "ODD",
        "department_id": "dept_cse",
        "section": "A",
        "status": TimetableStatus.PUBLISHED.value,
    })
    db.collection("timetableSlots").document("c_room_missing_fac").set({
        "id": "c_room_missing_fac",
        "timetable_id": "tt_cse_pub",
        "day": "Monday",
        "period": 1,
        "duration_slots": 1,
        "subject_id": "sub_ds",
        "faculty_id": "deleted_fac_999",
        "room_id": "room_ab04",
        "is_lab": False,
    })
    db.collection("timetableSlots").document("c_fac_overlap").set({
        "id": "c_fac_overlap",
        "timetable_id": "tt_cse_pub",
        "day": "Thursday",
        "period": 2,
        "duration_slots": 1,
        "subject_id": "deleted_sub_999",
        "faculty_id": "fac_aids_01",
        "room_id": "room_phy101",
        "is_lab": False,
    })
    db.collection("timetableSlots").document("c_lab_clash").set({
        "id": "c_lab_clash",
        "timetable_id": "tt_cse_pub",
        "day": "Thursday",
        "period": 1,
        "duration_slots": 2,
        "subject_id": "sub_dslab",
        "faculty_id": "fac_math_01",
        "lab_id": "lab_ai",
        "is_lab": True,
        "batch": "B1",
    })

    report = sync_runner(get_dean_verification_report(auth_ctx=dean))
    assert report["overall_status"] == "CONFLICTS_DETECTED"
    assert report["summary"]["faculty_conflicts"] >= 1
    assert report["summary"]["classroom_conflicts"] >= 1
    assert report["summary"]["laboratory_conflicts"] >= 1
    assert report["summary"]["missing_faculty_count"] >= 1
    assert report["summary"]["missing_subject_count"] >= 1

    # Ensure zero mutation happened during verification
    all_slots = sync_runner(timetable_slot_repository.list_all(limit=100))
    assert any(s["id"] == "c_room_missing_fac" for s in all_slots)


def test_dean_verification_routes_are_strictly_get_and_dean_cannot_mutate(mock_db_isolation):
    # Confirm every route on dean_verification_router accepts ONLY GET
    for route in dean_verification_router.routes:
        methods = getattr(route, "methods", set())
        assert methods == {"GET"}, f"Route {route.path} exposed non-GET methods: {methods}"

    _seed_institutional_fixture(mock_db_isolation)
    dean = _dean_ctx()

    # Dean cannot mutate/publish timetable or create timetable slot
    with pytest.raises(HTTPException) as exc1:
        sync_runner(
            update_timetable(
                "tt_aids_pub",
                TimetableUpdate(status=TimetableStatus.DRAFT),
                auth_ctx=dean,
            )
        )
    assert exc1.value.status_code == 403

    with pytest.raises(HTTPException) as exc2:
        sync_runner(
            create_timetable_slot(
                TimetableSlotCreate(
                    id="forbidden_dean_slot",
                    timetable_id="tt_aids_pub",
                    day="Friday",
                    slot_number=1,
                    start_time="09:00",
                    end_time="09:55",
                    subject_id="sub_ds",
                    faculty_id="fac_aids_01",
                ),
                auth_ctx=dean,
            )
        )
    assert exc2.value.status_code == 403


def test_coordinator_draft_finalized_published_lifecycle_without_locking(mock_db_isolation):
    """
    Verifies revised lifecycle (DRAFT -> FINALIZED -> PUBLISHED) works for coordinators
    with zero LOCKED state, and finalized/published timetables surface on Dean Verification.
    """
    _seed_institutional_fixture(mock_db_isolation)
    dean = _dean_ctx()
    dept_coord = AuthContext(
        uid="coord_cse_01",
        email="coord_cse@smvitm.edu.in",
        role=UserRole.DEPARTMENT_COORDINATOR,
        assigned_roles=[UserRole.DEPARTMENT_COORDINATOR.value],
        department_id="dept_cse",
        is_active=True,
        is_authenticated=True,
    )

    # 1. Timetables in DRAFT are excluded from Dean Verification
    pre = sync_runner(list_finalized_timetables_for_dean(department_id="dept_cse", auth_ctx=dean))
    assert pre == []

    # 2. Coordinator edits DRAFT and transitions directly to FINALIZED without LOCKED
    sync_runner(
        update_timetable(
            "tt_cse_draft",
            TimetableUpdate(status=TimetableStatus.FINALIZED),
            auth_ctx=dept_coord,
        )
    )
    mid = sync_runner(list_finalized_timetables_for_dean(department_id="dept_cse", auth_ctx=dean))
    assert len(mid) == 1
    assert mid[0]["status"] == "FINALIZED"

    # 3. Coordinator publishes finalized timetable directly (DRAFT -> FINALIZED -> PUBLISHED)
    sync_runner(
        update_timetable(
            "tt_cse_draft",
            TimetableUpdate(status=TimetableStatus.PUBLISHED),
            auth_ctx=dept_coord,
        )
    )
    post = sync_runner(list_finalized_timetables_for_dean(department_id="dept_cse", auth_ctx=dean))
    assert len(post) == 1
    assert post[0]["status"] == "PUBLISHED"
