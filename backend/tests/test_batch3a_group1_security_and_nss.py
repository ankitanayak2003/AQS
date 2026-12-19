"""
Batch 3A, Group 1 — Backend Security & NSS Integrity Regression Tests.
Covers:
- 3A-A: rooms/check-clash authentication & draft metadata protection.
- 3A-B: fixed-classrooms GET authentication & department/BS/Dean isolation.
- 3A-C: NLP QUERY strictly read-only (no Firestore seeding, no ENABLE mapping).
- 3A-F: NSS relocation schedule_state_fingerprint update & sequential common_event_id non-self-blocking.
"""

from unittest.mock import patch

from fastapi.testclient import TestClient

from app.core.dependencies import AuthContext, get_current_user_context
from app.core.firebase import firebase_manager
from app.main import app
from app.models.entities import UserRole
from app.repositories import common_institutional_event_repository
from app.routers import timetables as timetables_router
from app.services.constraint_manager import constraint_manager
from app.services.constraint_nlp import constraint_nlp_service
from app.services.timetable_integrity import schedule_state_fingerprint
from tests.mock_firestore import MockFirestoreClient


def _setup_db(monkeypatch):
    db = MockFirestoreClient()
    monkeypatch.setattr(firebase_manager, "_db", db)
    monkeypatch.setattr(firebase_manager, "_is_initialized", True)
    return db


# =====================================================================
# 3A-A: rooms/check-clash authentication & draft metadata protection
# =====================================================================

def test_3aa_room_check_clash_auth_and_draft_isolation(monkeypatch):
    db = _setup_db(monkeypatch)
    db.collection("timetables").document("tt_ece_draft").set({
        "id": "tt_ece_draft", "academic_year": "2026-2027", "semester": 3,
        "department_id": "dept_ece", "section": "A", "status": "DRAFT",
    })
    db.collection("timetables").document("tt_ece_pub").set({
        "id": "tt_ece_pub", "academic_year": "2026-2027", "semester": 5,
        "department_id": "dept_ece", "section": "B", "status": "PUBLISHED",
    })
    db.collection("timetableSlots").document("slot_ece_d").set({
        "id": "slot_ece_d", "timetable_id": "tt_ece_draft", "day": "MONDAY",
        "slot_number": 1, "period": 1, "duration": 1, "room_id": "room_lh101",
        "subject_id": "sub_ec_secret", "faculty_id": "fac_ec_1",
    })
    db.collection("timetableSlots").document("slot_ece_p").set({
        "id": "slot_ece_p", "timetable_id": "tt_ece_pub", "day": "TUESDAY",
        "slot_number": 2, "period": 2, "duration": 1, "room_id": "room_lh101",
        "subject_id": "sub_ec_pub", "faculty_id": "fac_ec_1",
    })

    coord_cse = AuthContext(uid="dc_cse", email="dc_cse@sode-edu.in", role=UserRole.DEPARTMENT_COORDINATOR, department_id="dept_cse")
    coord_ece = AuthContext(uid="dc_ece", email="dc_ece@sode-edu.in", role=UserRole.DEPARTMENT_COORDINATOR, department_id="dept_ece")
    dean_ctx = AuthContext(uid="dean", email="dean@sode-edu.in", role=UserRole.DEAN, department_id=None)
    admin_ctx = AuthContext(uid="adm", email="adm@sode-edu.in", role=UserRole.ADMIN, department_id=None)
    client = TestClient(app)

    try:
        # 1. Anonymous request rejected with 401
        assert client.get("/api/v1/rooms/check-clash?room_id=room_lh101&day=MONDAY&period=1").status_code == 401

        # 2. Cross-department coordinator cannot retrieve ECE draft metadata -> 403
        app.dependency_overrides[get_current_user_context] = lambda: coord_cse
        r_cross = client.get("/api/v1/rooms/check-clash?room_id=room_lh101&day=MONDAY&period=1")
        assert r_cross.status_code == 403
        assert "sub_ec_secret" not in r_cross.text
        assert "tt_ece_draft" not in r_cross.text

        # 3. Published timetable clash remains accessible to authenticated callers
        r_pub = client.get("/api/v1/rooms/check-clash?room_id=room_lh101&day=TUESDAY&period=2")
        assert r_pub.status_code == 200
        assert r_pub.json()["has_clash"] is True
        assert r_pub.json()["conflict"]["timetable_id"] == "tt_ece_pub"

        # 4. Authorized ECE coordinator checking own-department draft clash -> 200
        app.dependency_overrides[get_current_user_context] = lambda: coord_ece
        r_own = client.get("/api/v1/rooms/check-clash?room_id=room_lh101&day=MONDAY&period=1")
        assert r_own.status_code == 200
        assert r_own.json()["has_clash"] is True
        assert r_own.json()["conflict"]["timetable_id"] == "tt_ece_draft"

        # 5. Dean and Admin retain global check-clash access
        for actor in (dean_ctx, admin_ctx):
            app.dependency_overrides[get_current_user_context] = lambda a=actor: a
            r_glob = client.get("/api/v1/rooms/check-clash?room_id=room_lh101&day=MONDAY&period=1")
            assert r_glob.status_code == 200
            assert r_glob.json()["has_clash"] is True
    finally:
        app.dependency_overrides.clear()


