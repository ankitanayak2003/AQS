"""
Phase 3 Regression Tests — Workload Management & Scheduling Engine:
Covers:
1-5.   2-period lab occupancy (2 periods) vs effective workload (1.0h per faculty/co-faculty),
       clashes across both periods, and consistent external lab accounting.
6-10.  Designation targets & hard limits, non-compulsory soft targets,
       institutional duty reduction & non-double-counting.
11-12. Soft 4-credit subject preference (avoid 2nd 4-credit when alternative exists,
       allow when no alternative exists).
13-14. Max 3 theory lecture hours per faculty per day (solver + validator manual edit guard).
15-20. Co-faculty workload recalculation on slot create/update/delete, timetable deletion,
       draft replacement (no double-counting), and semester-isolated cache keys.
"""

from unittest.mock import AsyncMock, patch

from fastapi.testclient import TestClient

from app.core.cache import CacheManager
from app.core.dependencies import AuthContext, get_current_user_context
from app.core.firebase import firebase_manager
from app.main import app
from app.models.entities import (
    DayOfWeek,
    FacultyDesignation,
    FacultyProfile,
    Lab,
    Room,
    Subject,
    SubjectType,
    TimetableSlot,
    UserRole,
)
from app.schemas.entities import TimetableGenerationRequest
from app.services.solver import timetable_solver
from app.services.validator import schedule_validator
from app.services.workload_service import (
    get_designation_max_hours,
    get_designation_min_target_hours,
    get_designation_soft_target_range,
    workload_service,
)
from tests.mock_firestore import MockFirestoreClient


def _seed_mock_db(monkeypatch):
    mock_db = MockFirestoreClient()
    monkeypatch.setattr(firebase_manager, "_db", mock_db)
    monkeypatch.setattr(firebase_manager, "_is_initialized", True)
    return mock_db


def test_01_to_05_two_period_lab_occupancy_vs_effective_workload_and_co_faculty():
    # Two-period lab (2 split slots of duration_slots=1, is_lab=True) with lead + co-faculty
    slots = [
        {"id": "s1", "timetable_id": "tt1", "day": "MONDAY", "slot_number": 1, "duration_slots": 1, "is_lab": True, "lab_id": "lab_1", "faculty_id": "fac_lead", "co_faculty_ids": ["fac_co1", "fac_co2"]},
        {"id": "s2", "timetable_id": "tt1", "day": "MONDAY", "slot_number": 2, "duration_slots": 1, "is_lab": True, "lab_id": "lab_1", "faculty_id": "fac_lead", "co_faculty_ids": ["fac_co1", "fac_co2"]},
    ]
    external = [
        {"id": "ex1", "timetable_id": "tt2", "day": "TUESDAY", "slot_number": 3, "duration_slots": 1, "is_lab": True, "lab_id": "lab_2", "faculty_id": "fac_lead"},
        {"id": "ex2", "timetable_id": "tt2", "day": "TUESDAY", "slot_number": 4, "duration_slots": 1, "is_lab": True, "lab_id": "lab_2", "faculty_id": "fac_lead"},
    ]

    lead_metrics = workload_service.calculate_workload_metrics_sync(
        faculty_id="fac_lead",
        designation="Assistant Professor",
        slots=slots,
        external_slots=external,
    )
    co1_metrics = workload_service.calculate_workload_metrics_sync(
        faculty_id="fac_co1",
        designation="Assistant Professor",
        slots=slots,
    )

    # 2-period local lab (1.0h) + 2-period external lab (1.0h) = 2.0h effective, 4 occupied periods
    assert lead_metrics["total_lab_hours"] == 2.0
    assert lead_metrics["effective_workload_hours"] == 2.0
    assert lead_metrics["occupied_periods"] == 4
    assert lead_metrics["timetable_occupied_periods"] == 4

    # Co-faculty gets full 1.0h effective workload and 2 occupied periods
    assert co1_metrics["total_lab_hours"] == 1.0
    assert co1_metrics["effective_workload_hours"] == 1.0
    assert co1_metrics["occupied_periods"] == 2

    # Validator checks clashes on BOTH periods of a 2-period lab
    s_lab1 = TimetableSlot(
        id="sl1", timetable_id="tt1", subject_id="sub_lab", faculty_id="fac_lead",
        co_faculty_ids=["fac_co1"], lab_id="lab_1", day=DayOfWeek.MONDAY, slot_number=1,
        period=1, start_time="09:00", end_time="11:00", duration_slots=2, is_lab=True, session_type="LAB", batch="B1",
    )
    s_clash_p2 = TimetableSlot(
        id="sl_clash", timetable_id="tt1", subject_id="sub_th", faculty_id="fac_co1",
        room_id="r_101", day=DayOfWeek.MONDAY, slot_number=2,
        period=2, start_time="10:00", end_time="11:00", duration_slots=1, is_lab=False, session_type="THEORY", batch="B2",
    )
    val = schedule_validator.validate_slots(
        slots=[s_lab1, s_clash_p2],
        subjects_map={},
        faculty_map={
            "fac_lead": FacultyProfile(id="fac_lead", name="Lead", email="l@sode-edu.in", department_id="dept_cse"),
            "fac_co1": FacultyProfile(id="fac_co1", name="Co1", email="c1@sode-edu.in", department_id="dept_cse"),
        },
        rooms_map={"r_101": Room(id="r_101", name="101", capacity=60)},
        labs_map={"lab_1": Lab(id="lab_1", name="Lab 1", capacity=30)},
    )
    assert not val.is_valid
    assert any(c["type"] == "FACULTY_DOUBLE_BOOKING" and c["slot_number"] == 2 for c in val.clashes)


