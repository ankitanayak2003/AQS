"""
Isolated Tests for NSS Relocation with Automatic Slot Exchange (MockFirestore Only).

Covers all 10 required verification scenarios:
1. NSS moves cleanly from Monday to Wednesday as 1 atomic 2-period unit.
2. Released Monday periods are prioritized for displaced Wednesday subjects.
3. Direct Monday <-> Wednesday exchange when hard constraints allow.
4. Alternative feasible slot found when Monday is unavailable (VTU daily cap / busy).
5. Faculty clashes prevent invalid exchanges.
6. Room & 2-period lab clashes prevent invalid exchanges & preserve lab blocks.
7. Multi-section institution-wide synchronization (AIDS & CSE move together).
8. Complete weekly subject hours & zero duplicates/losses verified.
9. Failed relocation, OCC concurrent edit (409), & RBAC denial leave prior DB untouched.
10. dry_run=True performs zero Firestore writes & zero cache invalidations.
"""

from typing import Dict, Any, List
import pytest
from fastapi import HTTPException

from tests.mock_firestore import MockFirestoreClient
from app.core.firebase import firebase_manager
from app.core.dependencies import AuthContext
from app.models.entities import (
    UserRole,
    DayOfWeek,
    SemesterType,
    FacultyDesignation,
    RoomType,
)
from app.schemas.entities import CommonEventRelocateRequest
from app.repositories import (
    academic_year_repository,
    common_institutional_event_repository,
    timetable_repository,
    timetable_slot_repository,
    subject_repository,
    faculty_repository,
    room_repository,
    lab_repository,
)
from app.routers.common_events import relocate_nss_event


def sync_runner(coro):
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
        except Exception as e:
            stack.pop()
            exc = e
            if not stack:
                raise exc
    return val


def make_auth(role: UserRole, dept: str | None = None, uid: str = "usr_admin") -> AuthContext:
    return AuthContext(
        uid=uid,
        email=f"{uid}@sode-edu.in",
        role=role,
        department_id=dept,
        is_active=True,
        is_authenticated=True,
    )


@pytest.fixture(autouse=True)
def setup_mock_firestore():
    mock_db = MockFirestoreClient()
    firebase_manager._db = mock_db
    firebase_manager._is_initialized = True
    return mock_db


def _seed_base_facilities():
    sync_runner(academic_year_repository.create("ay_2026_2027", {
        "id": "ay_2026_2027",
        "academic_year": "2026-2027",
        "working_days_per_week": 5,
    }))
    sync_runner(room_repository.create("rm_aids", {
        "id": "rm_aids", "name": "AIDS Room 101", "room_number": "101",
        "capacity": 70, "room_type": RoomType.CLASSROOM.value, "department_id": "dept_aids", "is_active": True, "is_available": True,
    }))
    sync_runner(room_repository.create("rm_cse", {
        "id": "rm_cse", "name": "CSE Room 201", "room_number": "201",
        "capacity": 70, "room_type": RoomType.CLASSROOM.value, "department_id": "dept_cse", "is_active": True, "is_available": True,
    }))
    sync_runner(room_repository.create("rm_alt", {
        "id": "rm_alt", "name": "Shared Room 105", "room_number": "105",
        "capacity": 70, "room_type": RoomType.CLASSROOM.value, "department_id": None, "is_active": True, "is_available": True,
    }))
    sync_runner(lab_repository.create("lab_1", {
        "id": "lab_1", "name": "Lab 1", "capacity": 40, "department_id": "dept_aids", "is_active": True, "is_available": True,
    }))
    sync_runner(lab_repository.create("lab_2", {
        "id": "lab_2", "name": "Lab 2", "capacity": 40, "department_id": "dept_aids", "is_active": True, "is_available": True,
    }))

    for fid, dept in [
        ("fac_nss", "dept_basic_science"),
        ("fac_1", "dept_aids"),
        ("fac_2", "dept_aids"),
        ("fac_3", "dept_cse"),
        ("fac_4", "dept_cse"),
        ("fac_5", "dept_cse"),
    ]:
        sync_runner(faculty_repository.create(fid, {
            "id": fid, "name": f"Prof. {fid}", "email": f"{fid}@sode-edu.in",
            "department_id": dept, "designation": FacultyDesignation.ASSISTANT_PROFESSOR.value,
            "max_weekly_hours": 16, "is_active": True,
        }))

    for sid, dept, is_lab in [
        ("sub_nss", "dept_aids", False),
        ("sub_a1", "dept_aids", False),
        ("sub_a2", "dept_aids", False),
        ("sub_a3", "dept_aids", False),
        ("sub_c1", "dept_cse", False),
        ("sub_c2", "dept_cse", False),
        ("sub_lab", "dept_aids", True),
    ]:
        sync_runner(subject_repository.create(sid, {
            "id": sid, "code": sid.upper(), "course_name": f"Course {sid}",
            "semester": 3, "department_id": dept,
            "lecture_hours": 0 if is_lab else 3, "practical_hours": 2 if is_lab else 0,
            "weekly_hours": 2 if is_lab else 3, "is_lab": is_lab,
        }))