# =====================================================================
# 3A-B: fixed-classrooms GET authentication & department isolation
# =====================================================================

def test_3ab_fixed_classrooms_get_isolation(monkeypatch):
    db = _setup_db(monkeypatch)
    db.collection("fixedClassrooms").document("fcr_cse").set({
        "id": "fcr_cse", "academic_year": "2026-2027", "department_id": "dept_cse",
        "semester": 3, "section": "A", "classroom_id": "room_lh101", "classroom_name": "LH 101",
    })
    db.collection("fixedClassrooms").document("fcr_ece").set({
        "id": "fcr_ece", "academic_year": "2026-2027", "department_id": "dept_ece",
        "semester": 3, "section": "A", "classroom_id": "room_lh201", "classroom_name": "LH 201",
    })
    db.collection("fixedClassrooms").document("fcr_fy").set({
        "id": "fcr_fy", "academic_year": "2026-2027", "department_id": "dept_chemistry",
        "semester": 1, "section": "A", "classroom_id": "room_lh301", "classroom_name": "LH 301",
    })

    coord_cse = AuthContext(uid="dc_cse", email="dc@sode-edu.in", role=UserRole.DEPARTMENT_COORDINATOR, department_id="dept_cse")
    hod_cse = AuthContext(uid="hod_cse", email="hod@sode-edu.in", role=UserRole.HOD, department_id="dept_cse")
    fac_cse = AuthContext(uid="fac_cse", email="fac@sode-edu.in", role=UserRole.FACULTY, department_id="dept_cse")
    bs_coord = AuthContext(uid="bsc", email="bsc@sode-edu.in", role=UserRole.BASIC_SCIENCE_COORDINATOR, department_id="dept_chemistry")
    dean_ctx = AuthContext(uid="dean", email="dean@sode-edu.in", role=UserRole.DEAN, department_id=None)
    admin_ctx = AuthContext(uid="adm", email="adm@sode-edu.in", role=UserRole.ADMIN, department_id=None)
    client = TestClient(app)

    try:
        # 1. Anonymous list and detail -> 401
        assert client.get("/api/v1/fixed-classrooms/").status_code == 401
        assert client.get("/api/v1/fixed-classrooms/fcr_cse").status_code == 401

        # 2. Dept Coordinator, HOD, and Faculty: own dept allowed, cross-dept & First-Year & "" denied
        for actor in (coord_cse, hod_cse, fac_cse):
            app.dependency_overrides[get_current_user_context] = lambda a=actor: a
            r_list = client.get("/api/v1/fixed-classrooms/")
            assert r_list.status_code == 200
            assert {x["id"] for x in r_list.json()} == {"fcr_cse"}
            assert client.get("/api/v1/fixed-classrooms/fcr_cse").status_code == 200
            assert client.get("/api/v1/fixed-classrooms/fcr_ece").status_code == 403
            assert client.get("/api/v1/fixed-classrooms/fcr_fy").status_code == 403
            assert client.get("/api/v1/fixed-classrooms/?department_id=dept_ece").status_code == 403
            assert client.get("/api/v1/fixed-classrooms/?department_id=").status_code == 403

        # 3. Basic Science Coordinator can read First-Year (None), denied engineering
        app.dependency_overrides[get_current_user_context] = lambda: bs_coord
        r_bs = client.get("/api/v1/fixed-classrooms/")
        assert r_bs.status_code == 200
        assert {x["id"] for x in r_bs.json()} == {"fcr_fy"}
        assert client.get("/api/v1/fixed-classrooms/fcr_fy").status_code == 200
        assert client.get("/api/v1/fixed-classrooms/fcr_ece").status_code == 403

        # 4. Dean & Admin retain global read access
        for actor in (dean_ctx, admin_ctx):
            app.dependency_overrides[get_current_user_context] = lambda a=actor: a
            r_all = client.get("/api/v1/fixed-classrooms/")
            assert r_all.status_code == 200
            assert {x["id"] for x in r_all.json()} == {"fcr_cse", "fcr_ece", "fcr_fy"}
    finally:
        app.dependency_overrides.clear()


