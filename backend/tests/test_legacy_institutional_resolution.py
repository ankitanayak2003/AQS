import asyncio
import pytest
from fastapi import HTTPException

from app.core.cache import cache_manager
from app.core.dependencies import AuthContext
from app.core.firebase import firebase_manager
from app.models.entities import DayOfWeek, UserRole
from app.repositories import (
    allotment_repository,
    faculty_repository,
    lab_repository,
    room_repository,
    subject_repository,
    timetable_repository,
    timetable_slot_repository,
)
from app.routers.timetables import generate_timetable
from app.schemas.entities import TimetableGenerationRequest
from tests.mock_firestore import MockFirestoreClient


@pytest.fixture(autouse=True)
def _isolated_mock_db():
    cache_manager._mem_gen_locks.clear()
    db = MockFirestoreClient()
    firebase_manager._db = db
    firebase_manager._is_initialized = True
    yield db
    cache_manager._mem_gen_locks.clear()


def _bs_auth() -> AuthContext:
    return AuthContext(
        uid="usr_bs_coord",
        email="bs@sode-edu.in",
        role=UserRole.BASIC_SCIENCE_COORDINATOR,
        department_id="dept_chemistry",
        is_active=True,
        is_authenticated=True,
    )


def _seed_section_d_generation_scope():
    asyncio.run(faculty_repository.create("fac_chem_1", {
        "id": "fac_chem_1",
        "name": "Dr. Chemistry One",
        "email": "chem1@sode-edu.in",
        "department_id": "dept_chemistry",
        "designation": "Associate Professor",
        "max_weekly_hours": 16,
    }))
    asyncio.run(subject_repository.create("sub_chem_101", {
        "id": "sub_chem_101",
        "code": "25CHCC121",
        "course_code": "25CHCC121",
        "name": "Applied Chemistry",
        "course_name": "Applied Chemistry",
        "course_type": "THEORY",
        "department_id": "dept_chemistry",
        "semester": 1,
        "cycle": "Chemistry",
        "credits": 5,
        "lecture_hours": 5,
        "practical_hours": 0,
        "is_lab": False,
    }))
    asyncio.run(allotment_repository.create("alt_secd_chem", {
        "id": "alt_secd_chem",
        "academic_year": "2026-2027",
        "semester": 1,
        "department_id": None,
        "cycle": "Chemistry",
        "subject_id": "sub_chem_101",
        "faculty_id": "fac_chem_1",
        "section": "D",
        "weekly_hours_allocated": 5,
    }))
    asyncio.run(room_repository.create("room_lh_c", {
        "id": "room_lh_c",
        "name": "LH-103",
        "room_number": "103",
        "room_type": "CLASSROOM",
        "capacity": 70,
        "is_active": True,
        "is_available": True,
        "department_id": None,
    }))
    asyncio.run(room_repository.create("room_lh_d", {
        "id": "room_lh_d",
        "name": "LH-104",
        "room_number": "104",
        "room_type": "CLASSROOM",
        "capacity": 70,
        "is_active": True,
        "is_available": True,
        "department_id": None,
    }))
    asyncio.run(lab_repository.create("lab_chem_1", {
        "id": "lab_chem_1",
        "name": "Chemistry Lab",
        "lab_code": "CL1",
        "room_number": "F105",
        "capacity": 35,
        "is_active": True,
        "is_available": True,
        "department_id": "dept_chemistry",
    }))