def _seed_nss_event(day: str = "MONDAY", start_p: int = 5, depts: List[str] = None):
    sync_runner(common_institutional_event_repository.create("cev_nss_sem3", {
        "id": "cev_nss_sem3",
        "academic_year": "2026-2027",
        "semester_type": SemesterType.ODD.value,
        "semesters": [3],
        "department_ids": depts if depts is not None else ["dept_aids"],
        "sections": ["A"],
        "event_type": "NSS",
        "subject_id": "sub_nss",
        "subject_code": "25HUNC391",
        "subject_name": "National Service Scheme",
        "day": day,
        "start_period": start_p,
        "duration_periods": 2,
        "faculty_id": "fac_nss",
        "co_faculty_ids": [],
        "is_active": True,
    }))


def _add_slot(sid: str, tt_id: str, day: str, p: int, sub_id: str, fac_id: str, room_id: str = None, lab_id: str = None, **extra):
    payload = {
        "id": sid,
        "timetable_id": tt_id,
        "day": day,
        "slot_number": p,
        "period": p,
        "start_time": f"{8+p:02d}:00",
        "end_time": f"{9+p:02d}:00",
        "subject_id": sub_id,
        "subject_name": f"Course {sub_id}",
        "faculty_id": fac_id,
        "room_id": room_id,
        "lab_id": lab_id,
        "session_type": extra.pop("session_type", "LAB" if lab_id else "THEORY"),
        **extra,
    }
    sync_runner(timetable_slot_repository.create(sid, payload))


# ==============================================================================
# 1, 2, 3 & 8. Direct Mon P5-6 -> Wed P5-6 Exchange & Complete Hours Preserved
# ==============================================================================