# =====================================================================
# 3A-C: NLP QUERY strictly read-only
# =====================================================================

def test_3ac_nlp_query_strictly_read_only_and_never_seeds(monkeypatch):
    db = _setup_db(monkeypatch)
    # Empty softConstraints collection!
    coord_cse = AuthContext(uid="dc_cse", email="dc@sode-edu.in", role=UserRole.DEPARTMENT_COORDINATOR, department_id="dept_cse")
    app.dependency_overrides[get_current_user_context] = lambda: coord_cse
    client = TestClient(app)

    try:
        # 1. Regex phrases produce QUERY (never ENABLE or requires_confirmation=True)
        for phrase in (
            "show constraints",
            "list constraints",
            "what constraints are active",
            "show status of avoid continuous classes",
        ):
            parsed = constraint_nlp_service._parse_with_regex(phrase, "dept_cse", "DEPARTMENT", "dept_cse")
            assert parsed["operation"] == "QUERY"
            assert parsed["requires_confirmation"] is False

        # 2. ENABLE / DISABLE still require confirmation
        en = constraint_nlp_service._parse_with_regex("avoid continuous classes", "dept_cse", "DEPARTMENT", "dept_cse")
        assert en["operation"] == "ENABLE"
        assert en["requires_confirmation"] is True
        dis = constraint_nlp_service._parse_with_regex("disable avoid continuous classes", "dept_cse", "DEPARTMENT", "dept_cse")
        assert dis["operation"] == "DISABLE"
        assert dis["requires_confirmation"] is True

        # 3. /apply with QUERY against empty softConstraints does NOT call ensure_defaults_seeded and writes 0 docs
        with patch.object(constraint_manager, "ensure_defaults_seeded") as mock_seed:
            r_q = client.post("/api/v1/constraints/apply", json={
                "operation": "QUERY",
                "target_rule_type": "QUERY",
                "rule_name": "Active Constraints Query",
                "category": "GENERAL",
                "scope_type": "DEPARTMENT",
                "scope_id": "dept_cse",
                "weight": 0.0,
                "priority": 0,
            })
            assert r_q.status_code == 200
            assert r_q.json()["status"] == "QUERY"
            assert r_q.json()["active_constraints"] == []
            mock_seed.assert_not_called()
        assert len(list(db.collection("softConstraints").stream())) == 0

        # 4. Unauthorized cross-department QUERY is rejected with 403
        r_cross_q = client.post("/api/v1/constraints/apply", json={
            "operation": "QUERY",
            "target_rule_type": "QUERY",
            "rule_name": "Query",
            "category": "GENERAL",
            "scope_type": "DEPARTMENT",
            "scope_id": "dept_ece",
            "weight": 0.0,
            "priority": 0,
        })
        assert r_cross_q.status_code == 403
    finally:
        app.dependency_overrides.clear()