def test_06_to_10_designation_targets_hard_limits_and_institutional_duties():
    assert get_designation_soft_target_range("Professor") == (8, 10)
    assert get_designation_max_hours("Professor") == 12
    assert get_designation_soft_target_range("HOD") == (8, 10)
    assert get_designation_max_hours("Head of Department") == 12
    assert get_designation_soft_target_range("Associate Professor") == (12, 14)
    assert get_designation_max_hours("Assoc Prof") == 14
    assert get_designation_soft_target_range("Assistant Professor") == (16, 16)
    assert get_designation_max_hours("Asst Prof") == 16
    assert get_designation_min_target_hours("HOD") == 8

    # Institutional duty reduces available teaching workload without double counting
    duties = [
        {"id": "d1", "faculty_id": "fac_prof", "role_name": "Timetable Coordinator", "duty_hours_per_week": 3.0, "teaching_reduction_hours": 3.0, "is_active": True},
        {"id": "d2", "faculty_id": "fac_other", "role_name": "Other Duty", "duty_hours_per_week": 4.0, "is_active": True},
    ]
    slots = [
        {"id": "s1", "timetable_id": "tt1", "day": "MONDAY", "slot_number": 1, "duration_slots": 1, "is_lab": False, "faculty_id": "fac_prof"},
    ]
    wl = workload_service.calculate_workload_metrics_sync(
        faculty_id="fac_prof",
        designation=FacultyDesignation.PROFESSOR.value,
        slots=slots,
        institutional_duties=duties,
    )
    assert wl["teaching_workload"] == 1.0
    assert wl["institutional_duty_workload"] == 3.0
    assert wl["total_recognized_workload"] == 4.0
    assert wl["target_teaching_workload"] == 9.0
    assert not wl["is_overloaded"]

    # Solver never forces unnecessary subjects just to satisfy soft target & never exceeds hard max
    sub_2h = Subject(
        id="sub_2h", name="Mini Course", subject_code="BCS399", department_id="dept_cse",
        semester=3, credits=2, hours_per_week=2, lecture_hours=2, subject_type=SubjectType.THEORY,
    )
    fac_prof = FacultyProfile(
        id="fac_prof", name="Prof. P", email="p@sode-edu.in", department_id="dept_cse",
        designation=FacultyDesignation.PROFESSOR, max_weekly_hours=12,
    )
    req = TimetableGenerationRequest(academic_year="2026-2027", semester=3, department_id="dept_cse", section="A", dry_run=True)
    res = timetable_solver.solve(
        request=req,
        subjects=[sub_2h],
        allotments=[{"id": "a1", "subject_id": "sub_2h", "faculty_id": "fac_prof", "department_id": "dept_cse", "semester": 3, "section": "A", "academic_year": "2026-2027"}],
        faculty_profiles={"fac_prof": fac_prof},
        rooms=[Room(id="r301", name="301", capacity=60)],
        labs=[],
    )
    assert res.status in ("OPTIMAL", "FEASIBLE")
    assert res.scheduled_session_count == 2