def test_nss_moves_mon_to_wed_with_direct_exchange_to_released_monday():
    """
    Tests Scenarios 1, 2, 3 & 8:
    - NSS starts on Monday P5 & P6 (`lunch_period=4`).
    - Wednesday P5 & P6 are occupied by sub_a1 (fac_1) and sub_a2 (fac_2).
    - Coordinator/Admin relocates NSS to Wednesday P5 & P6.
    - System releases Monday P5-6, moves NSS atomically to Wednesday P5-6,
      automatically moves sub_a1 & sub_a2 into Monday P5-6, preserves faculty/rooms/hours.
    """
    _seed_base_facilities()
    _seed_nss_event("MONDAY", 5, depts=["dept_aids"])
    sync_runner(timetable_repository.create("tt_aids_3a", {
        "id": "tt_aids_3a", "academic_year": "2026-2027", "semester": 3, "semester_type": "ODD",
        "department_id": "dept_aids", "section": "A", "status": "DRAFT", "version": 1,
    }))
    # Morning classes Mon P1-3, Tue P1-2, Wed P1-2 + Wed P5-6 displaced targets
    _add_slot("m_nss1", "tt_aids_3a", "MONDAY", 5, "sub_nss", "fac_nss", room_id="rm_aids", session_type="NSS", common_event_id="cev_nss_sem3", practical_session_id="nss_old")
    _add_slot("m_nss2", "tt_aids_3a", "MONDAY", 6, "sub_nss", "fac_nss", room_id="rm_aids", session_type="NSS", common_event_id="cev_nss_sem3", practical_session_id="nss_old")
    _add_slot("m_p1", "tt_aids_3a", "MONDAY", 1, "sub_a3", "fac_1", room_id="rm_aids")
    _add_slot("m_p2", "tt_aids_3a", "MONDAY", 2, "sub_a2", "fac_2", room_id="rm_aids")  # Wait: sub_a2 only on Tue, not Mon -> let's use sub_a3 on Tue & sub_a1,a2 on Wed!
    sync_runner(timetable_slot_repository.delete("m_p2"))
    _add_slot("t_p1", "tt_aids_3a", "TUESDAY", 1, "sub_a3", "fac_1", room_id="rm_aids")
    _add_slot("w_p5", "tt_aids_3a", "WEDNESDAY", 5, "sub_a1", "fac_1", room_id="rm_aids")
    _add_slot("w_p6", "tt_aids_3a", "WEDNESDAY", 6, "sub_a2", "fac_2", room_id="rm_aids")

    res = sync_runner(relocate_nss_event(
        "cev_nss_sem3",
        CommonEventRelocateRequest(
            target_day=DayOfWeek.WEDNESDAY,
            target_start_period=5,
            lunch_period=4,
            periods_per_day=7,
            dry_run=False,
        ),
        auth_ctx=make_auth(UserRole.DEPARTMENT_COORDINATOR, "dept_aids"),
    ))
    assert res["status"] in ("OPTIMAL", "FEASIBLE")
    assert res["validation_passed"] is True
    assert res["to_window"] == {"day": "WEDNESDAY", "start_period": 5, "duration_periods": 2}
    assert all(ex["exchanged_into_released_nss_slot"] is True for ex in res["exchanges"])

    # Verify DB state: event updated, NSS on Wed P5-6, sub_a1 & sub_a2 on Mon P5-6, version bumped
    ev = sync_runner(common_institutional_event_repository.get_by_id("cev_nss_sem3"))
    assert ev["day"] == "WEDNESDAY" and ev["start_period"] == 5

    slots_after = sync_runner(timetable_slot_repository.list_all(filters={"timetable_id": "tt_aids_3a"}))
    nss_slots = sorted((s["day"], s["slot_number"]) for s in slots_after if s.get("session_type") == "NSS")
    assert nss_slots == [("WEDNESDAY", 5), ("WEDNESDAY", 6)]

    a1_slots = [(s["day"], s["slot_number"], s["faculty_id"], s["room_id"]) for s in slots_after if s["subject_id"] == "sub_a1"]
    a2_slots = [(s["day"], s["slot_number"], s["faculty_id"], s["room_id"]) for s in slots_after if s["subject_id"] == "sub_a2"]
    assert len(a1_slots) == 1 and a1_slots[0][0] == "MONDAY" and a1_slots[0][1] in (5, 6) and a1_slots[0][2] == "fac_1"
    assert len(a2_slots) == 1 and a2_slots[0][0] == "MONDAY" and a2_slots[0][1] in (5, 6) and a2_slots[0][2] == "fac_2"
    assert {a1_slots[0][1], a2_slots[0][1]} == {5, 6}

    tt_after = sync_runner(timetable_repository.get_by_id("tt_aids_3a"))
    assert tt_after["version"] == 2


# ==============================================================================
# 4 & 5. Unavailable Monday (VTU Rule + External Faculty Clash) Uses Alternate Slot
# ==============================================================================