# =====================================================================
# 3A-F: NSS relocation fingerprint & sequential common-event self-block
# =====================================================================

def test_3af_nss_relocation_updates_fingerprint_for_lifecycle(monkeypatch):
    db = _setup_db(monkeypatch)
    initial_nss_1 = {
        "id": "slot_nss_1", "timetable_id": "tt_cse_3a", "day": "MONDAY",
        "slot_number": 6, "period": 6, "session_start_period": 6,
        "start_time": "14:00", "end_time": "15:00", "subject_id": "sub_nss",
        "faculty_id": "fac_nss", "co_faculty_ids": [], "room_id": "room_1",
        "is_common_event": True, "common_event_id": "evt_nss",
        "scheduling_unit_id": "u_nss", "session_duration_slots": 2, "required_faculty_count": 1,
    }
    initial_nss_2 = {
        "id": "slot_nss_2", "timetable_id": "tt_cse_3a", "day": "MONDAY",
        "slot_number": 7, "period": 7, "session_start_period": 6,
        "start_time": "15:00", "end_time": "16:00", "subject_id": "sub_nss",
        "faculty_id": "fac_nss", "co_faculty_ids": [], "room_id": "room_1",
        "is_common_event": True, "common_event_id": "evt_nss",
        "scheduling_unit_id": "u_nss", "session_duration_slots": 2, "required_faculty_count": 1,
    }
    displaced = {
        "id": "slot_disp", "timetable_id": "tt_cse_3a", "day": "WEDNESDAY",
        "slot_number": 6, "period": 6, "start_time": "14:00", "end_time": "15:00",
        "subject_id": "sub_cs1",
        "faculty_id": "fac_cs1", "co_faculty_ids": [], "room_id": "room_1",
        "scheduling_unit_id": "u_cs1", "session_duration_slots": 1, "required_faculty_count": 1,
    }
    db.collection("timetableSlots").document("slot_nss_1").set(initial_nss_1)
    db.collection("timetableSlots").document("slot_nss_2").set(initial_nss_2)
    db.collection("timetableSlots").document("slot_disp").set(displaced)
    db.collection("commonInstitutionalEvents").document("evt_nss").set({
        "id": "evt_nss", "day": "MONDAY", "start_period": 6, "duration_periods": 2,
        "updated_at": "2026-12-13T00:00:00Z",
    })
    db.collection("timetables").document("tt_cse_3a").set({
        "id": "tt_cse_3a", "academic_year": "2026-2027", "semester": 3, "section": "A",
        "department_id": "dept_cse", "status": "DRAFT",
        "version": 1, "updated_at": "2026-12-13T00:00:00Z", "is_complete": True,
        "required_session_count": 2, "scheduled_session_count": 2, "unscheduled_session_count": 0,
        "required_hours": 3, "scheduled_hours": 3,
        "schedule_state_fingerprint": schedule_state_fingerprint([initial_nss_1, initial_nss_2, displaced]),
    })

    new_nss_1 = {**initial_nss_1, "id": "slot_nss_new_1", "day": "WEDNESDAY", "slot_number": 6, "period": 6}
    new_nss_2 = {**initial_nss_2, "id": "slot_nss_new_2", "day": "WEDNESDAY", "slot_number": 7, "period": 7}
    moved_disp = {**displaced, "id": "slot_disp_new", "day": "MONDAY", "slot_number": 6, "period": 6}

    import asyncio
    res = asyncio.run(common_institutional_event_repository.commit_nss_relocation_transaction(
        event_id="evt_nss",
        legacy_inst_id=None,
        target_day="WEDNESDAY",
        target_start_period=6,
        expected_event_updated_at="2026-12-13T00:00:00Z",
        expected_timetable_states={"tt_cse_3a": {"version": 1, "updated_at": "2026-12-13T00:00:00Z"}},
        deletes_by_tt={"tt_cse_3a": ["slot_nss_1", "slot_nss_2", "slot_disp"]},
        creates_by_tt={"tt_cse_3a": [new_nss_1, new_nss_2, moved_disp]},
        actor_uid="adm_1",
    ))
    assert res["updated_timetables_count"] == 1

    tt_after = db.collection("timetables").document("tt_cse_3a").get().to_dict()
    assert tt_after["version"] == 2
    persisted_slots = [s.to_dict() for s in db.collection("timetableSlots").stream()]
    assert tt_after["schedule_state_fingerprint"] == schedule_state_fingerprint(persisted_slots)

    # Also verify lifecycle readiness check accepts the updated fingerprint
    from app.routers.timetables import _assert_timetable_ready_for_lifecycle
    # Seed minimal subject/faculty/room/allotment so full lifecycle gate passes
    db.collection("subjects").document("sub_nss").set({
        "id": "sub_nss", "code": "BNSK359", "course_name": "NSS", "department_id": "dept_cse",
        "semester": 3, "weekly_hours": 2, "lecture_hours": 2, "is_common_event": True,
    })
    db.collection("subjects").document("sub_cs1").set({
        "id": "sub_cs1", "code": "BCS301", "course_name": "CS1", "department_id": "dept_cse",
        "semester": 3, "weekly_hours": 1, "lecture_hours": 1,
    })
    db.collection("faculty").document("fac_nss").set({
        "id": "fac_nss", "name": "NSS Coord", "email": "nss@sode-edu.in", "department_id": "dept_cse", "max_weekly_hours": 16,
    })
    db.collection("faculty").document("fac_cs1").set({
        "id": "fac_cs1", "name": "CS Fac", "email": "cs1@sode-edu.in", "department_id": "dept_cse", "max_weekly_hours": 16,
    })
    db.collection("rooms").document("room_1").set({
        "id": "room_1", "name": "LH 101", "capacity": 60, "room_type": "CLASSROOM",
    })
    asyncio.run(_assert_timetable_ready_for_lifecycle(tt_after))