def test_11_and_12_four_credit_subject_soft_preference():
    sub_4a = Subject(id="sub_4a", name="DSA", subject_code="BCS304", department_id="dept_cse", semester=3, credits=4, hours_per_week=3, lecture_hours=3, subject_type=SubjectType.THEORY)
    sub_4b = Subject(id="sub_4b", name="OS", subject_code="BCS303", department_id="dept_cse", semester=3, credits=4, hours_per_week=3, lecture_hours=3, subject_type=SubjectType.THEORY)
    fac_1 = FacultyProfile(id="fac_1", name="Fac 1", email="f1@sode-edu.in", department_id="dept_cse", max_weekly_hours=16)
    fac_2 = FacultyProfile(id="fac_2", name="Fac 2", email="f2@sode-edu.in", department_id="dept_cse", max_weekly_hours=16)
    req = TimetableGenerationRequest(academic_year="2026-2027", semester=3, department_id="dept_cse", section="A", dry_run=True)

    # When fac_2 is an eligible alternative, fac_1 should not take both 4-credit subjects
    res_split = timetable_solver.solve(
        request=req,
        subjects=[sub_4a, sub_4b],
        allotments=[
            {"id": "a1", "subject_id": "sub_4a", "faculty_id": "fac_1", "department_id": "dept_cse", "semester": 3, "section": "A", "academic_year": "2026-2027"},
            {"id": "a2", "subject_id": "sub_4b", "faculty_id": "fac_1", "department_id": "dept_cse", "semester": 3, "section": "A", "academic_year": "2026-2027"},
            {"id": "a3", "subject_id": "sub_4b", "faculty_id": "fac_2", "department_id": "dept_cse", "semester": 3, "section": "A", "academic_year": "2026-2027"},
        ],
        faculty_profiles={"fac_1": fac_1, "fac_2": fac_2},
        rooms=[Room(id="r301", name="301", capacity=60)],
        labs=[],
    )
    assert res_split.status in ("OPTIMAL", "FEASIBLE")
    fac_by_sub = {s["subject_id"]: s["faculty_id"] for s in res_split.slots}
    assert fac_by_sub["sub_4a"] != fac_by_sub["sub_4b"]

    # When NO alternative exists, fac_1 CAN still handle both 4-credit subjects (soft preference, not hard block)
    res_only_one = timetable_solver.solve(
        request=req,
        subjects=[sub_4a, sub_4b],
        allotments=[
            {"id": "a1", "subject_id": "sub_4a", "faculty_id": "fac_1", "department_id": "dept_cse", "semester": 3, "section": "A", "academic_year": "2026-2027"},
            {"id": "a2", "subject_id": "sub_4b", "faculty_id": "fac_1", "department_id": "dept_cse", "semester": 3, "section": "A", "academic_year": "2026-2027"},
        ],
        faculty_profiles={"fac_1": fac_1},
        rooms=[Room(id="r301", name="301", capacity=60)],
        labs=[],
    )
    assert res_only_one.status in ("OPTIMAL", "FEASIBLE")
    assert res_only_one.scheduled_session_count == 6