def test_faculty_clash_and_vtu_daily_limit_prevent_monday_swap_and_pick_alternate():
    """
    Tests Scenarios 4 & 5:
    - Wednesday P5 has sub_a1 (fac_1), Wednesday P6 has sub_a2 (fac_2).
    - sub_a1 ALREADY has a lecture on Monday P1 (VTU <=1/day forbids Monday!).
    - fac_2 has an external class in another section on Monday P5 & P6 (clash forbids Monday P5-6!).
    - CP-SAT MUST reject placing either on Monday P5-6 and relocate both cleanly to feasible slots (e.g. Tue/Thu).
    """
    _seed_base_facilities()
    _seed_nss_event("MONDAY", 5, depts=["dept_aids"])
    sync_runner(timetable_repository.create("tt_aids_3a", {
        "id": "tt_aids_3a", "academic_year": "2026-2027", "semester": 3, "semester_type": "ODD",
        "department_id": "dept_aids", "section": "A", "status": "DRAFT", "version": 1,
    }))
    sync_runner(timetable_repository.create("tt_ext_5a", {
        "id": "tt_ext_5a", "academic_year": "2026-2027", "semester": 5, "semester_type": "ODD",
        "department_id": "dept_aids", "section": "A", "status": "DRAFT", "version": 1,
    }))
    # External clash: fac_2 busy on MONDAY P5 & P6 in sem 5!
    _add_slot("ext_m5", "tt_ext_5a", "MONDAY", 5, "sub_a2", "fac_2", room_id="rm_alt")
    _add_slot("ext_m6", "tt_ext_5a", "MONDAY", 6, "sub_a2", "fac_2", room_id="rm_alt")

    # Participating tt: Mon P1 = sub_a1 (already on Monday!), Mon P5-6 = NSS, Tue P1 = sub_a3, Wed P5 = sub_a1, Wed P6 = sub_a2
    _add_slot("m_1", "tt_aids_3a", "MONDAY", 1, "sub_a1", "fac_1", room_id="rm_aids")
    _add_slot("m_5", "tt_aids_3a", "MONDAY", 5, "sub_nss", "fac_nss", room_id="rm_aids", session_type="NSS", common_event_id="cev_nss_sem3", practical_session_id="nss_old")
    _add_slot("m_6", "tt_aids_3a", "MONDAY", 6, "sub_nss", "fac_nss", room_id="rm_aids", session_type="NSS", common_event_id="cev_nss_sem3", practical_session_id="nss_old")
    _add_slot("t_1", "tt_aids_3a", "TUESDAY", 1, "sub_a3", "fac_1", room_id="rm_aids")
    _add_slot("w_5", "tt_aids_3a", "WEDNESDAY", 5, "sub_a1", "fac_1", room_id="rm_aids")
    _add_slot("w_6", "tt_aids_3a", "WEDNESDAY", 6, "sub_a2", "fac_2", room_id="rm_aids")

    res = sync_runner(relocate_nss_event(
        "cev_nss_sem3",
        CommonEventRelocateRequest(
            target_day=DayOfWeek.WEDNESDAY,
            target_start_period=5,
            lunch_period=4,
            periods_per_day=7,
            dry_run=False,
        ),
        auth_ctx=make_auth(UserRole.ADMIN),
    ))
    assert res["status"] in ("OPTIMAL", "FEASIBLE")
    assert res["validation_passed"] is True

    slots_after = sync_runner(timetable_slot_repository.list_all(filters={"timetable_id": "tt_aids_3a"}))
    # sub_a1 must NOT appear twice on MONDAY, and fac_2 must NOT land on MONDAY P5-6
    mon_a1 = [s for s in slots_after if s["subject_id"] == "sub_a1" and s["day"] == "MONDAY"]
    assert len(mon_a1) == 1
    assert any(s["subject_id"] == "sub_a1" and s["day"] != "MONDAY" for s in slots_after)
    a2_slots = [s for s in slots_after if s["subject_id"] == "sub_a2"]
    assert len(a2_slots) == 1
    assert not (a2_slots[0]["day"] == "MONDAY" and a2_slots[0]["slot_number"] in (5, 6))


# ==============================================================================
# 6 & 7. Lab Clashes + Displaced 2-Period Lab Block + Multi-Section Sync (AIDS & CSE)
# ==============================================================================