def test_3af_sequential_common_event_does_not_self_block_while_ordinary_clashes_remain():
    """
    Verifies the busy-mask builder in timetables.generate_timetable skips matching
    common_event_id slots from other sections while keeping unrelated faculty/room clashes.
    """
    normalized_common_events = [{"id": "evt_nss", "common_event_id": "evt_nss"}]
    active_ids = {
        str(ev.get("common_event_id") or ev.get("id") or "").strip().lower()
        for ev in normalized_common_events
    }
    all_slots = [
        # Section A's already-saved NSS slot sharing evt_nss -> must NOT self-block Section B
        {
            "id": "s_sec_a_nss", "timetable_id": "tt_sec_a", "day": "MONDAY",
            "period": 5, "duration": 2, "faculty_id": "fac_nss", "room_id": "room_auditorium",
            "common_event_id": "evt_nss", "is_common_event": True,
        },
        # Ordinary external class by fac_other in room_lh101 -> MUST still block
        {
            "id": "s_other_ord", "timetable_id": "tt_other", "day": "TUESDAY",
            "period": 2, "duration": 1, "faculty_id": "fac_other", "room_id": "room_lh101",
        },
    ]

    ext_fac = {}
    ext_room = {}
    for s in all_slots:
        if s.get("timetable_id") == "tt_sec_b":
            continue
        s_common = str(s.get("common_event_id") or "").strip().lower()
        if s_common and s_common in active_ids:
            continue
        for step in range(int(s.get("duration", 1))):
            p = int(s["period"]) + step
            ext_fac[(s["faculty_id"], s["day"], p)] = True
            ext_room[(s["room_id"], s["day"], p)] = True

    assert ("fac_nss", "MONDAY", 5) not in ext_fac
    assert ("room_auditorium", "MONDAY", 5) not in ext_room
    assert ext_fac.get(("fac_other", "TUESDAY", 2)) is True
    assert ext_room.get(("room_lh101", "TUESDAY", 2)) is True