def test_13_and_14_daily_lecture_limit_solver_and_validator():
    # Solver respects max 3 theory lecture hours/faculty/day even with 4 distinct 1h theory subjects
    subs = [
        Subject(id=f"s{i}", name=f"Sub {i}", subject_code=f"BCS30{i}", department_id="dept_cse", semester=3, credits=1, hours_per_week=1, lecture_hours=1, subject_type=SubjectType.THEORY)
        for i in range(1, 5)
    ]
    fac_1 = FacultyProfile(id="fac_1", name="Fac 1", email="f1@sode-edu.in", department_id="dept_cse", max_weekly_hours=16)
    req = TimetableGenerationRequest(
        academic_year="2026-2027", semester=3, department_id="dept_cse", section="A",
        days=[DayOfWeek.MONDAY, DayOfWeek.TUESDAY], dry_run=True,
    )
    res = timetable_solver.solve(
        request=req,
        subjects=subs,
        allotments=[{"id": f"a{i}", "subject_id": f"s{i}", "faculty_id": "fac_1", "department_id": "dept_cse", "semester": 3, "section": "A", "academic_year": "2026-2027"} for i in range(1, 5)],
        faculty_profiles={"fac_1": fac_1},
        rooms=[Room(id="r301", name="301", capacity=60)],
        labs=[],
    )
    assert res.status in ("OPTIMAL", "FEASIBLE")
    mon_count = sum(1 for s in res.slots if s["day"] == "MONDAY")
    tue_count = sum(1 for s in res.slots if s["day"] == "TUESDAY")
    assert mon_count <= 3 and tue_count <= 3

    # Manual edit validator rejects >3 theory lecture hours on same day
    manual_4_lectures = [
        TimetableSlot(
            id=f"m{p}", timetable_id="tt1", subject_id=f"s{p}", faculty_id="fac_1",
            room_id="r301", day=DayOfWeek.MONDAY, slot_number=p, period=p,
            start_time=f"{8+p:02d}:00", end_time=f"{9+p:02d}:00",
            duration_slots=1, is_lab=False, session_type="THEORY",
        )
        for p in (1, 2, 3, 4)
    ]
    val = schedule_validator.validate_slots(
        slots=manual_4_lectures,
        subjects_map={},
        faculty_map={"fac_1": fac_1},
        rooms_map={"r301": Room(id="r301", name="301", capacity=60)},
        labs_map={},
    )
    assert not val.is_valid
    assert any(c["type"] == "THEORY_DAILY_LIMIT_EXCEEDED" and c["lecture_hours"] == 4 for c in val.clashes)