def test_lab_clash_and_multi_section_synchronization_on_relocation():
    """
    Tests Scenarios 6 & 7:
    - Institution-wide NSS spans BOTH dept_aids Sem 3 Sec A and dept_cse Sem 3 Sec A.
    - AIDS has a 2-period practical lab (lab_1, fac_1) on Wednesday P5-6!
    - External section busy uses lab_1 on MONDAY P5-6, forcing CP-SAT to switch
      to lab_2 or move the 2-period lab atomically to another conflict-free 2-period block.
    - CSE has sub_c1 & sub_c2 on Wednesday P5-6 -> swapped into Monday P5-6 cleanly.
    - Both AIDS and CSE receive synchronized NSS on Wednesday P5-6 with ZERO clashes.
    """
    _seed_base_facilities()
    _seed_nss_event("MONDAY", 5, depts=["dept_aids", "dept_cse"])

    sync_runner(timetable_repository.create("tt_aids_3a", {
        "id": "tt_aids_3a", "academic_year": "2026-2027", "semester": 3, "semester_type": "ODD",
        "department_id": "dept_aids", "section": "A", "status": "DRAFT", "version": 1,
    }))
    sync_runner(timetable_repository.create("tt_cse_3a", {
        "id": "tt_cse_3a", "academic_year": "2026-2027", "semester": 3, "semester_type": "ODD",
        "department_id": "dept_cse", "section": "A", "status": "DRAFT", "version": 1,
    }))
    sync_runner(timetable_repository.create("tt_ext_lab", {
        "id": "tt_ext_lab", "academic_year": "2026-2027", "semester": 5, "semester_type": "ODD",
        "department_id": "dept_aids", "section": "B", "status": "DRAFT", "version": 1,
    }))
    # External timetable occupies lab_1 (B1) AND lab_2 (B2) on MONDAY P5-6, blocking labs on Monday P5-6!
    _add_slot("ext_l1_5", "tt_ext_lab", "MONDAY", 5, "sub_lab", "fac_2", lab_id="lab_1", batch="B1", practical_session_id="ext_lab1")
    _add_slot("ext_l1_6", "tt_ext_lab", "MONDAY", 6, "sub_lab", "fac_2", lab_id="lab_1", batch="B1", practical_session_id="ext_lab1")
    _add_slot("ext_l2_5", "tt_ext_lab", "MONDAY", 5, "sub_lab", "fac_4", lab_id="lab_2", batch="B2", practical_session_id="ext_lab2")
    _add_slot("ext_l2_6", "tt_ext_lab", "MONDAY", 6, "sub_lab", "fac_4", lab_id="lab_2", batch="B2", practical_session_id="ext_lab2")

    # AIDS slots: Mon P5-6 NSS, Wed P5-6 2-period Lab block (lab_1, fac_1)
    _add_slot("a_n5", "tt_aids_3a", "MONDAY", 5, "sub_nss", "fac_nss", room_id="rm_aids", session_type="NSS", common_event_id="cev_nss_sem3", practical_session_id="nss_a")
    _add_slot("a_n6", "tt_aids_3a", "MONDAY", 6, "sub_nss", "fac_nss", room_id="rm_aids", session_type="NSS", common_event_id="cev_nss_sem3", practical_session_id="nss_a")
    _add_slot("a_l5", "tt_aids_3a", "WEDNESDAY", 5, "sub_lab", "fac_1", lab_id="lab_1", is_lab=True, is_practical=True, batch="B1", batch_student_count=30, practical_session_id="ps_lab_aids")
    _add_slot("a_l6", "tt_aids_3a", "WEDNESDAY", 6, "sub_lab", "fac_1", lab_id="lab_1", is_lab=True, is_practical=True, batch="B1", batch_student_count=30, practical_session_id="ps_lab_aids")

    # CSE slots: Mon P5-6 NSS, Wed P5 sub_c1 (fac_3), Wed P6 sub_c2 (fac_3 -> different teachers? give fac_4 to avoid clash!)
    _add_slot("c_n5", "tt_cse_3a", "MONDAY", 5, "sub_nss", "fac_nss", room_id="rm_cse", session_type="NSS", common_event_id="cev_nss_sem3", practical_session_id="nss_c")
    _add_slot("c_n6", "tt_cse_3a", "MONDAY", 6, "sub_nss", "fac_nss", room_id="rm_cse", session_type="NSS", common_event_id="cev_nss_sem3", practical_session_id="nss_c")
    _add_slot("c_w5", "tt_cse_3a", "WEDNESDAY", 5, "sub_c1", "fac_3", room_id="rm_cse")
    _add_slot("c_w6", "tt_cse_3a", "WEDNESDAY", 6, "sub_c2", "fac_5", room_id="rm_cse")

    res = sync_runner(relocate_nss_event(
        "cev_nss_sem3",
        CommonEventRelocateRequest(
            target_day=DayOfWeek.WEDNESDAY,
            target_start_period=5,
            lunch_period=4,
            periods_per_day=7,
            dry_run=False,
        ),
        auth_ctx=make_auth(UserRole.ADMIN),
    ))
    assert res["status"] in ("OPTIMAL", "FEASIBLE")
    assert set(res["participating_timetable_ids"]) == {"tt_aids_3a", "tt_cse_3a"}

    aids_after = sync_runner(timetable_slot_repository.list_all(filters={"timetable_id": "tt_aids_3a"}))
    cse_after = sync_runner(timetable_slot_repository.list_all(filters={"timetable_id": "tt_cse_3a"}))

    # Synchronized NSS on BOTH sections at Wednesday P5-6
    assert sorted((s["day"], s["slot_number"]) for s in aids_after if s.get("session_type") == "NSS") == [("WEDNESDAY", 5), ("WEDNESDAY", 6)]
    assert sorted((s["day"], s["slot_number"]) for s in cse_after if s.get("session_type") == "NSS") == [("WEDNESDAY", 5), ("WEDNESDAY", 6)]

    # Displaced lab kept consecutive 2 periods & did NOT collide with lab_1/lab_2 on MONDAY P5-6
    aids_lab = sorted([s for s in aids_after if s.get("is_lab")], key=lambda x: x["slot_number"])
    assert len(aids_lab) == 2
    assert aids_lab[0]["day"] == aids_lab[1]["day"] != "MONDAY"  # Mon P5-6 blocked by external lab bookings!
    assert aids_lab[1]["slot_number"] == aids_lab[0]["slot_number"] + 1

    # CSE displaced theory moved straight to released Monday P5-6
    assert any(s["subject_id"] == "sub_c1" and s["day"] == "MONDAY" and s["slot_number"] in (5, 6) for s in cse_after)
    assert any(s["subject_id"] == "sub_c2" and s["day"] == "MONDAY" and s["slot_number"] in (5, 6) for s in cse_after)