def test_external_secc_mmm_nss_and_legacy_aliases_generate_cleanly(_isolated_mock_db):
    _seed_section_d_generation_scope()

    # External draft timetable: tt_2026_2027_firstyear_sem1_secc
    _isolated_mock_db.collection("timetables").document("tt_2026_2027_firstyear_sem1_secc").set({
        "id": "tt_2026_2027_firstyear_sem1_secc",
        "academic_year": "2026-2027",
        "semester": 1,
        "department_id": None,
        "cycle": "Chemistry",
        "section": "C",
        "status": "DRAFT",
        "is_active": True,
        "fixed_classroom_id": "classroom_firstyear_year1_section_c",
    })
    # External Saturday P4 MMM with Class Mentor + Chemistry Classroom placeholder
    _isolated_mock_db.collection("timetableSlots").document("slot_secc_sat_p4_mmm").set({
        "id": "slot_secc_sat_p4_mmm",
        "timetable_id": "tt_2026_2027_firstyear_sem1_secc",
        "day": "Saturday",
        "slot_number": 4,
        "duration_slots": 1,
        "subject_id": "inst_mmm",
        "subject_code": "MMM",
        "subject_name": "MMM – Mentor Mentee Meeting",
        "session_type": None,
        "faculty_id": None,
        "faculty_name": "Class Mentor",
        "room_id": None,
        "room_name": "Chemistry Classroom",
        "lab_id": None,
        "is_lab": False,
    })
    # External Tuesday P6-P7 NSS with NSS Coordinator + fixed classroom
    _isolated_mock_db.collection("timetableSlots").document("slot_secc_tue_p6_nss").set({
        "id": "slot_secc_tue_p6_nss",
        "timetable_id": "tt_2026_2027_firstyear_sem1_secc",
        "day": "Tuesday",
        "slot_number": 6,
        "duration_slots": 2,
        "subject_id": "inst_nss",
        "subject_code": "NSS",
        "subject_name": "NSS – National Service Scheme",
        "session_type": None,
        "faculty_id": None,
        "faculty_name": "NSS Coordinator",
        "room_id": "classroom_firstyear_year1_section_c",
        "room_name": "Provisional Classroom (FIRST YEAR Sem 1 Sec C)",
        "lab_id": None,
        "is_lab": False,
    })
    # External legacy alias slot (by faculty_name & room_name only)
    _isolated_mock_db.collection("timetableSlots").document("slot_secc_mon_p1_legacy").set({
        "id": "slot_secc_mon_p1_legacy",
        "timetable_id": "tt_2026_2027_firstyear_sem1_secc",
        "day": "MONDAY",
        "slot_number": 1,
        "duration_slots": 1,
        "subject_id": "sub_chem_101",
        "faculty_id": None,
        "faculty_name": "Dr. Chemistry One",
        "room_id": None,
        "room_name": "LH-103",
        "is_lab": False,
    })

    req = TimetableGenerationRequest(
        academic_year="2026-2027",
        semester=1,
        department_id=None,
        cycle="Chemistry",
        section="D",
        working_days_count=6,
        periods_per_day=7,
        lunch_period=5,
        batch_count=1,
        student_count=60,
        max_solve_time_seconds=10.0,
    )
    resp = asyncio.run(generate_timetable(req, auth_ctx=_bs_auth()))
    assert resp.status in ("OPTIMAL", "FEASIBLE")

    # Monday P1 must not double-book Dr. Chemistry One or LH-104
    mon_p1 = [s for s in resp.slots if s.get("day") == "MONDAY" and int(s.get("slot_number", 0)) == 1]
    assert all(s.get("faculty_id") != "fac_chem_1" for s in mon_p1)

    # Saturday P4 MMM is scheduled for Section D
    sat_p4 = [s for s in resp.slots if s.get("day") == "SATURDAY" and int(s.get("slot_number", 0)) == 4]
    assert len(sat_p4) == 1
    assert sat_p4[0]["subject_id"] == "inst_mmm"

    # Tuesday P6-P7 NSS is scheduled as a classroom reservation, not a lab
    tue_nss = [s for s in resp.slots if s.get("subject_id") == "inst_nss"]
    assert len(tue_nss) == 1
    assert tue_nss[0]["day"] == "TUESDAY"
    assert tue_nss[0]["slot_number"] == 6
    assert tue_nss[0]["duration_slots"] == 2
    assert tue_nss[0]["lab_id"] is None
    assert tue_nss[0]["is_lab"] is False

    # External draft slots in Section C remain untouched
    secc_slots = asyncio.run(
        timetable_slot_repository.list_all_paginated(
            filters={"timetable_id": "tt_2026_2027_firstyear_sem1_secc"}
        )
    )
    assert len(secc_slots) == 3


def test_unrelated_unresolved_identities_still_fail_safely():
    _seed_section_d_generation_scope()

    asyncio.run(timetable_repository.create("tt_2026_2027_firstyear_sem1_secc", {
        "id": "tt_2026_2027_firstyear_sem1_secc",
        "academic_year": "2026-2027",
        "semester": 1,
        "department_id": None,
        "cycle": "Chemistry",
        "section": "C",
        "status": "DRAFT",
        "is_active": True,
    }))
    asyncio.run(timetable_slot_repository.create("slot_secc_bad_legacy", {
        "id": "slot_secc_bad_legacy",
        "timetable_id": "tt_2026_2027_firstyear_sem1_secc",
        "day": "WEDNESDAY",
        "slot_number": 2,
        "duration_slots": 1,
        "subject_id": "sub_chem_101",
        "faculty_id": None,
        "faculty_name": "Unknown External Lecturer",
        "room_id": None,
        "room_name": "Unknown Legacy Hall",
        "is_lab": False,
    }))

    req = TimetableGenerationRequest(
        academic_year="2026-2027",
        semester=1,
        department_id=None,
        cycle="Chemistry",
        section="D",
        working_days_count=6,
        periods_per_day=7,
        lunch_period=5,
        batch_count=1,
        student_count=60,
        max_solve_time_seconds=10.0,
    )
    with pytest.raises(HTTPException) as exc_info:
        asyncio.run(generate_timetable(req, auth_ctx=_bs_auth()))
    assert exc_info.value.status_code == 422
    unresolved = exc_info.value.detail["unresolved_legacy_resources"]
    raw_vals = {item["raw_value"] for item in unresolved}
    assert "Unknown External Lecturer" in raw_vals
    assert "Unknown Legacy Hall" in raw_vals
