import asyncio
import pytest

from app.core.exceptions import RelationshipValidationError
from app.core.firebase import firebase_manager
from app.models.entities import (
    DayOfWeek,
    FacultyProfile,
    Lab,
    Room,
    Subject,
    TimetableSlot,
)
from app.repositories import timetable_repository
from app.schemas.entities import TimetableGenerationRequest
from app.services.solver import TimetableSolverEngine
from app.services.validator import schedule_validator
from tests.mock_firestore import MockFirestoreClient


@pytest.fixture(autouse=True)
def _isolated_mock_db():
    db = MockFirestoreClient()
    firebase_manager._db = db
    firebase_manager._is_initialized = True
    yield db


def _base_entities():
    fac_t = FacultyProfile(
        id="fac_t1",
        name="Prof. Theory",
        email="t1@sode-edu.in",
        department_id="dept_firstyear",
        designation="Assistant Professor",
    )
    fac_l = FacultyProfile(
        id="fac_l1",
        name="Prof. Lab",
        email="l1@sode-edu.in",
        department_id="dept_firstyear",
        designation="Assistant Professor",
    )
    fac_nss = FacultyProfile(
        id="fac_nss1",
        name="Prof. NSS",
        email="nss@sode-edu.in",
        department_id="dept_firstyear",
        designation="Assistant Professor",
    )
    room = Room(
        id="room_lh101",
        name="LH-101",
        room_number="101",
        capacity=70,
        department_id="dept_firstyear",
    )
    lab = Lab(
        id="lab_f103",
        name="CAED Lab (F103)",
        room_number="F103",
        capacity=35,
        department_id="dept_firstyear",
    )
    sub_theory = Subject(
        id="sub_math",
        course_code="25MACC11",
        course_name="Engineering Mathematics",
        department_id="dept_firstyear",
        semester=1,
        lecture_hours=4,
        practical_hours=0,
        weekly_hours=4,
        is_lab=False,
    )
    sub_caed = Subject(
        id="sub_caed",
        course_code="25MECC13",
        course_name="Computer Aided Engineering Drawing (CAED)",
        department_id="dept_firstyear",
        semester=1,
        lecture_hours=0,
        practical_hours=2,
        weekly_hours=2,
        is_lab=True,
        course_type="PCCL",
    )
    return [fac_t, fac_l, fac_nss], [room], [lab], [sub_theory, sub_caed]


def test_saturday_p1_to_p3_allowed_p4_mmm_only_p5_to_p7_empty():
    facs, rooms, labs, subs = _base_entities()
    solver = TimetableSolverEngine()
    req = TimetableGenerationRequest(
        academic_year="2026-2027",
        semester=1,
        department_id="dept_firstyear",
        section="A",
        working_days_count=6,
        periods_per_day=7,
        lunch_period=5,
        batch_count=1,
        student_count=30,
        max_solve_time_seconds=10.0,
    )
    mmm_lock = {
        "id": "slot_mmm_sat_p4",
        "day": "SATURDAY",
        "slot_number": 4,
        "duration_slots": 1,
        "subject_id": "inst_mmm",
        "subject_code": "MMM",
        "subject_name": "MMM – Mentor Mentee Meeting",
        "session_type": "INSTITUTIONAL",
        "faculty_id": "fac_unassigned",
    }
    nss_lock = {
        "id": "slot_nss_tue_p6",
        "day": "TUESDAY",
        "slot_number": 6,
        "duration_slots": 2,
        "subject_id": "inst_nss",
        "subject_code": "NSS",
        "subject_name": "NSS – National Service Scheme",
        "session_type": "NSS",
        "faculty_id": "fac_unassigned",
        "room_id": "room_lh101",
        "is_lab": False,
        "lab_id": None,
    }
    allots = [
        {"subject_id": "sub_math", "faculty_id": "fac_t1", "weekly_hours": 4},
        {"subject_id": "sub_caed", "faculty_id": "fac_l1", "weekly_hours": 2},
    ]
    resp = solver.solve(
        request=req,
        subjects=subs,
        allotments=allots,
        faculty_profiles={f.id: f for f in facs},
        rooms=rooms,
        labs=labs,
        institutional_locked_slots=[mmm_lock, nss_lock],
    )
    assert resp.status in ("OPTIMAL", "FEASIBLE")

    sat_slots = [s for s in resp.slots if str(s.get("day")).upper() == "SATURDAY"]
    sat_p4 = [s for s in sat_slots if int(s.get("slot_number", 0)) == 4]
    assert len(sat_p4) == 1
    assert sat_p4[0]["subject_id"] == "inst_mmm"
    for s in sat_slots:
        p_start = int(s.get("slot_number", 0))
        dur = int(s.get("duration_slots", 1) or 1)
        for occ_p in range(p_start, p_start + dur):
            assert occ_p <= 4
            if occ_p == 4:
                assert s["subject_id"] == "inst_mmm"

    # CAED must occupy exactly 2 consecutive periods (not 3)
    caed_slots = sorted(
        [s for s in resp.slots if s.get("subject_id") == "sub_caed"],
        key=lambda x: (str(x.get("day")), int(x.get("slot_number", 0))),
    )
    assert len(caed_slots) == 2
    assert caed_slots[0]["day"] == caed_slots[1]["day"]
    assert int(caed_slots[1]["slot_number"]) == int(caed_slots[0]["slot_number"]) + 1

    # NSS must remain classroom-based on Tuesday P6-P7
    nss_slots = [s for s in resp.slots if s.get("subject_id") == "inst_nss"]
    assert len(nss_slots) == 1
    assert nss_slots[0]["day"] == "TUESDAY"
    assert nss_slots[0]["slot_number"] == 6
    assert nss_slots[0]["duration_slots"] == 2
    assert nss_slots[0]["lab_id"] is None
    assert nss_slots[0]["is_lab"] is False