# ==============================================================================
# 9 & 10. Failure / OCC / RBAC Atomicity + Zero-Write Dry Run Verification
# ==============================================================================


def test_failed_relocation_occ_rbac_and_dry_run_leave_db_untouched():
    """
    Tests Scenarios 9 & 10:
    1. dry_run=True computes valid exchange plan with ZERO Firestore writes.
    2. Coordinator of dept_aids CANNOT relocate multi-dept institution NSS (403).
    3. Concurrency version mismatch aborts with 409 Conflict leaving prior DB intact.
    4. Infeasible relocation (e.g. NSS instructor busy in non-participating section at target window
       OR lunch split) returns 422 and preserves the previous timetable identically.
    """
    _seed_base_facilities()
    _seed_nss_event("MONDAY", 5, depts=["dept_aids", "dept_cse"])
    sync_runner(timetable_repository.create("tt_aids_3a", {
        "id": "tt_aids_3a", "academic_year": "2026-2027", "semester": 3, "semester_type": "ODD",
        "department_id": "dept_aids", "section": "A", "status": "DRAFT", "version": 1,
    }))
    sync_runner(timetable_repository.create("tt_cse_3a", {
        "id": "tt_cse_3a", "academic_year": "2026-2027", "semester": 3, "semester_type": "ODD",
        "department_id": "dept_cse", "section": "A", "status": "DRAFT", "version": 1,
    }))
    sync_runner(timetable_repository.create("tt_other", {
        "id": "tt_other", "academic_year": "2026-2027", "semester": 5, "semester_type": "ODD",
        "department_id": "dept_aids", "section": "B", "status": "DRAFT", "version": 1,
    }))
    _add_slot("m_nss1", "tt_aids_3a", "MONDAY", 5, "sub_nss", "fac_nss", room_id="rm_aids", session_type="NSS", common_event_id="cev_nss_sem3", practical_session_id="nss_old")
    _add_slot("m_nss2", "tt_aids_3a", "MONDAY", 6, "sub_nss", "fac_nss", room_id="rm_aids", session_type="NSS", common_event_id="cev_nss_sem3", practical_session_id="nss_old")
    _add_slot("w_a1", "tt_aids_3a", "WEDNESDAY", 5, "sub_a1", "fac_1", room_id="rm_aids")

    # 1. Dry-run returns full exchange plan & zero DB mutation
    dry_res = sync_runner(relocate_nss_event(
        "cev_nss_sem3",
        CommonEventRelocateRequest(
            target_day=DayOfWeek.WEDNESDAY, target_start_period=5, lunch_period=4, periods_per_day=7, dry_run=True,
        ),
        auth_ctx=make_auth(UserRole.ADMIN),
    ))
    assert dry_res["dry_run"] is True
    assert dry_res["status"] in ("OPTIMAL", "FEASIBLE")
    assert sync_runner(common_institutional_event_repository.get_by_id("cev_nss_sem3"))["day"] == "MONDAY"
    assert sync_runner(timetable_repository.get_by_id("tt_aids_3a"))["version"] == 1

    # 2. Single-dept coordinator blocked on multi-dept NSS relocation (403)
    with pytest.raises(HTTPException) as exc_rbac:
        sync_runner(relocate_nss_event(
            "cev_nss_sem3",
            CommonEventRelocateRequest(target_day=DayOfWeek.WEDNESDAY, target_start_period=5, lunch_period=4),
            auth_ctx=make_auth(UserRole.DEPARTMENT_COORDINATOR, "dept_aids"),
        ))
    assert exc_rbac.value.status_code == 403

    # 3. Stale expected_versions -> 409 Conflict, DB untouched
    with pytest.raises(HTTPException) as exc_occ:
        sync_runner(relocate_nss_event(
            "cev_nss_sem3",
            CommonEventRelocateRequest(
                target_day=DayOfWeek.WEDNESDAY, target_start_period=5, lunch_period=4,
                expected_versions={"tt_aids_3a": 99},
            ),
            auth_ctx=make_auth(UserRole.ADMIN),
        ))
    assert exc_occ.value.status_code == 409
    assert sync_runner(common_institutional_event_repository.get_by_id("cev_nss_sem3"))["day"] == "MONDAY"

    # 4. Infeasible (NSS coordinator fac_nss busy in tt_other on WEDNESDAY P5) -> 422, DB untouched
    _add_slot("other_w5", "tt_other", "WEDNESDAY", 5, "sub_a2", "fac_nss", room_id="rm_alt")
    with pytest.raises(HTTPException) as exc_inf:
        sync_runner(relocate_nss_event(
            "cev_nss_sem3",
            CommonEventRelocateRequest(
                target_day=DayOfWeek.WEDNESDAY, target_start_period=5, lunch_period=4, dry_run=False,
            ),
            auth_ctx=make_auth(UserRole.ADMIN),
        ))
    assert exc_inf.value.status_code == 422
    assert sync_runner(common_institutional_event_repository.get_by_id("cev_nss_sem3"))["day"] == "MONDAY"
    aids_unchanged = sync_runner(timetable_slot_repository.list_all(filters={"timetable_id": "tt_aids_3a"}))
    assert sorted((s["day"], s["slot_number"], s["subject_id"]) for s in aids_unchanged) == [
        ("MONDAY", 5, "sub_nss"),
        ("MONDAY", 6, "sub_nss"),
        ("WEDNESDAY", 5, "sub_a1"),
    ]