def test_15_to_20_lifecycle_recalculation_and_semester_cache_isolation(monkeypatch):
    # 20. Semester-specific workload cache keys never collide
    k_sem3 = CacheManager.key_workload_list(department_id="dept_cse", academic_year="2026-2027", semester=3, semester_type="ODD")
    k_sem4 = CacheManager.key_workload_list(department_id="dept_cse", academic_year="2026-2027", semester=4, semester_type="EVEN")
    assert k_sem3 != k_sem4

    mock_db = _seed_mock_db(monkeypatch)
    mock_db.collection("faculty").document("fac_lead").set({"id": "fac_lead", "name": "Lead", "email": "l@sode.edu", "department_id": "dept_cse", "designation": "Assistant Professor", "max_weekly_hours": 16})
    mock_db.collection("faculty").document("fac_co1").set({"id": "fac_co1", "name": "Co1", "email": "c1@sode.edu", "department_id": "dept_cse", "designation": "Assistant Professor", "max_weekly_hours": 16})
    mock_db.collection("faculty").document("fac_new").set({"id": "fac_new", "name": "New", "email": "n@sode.edu", "department_id": "dept_cse", "designation": "Assistant Professor", "max_weekly_hours": 16})
    mock_db.collection("subjects").document("sub_lab").set({"id": "sub_lab", "name": "DSA Lab", "subject_code": "BCSL305", "department_id": "dept_cse", "semester": 3, "credits": 1, "hours_per_week": 2, "is_lab": True, "subject_type": "LAB"})
    mock_db.collection("subjects").document("sub_ds").set({"id": "sub_ds", "name": "DSA", "subject_code": "BCS304", "department_id": "dept_cse", "semester": 3, "credits": 4, "hours_per_week": 3, "subject_type": "THEORY"})
    mock_db.collection("labs").document("lab_1").set({"id": "lab_1", "name": "Lab 1", "capacity": 30, "department_id": "dept_cse", "is_active": True, "is_available": True})
    mock_db.collection("rooms").document("r301").set({"id": "r301", "name": "301", "capacity": 60, "department_id": "dept_cse", "is_active": True, "is_available": True})
    mock_db.collection("timetables").document("tt_cse_3a").set({
        "id": "tt_cse_3a", "academic_year": "2026-2027", "semester": 3, "semester_type": "ODD",
        "department_id": "dept_cse", "section": "A", "status": "DRAFT",
    })

    coord_ctx = AuthContext(uid="coord_cse", email="c@sode-edu.in", role=UserRole.DEPARTMENT_COORDINATOR, department_id="dept_cse")
    app.dependency_overrides[get_current_user_context] = lambda: coord_ctx
    recalc_mock = AsyncMock(return_value={"id": "wl_mock"})

    with patch("app.routers.timetable_slots.validate_slot_room_clash", AsyncMock()), \
         patch("app.routers.timetable_slots.workload_service.recalculate_and_persist_faculty_workload", recalc_mock), \
         patch("app.routers.timetables.workload_service.recalculate_and_persist_faculty_workload", recalc_mock), \
         patch("app.routers.timetable_slots.cache_manager.invalidate_timetable", AsyncMock()), \
         patch("app.routers.timetables.cache_manager.invalidate_timetable", AsyncMock()):
        client = TestClient(app)
        try:
            # 15. Slot creation recalculates lead + co-faculty
            r_create = client.post("/api/v1/timetable-slots/", json={
                "id": "sl_lab_1", "timetable_id": "tt_cse_3a", "subject_id": "sub_lab",
                "faculty_id": "fac_lead", "co_faculty_ids": ["fac_co1"], "lab_id": "lab_1",
                "day": "MONDAY", "slot_number": 1, "period": 1, "start_time": "09:00", "end_time": "11:00",
                "duration_slots": 2, "is_lab": True, "session_type": "LAB",
            })
            assert r_create.status_code == 201
            called_create = {c.kwargs["faculty_id"] for c in recalc_mock.call_args_list}
            assert called_create == {"fac_lead", "fac_co1"}

            # 16. Slot reassignment recalculates both old and new faculty
            recalc_mock.reset_mock()
            r_upd = client.put("/api/v1/timetable-slots/sl_lab_1", json={"faculty_id": "fac_new"})
            assert r_upd.status_code == 200
            called_upd = {c.kwargs["faculty_id"] for c in recalc_mock.call_args_list}
            assert called_upd == {"fac_lead", "fac_co1", "fac_new"}

            # 17. Slot deletion recalculates remaining + co-faculty
            recalc_mock.reset_mock()
            r_del_slot = client.delete("/api/v1/timetable-slots/sl_lab_1")
            assert r_del_slot.status_code == 204
            called_del = {c.kwargs["faculty_id"] for c in recalc_mock.call_args_list}
            assert called_del == {"fac_new", "fac_co1"}

            # 19. Draft replacement recalculates both removed and new faculty without double counting
            recalc_mock.reset_mock()
            r_draft = client.post("/api/v1/timetables/draft", json={
                "timetable_id": "tt_cse_3a", "academic_year": "2026-2027", "semester": 3,
                "semester_type": "ODD", "department_id": "dept_cse", "section": "A",
                "placements": [
                    {"id": "p1", "day": "MONDAY", "start_period": 1, "duration": 1, "subject_id": "sub_ds", "subject_code": "BCS304", "faculty_id": "fac_lead", "co_faculty_ids": ["fac_co1"], "room_id": "r301"},
                ],
            })
            assert r_draft.status_code == 200
            called_draft = {c.kwargs["faculty_id"] for c in recalc_mock.call_args_list}
            assert {"fac_lead", "fac_co1"}.issubset(called_draft)

            # 18. Timetable deletion recalculates affected faculty
            recalc_mock.reset_mock()
            r_del_tt = client.delete("/api/v1/timetables/tt_cse_3a")
            assert r_del_tt.status_code == 204
            called_tt_del = {c.kwargs["faculty_id"] for c in recalc_mock.call_args_list}
            assert {"fac_lead", "fac_co1"}.issubset(called_tt_del)
        finally:
            app.dependency_overrides.clear()