def test_validator_rejects_saturday_p4_non_mmm_p5_and_3_period_caed():
    facs, rooms, labs, subs = _base_entities()
    subs_map = {s.id: s for s in subs}
    fac_map = {f.id: f for f in facs}
    rooms_map = {r.id: r for r in rooms}
    labs_map = {l.id: l for l in labs}

    bad_sat_p4 = TimetableSlot(
        id="s_sat_p4",
        timetable_id="tt_1",
        day=DayOfWeek.SATURDAY,
        slot_number=4,
        start_time="12:05",
        end_time="13:00",
        subject_id="sub_math",
        faculty_id="fac_t1",
        room_id="room_lh101",
    )
    bad_sat_p5 = TimetableSlot(
        id="s_sat_p5",
        timetable_id="tt_1",
        day=DayOfWeek.SATURDAY,
        slot_number=5,
        start_time="13:55",
        end_time="14:50",
        subject_id="sub_math",
        faculty_id="fac_t1",
        room_id="room_lh101",
    )
    bad_caed_3p = TimetableSlot(
        id="s_caed_3p",
        timetable_id="tt_1",
        day=DayOfWeek.MONDAY,
        slot_number=5,
        duration_slots=3,
        start_time="13:55",
        end_time="16:45",
        subject_id="sub_caed",
        faculty_id="fac_l1",
        lab_id="lab_f103",
        is_lab=True,
        batch="B1",
        session_type="LAB",
    )
    res = schedule_validator.validate_slots(
        slots=[bad_sat_p4, bad_sat_p5, bad_caed_3p],
        subjects_map=subs_map,
        faculty_map=fac_map,
        rooms_map=rooms_map,
        labs_map=labs_map,
        lunch_period=5,
    )
    assert not res.is_valid
    clash_types = {c["type"] for c in res.clashes}
    assert "SATURDAY_AFTERNOON_VIOLATION" in clash_types
    assert "INVALID_LAB_DURATION" in clash_types


def test_draft_save_rejects_3_period_caed_and_saturday_p4_non_mmm():
    tt_meta = {
        "id": "tt_2026_2027_firstyear_sem1_seca",
        "academic_year": "2026-2027",
        "semester": 1,
        "department_id": None,
        "section": "A",
        "cycle": "PHYSICS",
    }
    with pytest.raises(RelationshipValidationError, match="2 consecutive periods"):
        asyncio.run(
            timetable_repository.save_draft_placements(
                timetable_id="tt_2026_2027_firstyear_sem1_seca",
                timetable_data=tt_meta,
                placements=[
                    {
                        "day": "MONDAY",
                        "start_period": 5,
                        "duration": 3,
                        "subject_id": "sub_caed",
                        "subject_code": "25MECC13",
                        "subject_name": "CAED",
                        "faculty_id": "fac_l1",
                        "lab_id": "lab_f103",
                        "is_lab": True,
                    }
                ],
            )
        )

    with pytest.raises(RelationshipValidationError, match="Saturday Period 4"):
        asyncio.run(
            timetable_repository.save_draft_placements(
                timetable_id="tt_2026_2027_firstyear_sem1_seca",
                timetable_data=tt_meta,
                placements=[
                    {
                        "day": "SATURDAY",
                        "start_period": 4,
                        "duration": 1,
                        "subject_id": "sub_math",
                        "subject_code": "25MACC11",
                        "subject_name": "Mathematics",
                        "faculty_id": "fac_t1",
                        "room_id": "room_lh101",
                    }
                ],
            )
        )