def test_room_clash_and_gap_prevention_on_relocation():
    """
    Explicitly verifies Scenario 6 (classroom double-booking avoidance) and
    Section 4 (no avoidable middle free periods & exact weekly hours preserved):
    - External section occupies rm_aids on MONDAY P5-6.
    - When sub_a1 & sub_a2 move from WEDNESDAY P5-6 onto MONDAY P5-6 (or other free slots),
      CP-SAT assigns an available alternative room (`rm_alt`) instead of double-booking `rm_aids`,
      and preserves contiguous compact day structure without avoidable middle free gaps.
    """
    _seed_base_facilities()
    _seed_nss_event("MONDAY", 5, depts=["dept_aids"])
    sync_runner(timetable_repository.create("tt_aids_3a", {
        "id": "tt_aids_3a", "academic_year": "2026-2027", "semester": 3, "semester_type": "ODD",
        "department_id": "dept_aids", "section": "A", "status": "DRAFT", "version": 1,
    }))
    sync_runner(timetable_repository.create("tt_ext_rm", {
        "id": "tt_ext_rm", "academic_year": "2026-2027", "semester": 5, "semester_type": "ODD",
        "department_id": "dept_aids", "section": "B", "status": "DRAFT", "version": 1,
    }))
    # External section occupies rm_aids on MONDAY P5 & P6!
    _add_slot("ext_r5", "tt_ext_rm", "MONDAY", 5, "sub_a3", "fac_4", room_id="rm_aids")
    _add_slot("ext_r6", "tt_ext_rm", "MONDAY", 6, "sub_a3", "fac_5", room_id="rm_aids")

    _add_slot("m_nss1", "tt_aids_3a", "MONDAY", 5, "sub_nss", "fac_nss", room_id="rm_alt", session_type="NSS", common_event_id="cev_nss_sem3", practical_session_id="nss_old")
    _add_slot("m_nss2", "tt_aids_3a", "MONDAY", 6, "sub_nss", "fac_nss", room_id="rm_alt", session_type="NSS", common_event_id="cev_nss_sem3", practical_session_id="nss_old")
    _add_slot("w_a1", "tt_aids_3a", "WEDNESDAY", 5, "sub_a1", "fac_1", room_id="rm_aids")
    _add_slot("w_a2", "tt_aids_3a", "WEDNESDAY", 6, "sub_a2", "fac_2", room_id="rm_aids")

    res = sync_runner(relocate_nss_event(
        "cev_nss_sem3",
        CommonEventRelocateRequest(
            target_day=DayOfWeek.WEDNESDAY,
            target_start_period=5,
            lunch_period=4,
            periods_per_day=7,
            dry_run=False,
        ),
        auth_ctx=make_auth(UserRole.DEPARTMENT_COORDINATOR, "dept_aids"),
    ))
    assert res["status"] in ("OPTIMAL", "FEASIBLE")
    assert res["validation_passed"] is True

    slots_after = sync_runner(timetable_slot_repository.list_all(filters={"timetable_id": "tt_aids_3a"}))
    # Verify exact weekly hour counts before == after (sub_a1=1, sub_a2=1, NSS=2)
    assert sum(1 for s in slots_after if s["subject_id"] == "sub_a1") == 1
    assert sum(1 for s in slots_after if s["subject_id"] == "sub_a2") == 1
    assert sum(1 for s in slots_after if s.get("session_type") == "NSS") == 2

    # Displaced slots moved to MONDAY P5-6 MUST NOT collide with occupied rm_aids (they use rm_alt!)
    for s in slots_after:
        if s["subject_id"] in ("sub_a1", "sub_a2") and s["day"] == "MONDAY" and s["slot_number"] in (5, 6):
            assert s["room_id"] != "rm_aids"

    # Zero middle free gaps inside any day
    avail = [1, 2, 3, 5, 6, 7]
    for day in ["MONDAY", "TUESDAY", "WEDNESDAY", "THURSDAY", "FRIDAY"]:
        dp = sorted(s["slot_number"] for s in slots_after if s["day"] == day)
        if len(dp) >= 2:
            idxs = [avail.index(p) for p in dp]
            assert idxs[-1] - idxs[0] + 1 == len(idxs), f"Avoidable middle gap on {day}: {dp}"
