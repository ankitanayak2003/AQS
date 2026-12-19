"""
Phase 2 Regression Tests:
- First-year section cycle/stream resolution & unmapped section reporting (no guessing)
- Ranked faculty subject preferences (0, 1, 2, 3 optional, no duplicates, eligibility)
- HOD approve / modify-and-approve / reapprove / approval history / strict RBAC
- Post-approval faculty lock
- Generation-time preference snapshot & solver respect for hod_modified_preferences
"""

import asyncio
from typing import Any, Dict, List
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from fastapi.testclient import TestClient

from app.core.dependencies import AuthContext, get_current_user_context
from app.core.exceptions import AuthorizationError, RelationshipValidationError
from app.main import app
from app.models.entities import (
    FacultyProfile,
    Lab,
    PreferenceStatus,
    Room,
    Subject,
    SubjectType,
    UserRole,
)
from app.repositories.collections import SubjectPreferenceRepository
from app.schemas.entities import TimetableGenerationRequest
from app.services.academic_resolution import (
    build_generation_preference_snapshot,
    filter_subjects_for_section_metadata,
    get_effective_ranked_preferences,
    summarize_unmapped_sections,
)
from app.services.solver import timetable_solver


def _run(coro):
    return asyncio.run(coro)


class _InMemoryPrefRepo(SubjectPreferenceRepository):
    """Isolated in-memory SubjectPreferenceRepository for unit/workflow tests."""

    def __init__(self, subjects_by_id: Dict[str, Dict[str, Any]], faculties_by_id: Dict[str, Dict[str, Any]]):
        self._docs: Dict[str, Dict[str, Any]] = {}
        self._subjects = subjects_by_id
        self._faculties = faculties_by_id
        self.subject_repo = MagicMock()
        self.subject_repo.get_by_id = AsyncMock(side_effect=lambda sid: self._subjects.get(sid))
        self.faculty_repo = MagicMock()
        self.faculty_repo.get_by_id = AsyncMock(side_effect=lambda fid: self._faculties.get(fid))

    async def list_all(self, filters=None, limit=100, offset=0):
        rows = list(self._docs.values())
        if filters:
            for k, v in filters.items():
                rows = [r for r in rows if r.get(k) == v]
        return [dict(r) for r in rows[offset : offset + limit]]

    async def get_by_id(self, doc_id: str):
        d = self._docs.get(doc_id)
        return dict(d) if d else None

    async def get_or_raise(self, doc_id: str):
        d = await self.get_by_id(doc_id)
        if not d:
            from app.core.exceptions import EntityNotFoundError
            raise EntityNotFoundError("FacultySubjectPreference", doc_id)
        return d

    async def _raw_create(self, doc_id: str, data: Dict[str, Any]):
        self._docs[doc_id] = dict(data)
        return dict(data)

    async def _raw_update(self, doc_id: str, updates: Dict[str, Any]):
        self._docs[doc_id].update(updates)
        return dict(self._docs[doc_id])

    create = _raw_create
    update = _raw_update

    async def _validate_preferences_items(self, department_id: str, items: List[Dict[str, Any]]):
        if len(items) > 3:
            raise RelationshipValidationError("At most 3 preferences may be submitted.")
        seen = set()
        for item in items:
            sid = item.get("subject_id")
            if sid in seen:
                raise RelationshipValidationError(f"Duplicate subject_id '{sid}' in preferences.")
            seen.add(sid)
            sub = self._subjects.get(sid)
            if not sub:
                raise RelationshipValidationError(f"Subject '{sid}' does not exist.")
            if sub.get("department_id") != department_id:
                raise RelationshipValidationError(
                    f"Subject '{sid}' does not belong to department '{department_id}'."
                )


def _sample_subjects_and_faculty():
    subjects = {
        "sub_ds": {"id": "sub_ds", "department_id": "dept_cse", "semester": 3, "name": "Data Structures", "subject_code": "BCS304"},
        "sub_os": {"id": "sub_os", "department_id": "dept_cse", "semester": 3, "name": "Operating Systems", "subject_code": "BCS303"},
        "sub_dbms": {"id": "sub_dbms", "department_id": "dept_cse", "semester": 3, "name": "DBMS", "subject_code": "BCS403"},
        "sub_ddco": {"id": "sub_ddco", "department_id": "dept_cse", "semester": 3, "name": "DDCO", "subject_code": "BCS302"},
        "sub_ece": {"id": "sub_ece", "department_id": "dept_ece", "semester": 3, "name": "Analog Circuits", "subject_code": "BEC302"},
    }
    faculties = {
        "fac_1": {"id": "fac_1", "department_id": "dept_cse", "name": "Prof. A"},
        "fac_2": {"id": "fac_2", "department_id": "dept_cse", "name": "Prof. B"},
    }
    return subjects, faculties


# ---------------------------------------------------------------------------
# 1. Academic Cycle & Stream Resolution + Unmapped Sections
# ---------------------------------------------------------------------------

def test_academic_cycle_and_stream_filtering_no_cross_stream_leak():
    first_year_subjects = [
        {"id": "phy_cse", "name": "Applied Physics for CSE", "semester": 1, "cycle": "PHYSICS", "stream": "CSE"},
        {"id": "phy_eee", "name": "Applied Physics for EEE", "semester": 1, "cycle": "PHYSICS", "stream": "EEE"},
        {"id": "chem_cse", "name": "Applied Chemistry for CSE", "semester": 1, "cycle": "CHEMISTRY", "stream": "CSE"},
        {"id": "math_both", "name": "Engineering Mathematics I", "semester": 1, "cycle": "BOTH", "stream": "ALL"},
    ]

    res_phy_cse = filter_subjects_for_section_metadata(
        first_year_subjects, semester=1, cycle="Physics", stream="CSE"
    )
    ids_phy_cse = {s["id"] for s in res_phy_cse["subjects"]}
    assert ids_phy_cse == {"phy_cse", "math_both"}
    assert "phy_eee" not in ids_phy_cse
    assert "chem_cse" not in ids_phy_cse

    res_chem_cse = filter_subjects_for_section_metadata(
        first_year_subjects, semester=1, cycle="Chemistry", stream="CSE"
    )
    ids_chem_cse = {s["id"] for s in res_chem_cse["subjects"]}
    assert ids_chem_cse == {"chem_cse", "math_both"}


def test_unmapped_sections_are_reported_without_guessing():
    sections = [
        {"id": "sec_1a", "name": "A", "department_id": "dept_basic_science", "academic_year": "2026-2027", "semester": 1, "cycle": None, "stream": None},
        {"id": "sec_1b", "name": "B", "department_id": "dept_basic_science", "academic_year": "2026-2027", "semester": 1, "cycle": "PHYSICS", "stream": None},
        {"id": "sec_1c", "name": "C", "department_id": "dept_basic_science", "academic_year": "2026-2027", "semester": 1, "cycle": "CHEMISTRY", "stream": "CSE"},
    ]
    unmapped = summarize_unmapped_sections(sections)
    assert len(unmapped) == 2
    assert {u["section_id"] for u in unmapped} == {"sec_1a", "sec_1b"}
    sec_1a = next(u for u in unmapped if u["section_id"] == "sec_1a")
    assert sec_1a["missing_fields"] == ["cycle", "stream"]


def test_sections_audit_and_patch_rbac():
    mock_sections = [
        {"id": "sec_1", "section": "A", "name": "A", "department_id": "dept_basic_science", "academic_year": "2026-2027", "semester": 1, "student_year": "1st Year", "student_count": 60, "cycle": None, "stream": None},
    ]
    coord_ctx = AuthContext(uid="coord_bs", email="bs@sode-edu.in", role=UserRole.BASIC_SCIENCE_COORDINATOR, department_id="dept_basic_science")

    with patch("app.routers.sections.section_repository.list_all", AsyncMock(return_value=mock_sections)), \
         patch("app.routers.sections.section_repository.get_or_raise", AsyncMock(return_value=mock_sections[0])), \
         patch("app.routers.sections.section_repository.update", AsyncMock(return_value={**mock_sections[0], "cycle": "PHYSICS", "stream": "CSE"})), \
         patch("app.routers.sections.cache_manager.invalidate_sections", AsyncMock()), \
         patch("app.routers.sections.cache_manager.invalidate_timetable", AsyncMock()):
        app.dependency_overrides[get_current_user_context] = lambda: coord_ctx
        try:
            client = TestClient(app)
            audit_resp = client.get("/api/v1/sections/audit/unmapped")
            assert audit_resp.status_code == 200
            assert audit_resp.json()["unmapped_count"] == 1

            patch_resp = client.patch("/api/v1/sections/sec_1", json={"cycle": "physics", "stream": "cse"})
            assert patch_resp.status_code == 200
            assert patch_resp.json()["cycle"] == "PHYSICS"
            assert patch_resp.json()["stream"] == "CSE"

            # Cross-department coordinator cannot patch another department's section
            other_coord = AuthContext(uid="coord_ece", email="ece@sode-edu.in", role=UserRole.DEPARTMENT_COORDINATOR, department_id="dept_ece")
            app.dependency_overrides[get_current_user_context] = lambda: other_coord
            cross_patch = client.patch("/api/v1/sections/sec_1", json={"cycle": "CHEMISTRY"})
            assert cross_patch.status_code == 403
        finally:
            app.dependency_overrides.clear()


def test_subjects_api_and_post_approval_http_403_lock():
    first_year_subjects = [
        {"id": "phy_cse", "name": "Applied Physics for CSE", "subject_code": "BPHYS102", "department_id": "dept_basic_science", "semester": 1, "credits": 4, "hours_per_week": 4, "lecture_hours": 3, "tutorial_hours": 0, "practical_hours": 2, "subject_type": "THEORY", "cycle": "PHYSICS", "stream": "CSE"},
        {"id": "phy_eee", "name": "Applied Physics for EEE", "subject_code": "BPHYE102", "department_id": "dept_basic_science", "semester": 1, "credits": 4, "hours_per_week": 4, "lecture_hours": 3, "tutorial_hours": 0, "practical_hours": 2, "subject_type": "THEORY", "cycle": "PHYSICS", "stream": "EEE"},
        {"id": "chem_cse", "name": "Applied Chemistry for CSE", "subject_code": "BCHES102", "department_id": "dept_basic_science", "semester": 1, "credits": 4, "hours_per_week": 4, "lecture_hours": 3, "tutorial_hours": 0, "practical_hours": 2, "subject_type": "THEORY", "cycle": "CHEMISTRY", "stream": "CSE"},
    ]
    bs_ctx = AuthContext(uid="coord_bs", email="bs@sode-edu.in", role=UserRole.BASIC_SCIENCE_COORDINATOR, department_id="dept_basic_science")
    fac_ctx = AuthContext(uid="fac_1", email="fac1@sode-edu.in", role=UserRole.FACULTY, department_id="dept_cse")

    with patch("app.routers.subjects.subject_repository.list_all", AsyncMock(return_value=first_year_subjects)):
        client = TestClient(app)
        try:
            app.dependency_overrides[get_current_user_context] = lambda: bs_ctx
            res = client.get("/api/v1/subjects/?semester=1&cycle=Physics&stream=CSE")
            assert res.status_code == 200
            ids = {s["id"] for s in res.json()}
            assert ids == {"phy_cse"}
        finally:
            app.dependency_overrides.clear()

    with patch("app.routers.preferences.subject_preference_repository.submit_preferences", AsyncMock(side_effect=AuthorizationError("Approved preferences are locked."))):
        client = TestClient(app)
        try:
            app.dependency_overrides[get_current_user_context] = lambda: fac_ctx
            r_locked = client.post("/api/v1/preferences/submit", json={
                "department_id": "dept_cse",
                "academic_year": "2026-2027",
                "semester": 3,
                "preferences": [{"subject_id": "sub_ds", "preference_rank": 1}],
            })
            assert r_locked.status_code == 403
        finally:
            app.dependency_overrides.clear()


# ---------------------------------------------------------------------------
# 2. Ranked Faculty Subject Preferences (0..3, Validation, Post-Approval Lock)
# ---------------------------------------------------------------------------

def test_faculty_preferences_0_to_3_validation_and_post_approval_lock():
    subjects, faculties = _sample_subjects_and_faculty()
    repo = _InMemoryPrefRepo(subjects, faculties)

    with patch.object(SubjectPreferenceRepository.__bases__[0], "create", new=lambda _self, doc_id, data: repo._raw_create(doc_id, data)), \
         patch.object(SubjectPreferenceRepository.__bases__[0], "update", new=lambda _self, doc_id, updates: repo._raw_update(doc_id, updates)):
        # 0 preferences allowed
        p0 = _run(repo.submit_preferences("fac_1", "dept_cse", "2026-2027", 3, []))
        assert p0["status"] == PreferenceStatus.PENDING.value
        assert p0["preferences"] == []
        assert p0["version"] == 1

        # Duplicate subject rejected
        with pytest.raises(RelationshipValidationError):
            _run(repo.submit_preferences("fac_1", "dept_cse", "2026-2027", 3, [
                {"subject_id": "sub_ds", "preference_rank": 1},
                {"subject_id": "sub_ds", "preference_rank": 2},
            ]))

        # Cross-department subject rejected
        with pytest.raises(AuthorizationError):
            _run(repo.submit_preferences("fac_1", "dept_cse", "2026-2027", 3, [
                {"subject_id": "sub_ece", "preference_rank": 1},
            ]))

        # 2 valid preferences succeed and bump version
        p2 = _run(repo.submit_preferences("fac_1", "dept_cse", "2026-2027", 3, [
            {"subject_id": "sub_ds", "preference_rank": 1},
            {"subject_id": "sub_os", "preference_rank": 2},
        ]))
        assert p2["version"] == 2
        assert len(p2["preferences"]) == 2

        # HOD approves -> faculty is now locked from editing
        approved = _run(repo.hod_review_preferences(
            p2["id"],
            PreferenceStatus.APPROVED,
            hod_comments="Approved as submitted.",
            actor_uid="hod_cse",
        ))
        assert approved["status"] == PreferenceStatus.APPROVED.value
        assert approved["approved_by"] == "hod_cse"

        with pytest.raises(AuthorizationError):
            _run(repo.submit_preferences("fac_1", "dept_cse", "2026-2027", 3, [
                {"subject_id": "sub_dbms", "preference_rank": 1},
            ]))


# ---------------------------------------------------------------------------
# 3. HOD Modify-and-Approve, Reapprove, History & Strict RBAC
# ---------------------------------------------------------------------------

def test_hod_modify_reapprove_history_and_rbac():
    subjects, faculties = _sample_subjects_and_faculty()
    repo = _InMemoryPrefRepo(subjects, faculties)
    with patch.object(SubjectPreferenceRepository.__bases__[0], "create", new=lambda _self, doc_id, data: repo._raw_create(doc_id, data)), \
         patch.object(SubjectPreferenceRepository.__bases__[0], "update", new=lambda _self, doc_id, updates: repo._raw_update(doc_id, updates)):
        sub = _run(repo.submit_preferences("fac_2", "dept_cse", "2026-2027", 3, [
            {"subject_id": "sub_ds", "preference_rank": 1},
            {"subject_id": "sub_os", "preference_rank": 2},
        ]))

        # Modify and approve
        mod = _run(repo.hod_review_preferences(
            sub["id"],
            PreferenceStatus.MODIFIED_AND_APPROVED,
            hod_comments="Prioritizing DBMS for Lab coverage",
            hod_modified_preferences=[
                {"subject_id": "sub_dbms", "preference_rank": 1},
                {"subject_id": "sub_ds", "preference_rank": 2},
            ],
            actor_uid="hod_cse",
        ))
        assert mod["status"] == PreferenceStatus.MODIFIED_AND_APPROVED.value
        assert [p["subject_id"] for p in get_effective_ranked_preferences(mod)] == ["sub_dbms", "sub_ds"]

        # Reapprove with updated order
        reapp = _run(repo.hod_review_preferences(
            sub["id"],
            PreferenceStatus.MODIFIED_AND_APPROVED,
            hod_comments="Adjusted rank 2 to DDCO",
            hod_modified_preferences=[
                {"subject_id": "sub_dbms", "preference_rank": 1},
                {"subject_id": "sub_ddco", "preference_rank": 2},
            ],
            actor_uid="hod_cse",
        ))
        assert len(reapp["approval_history"]) >= 3
        assert reapp["approval_history"][-1]["comments"] == "Adjusted rank 2 to DDCO"

    # RBAC via FastAPI routes: Coordinator cannot approve as HOD (403); Cross-dept HOD gets 403
    coord_ctx = AuthContext(uid="coord_cse", email="coord@sode-edu.in", role=UserRole.DEPARTMENT_COORDINATOR, department_id="dept_cse")
    other_hod_ctx = AuthContext(uid="hod_ece", email="hodece@sode-edu.in", role=UserRole.HOD, department_id="dept_ece")
    other_fac_ctx = AuthContext(uid="fac_other", email="other@sode-edu.in", role=UserRole.FACULTY, department_id="dept_cse")
    own_fac_ctx = AuthContext(uid="fac_2", email="fac2@sode-edu.in", role=UserRole.FACULTY, department_id="dept_cse")

    with patch("app.routers.preferences.subject_preference_repository.get_or_raise", AsyncMock(return_value=reapp)):
        client = TestClient(app)
        try:
            app.dependency_overrides[get_current_user_context] = lambda: coord_ctx
            r_coord = client.put(f"/api/v1/preferences/{sub['id']}/hod-review", json={"status": "APPROVED"})
            assert r_coord.status_code == 403

            app.dependency_overrides[get_current_user_context] = lambda: other_hod_ctx
            r_cross = client.put(f"/api/v1/preferences/{sub['id']}/hod-review", json={"status": "APPROVED"})
            assert r_cross.status_code == 403

            app.dependency_overrides[get_current_user_context] = lambda: other_fac_ctx
            r_hist_other = client.get(f"/api/v1/preferences/{sub['id']}/history")
            assert r_hist_other.status_code == 403

            app.dependency_overrides[get_current_user_context] = lambda: own_fac_ctx
            r_hist_own = client.get(f"/api/v1/preferences/{sub['id']}/history")
            assert r_hist_own.status_code == 200
            assert len(r_hist_own.json()["approval_history"]) == len(reapp["approval_history"])
        finally:
            app.dependency_overrides.clear()


# ---------------------------------------------------------------------------
# 4. Generation-Time Snapshot & Solver Honor of HOD-Modified Preferences
# ---------------------------------------------------------------------------

def test_generation_preference_snapshot_and_pending_fallback():
    prefs = [
        {
            "id": "p_app",
            "faculty_id": "fac_1",
            "department_id": "dept_cse",
            "academic_year": "2026-2027",
            "semester": 3,
            "status": "MODIFIED_AND_APPROVED",
            "preferences": [{"subject_id": "sub_ds", "preference_rank": 1}],
            "hod_modified_preferences": [{"subject_id": "sub_dbms", "preference_rank": 1}],
        },
        {
            "id": "p_pend",
            "faculty_id": "fac_2",
            "department_id": "dept_cse",
            "academic_year": "2026-2027",
            "semester": 3,
            "status": "PENDING",
            "preferences": [{"subject_id": "sub_os", "preference_rank": 1}],
        },
    ]
    frozen, meta = build_generation_preference_snapshot(
        prefs,
        academic_year="2026-2027",
        semester=3,
        department_id="dept_cse",
        faculty_ids_in_scope=["fac_1", "fac_2", "fac_3"],
    )
    assert meta["approved_count"] == 1
    assert meta["pending_fallback_count"] == 1
    assert any(
        e["faculty_id"] == "fac_3" and e["approval_source"] == "NO_PREFERENCES" and e["permanent_status"] == "NOT_SUBMITTED"
        for e in meta["entries"]
    )
    assert prefs[1]["status"] == "PENDING"  # Permanent record NOT mutated
    fac1_snap = next(f for f in frozen if f["faculty_id"] == "fac_1")
    assert fac1_snap["preferences"] == [{"subject_id": "sub_dbms", "preference_rank": 1}]


def test_solver_honors_hod_modified_preferences_and_allows_empty_preferences():
    sub_ds = Subject(
        id="sub_ds", name="Data Structures", subject_code="BCS304",
        department_id="dept_cse", semester=3, credits=3, hours_per_week=3,
        lecture_hours=3, tutorial_hours=0, practical_hours=0, subject_type=SubjectType.THEORY,
    )
    fac_1 = FacultyProfile(id="fac_1", name="Prof. A", email="a@sode-edu.in", department_id="dept_cse", max_weekly_hours=16)
    fac_nopref = FacultyProfile(id="fac_nopref", name="Prof. NoPref", email="np@sode-edu.in", department_id="dept_cse", max_weekly_hours=16)
    room_1 = Room(id="room_301", name="301", capacity=60, building_or_block="Main", is_available=True, availability_status="AVAILABLE")

    req = TimetableGenerationRequest(
        academic_year="2026-2027", semester=3, department_id="dept_cse", section="A", dry_run=True
    )
    res = timetable_solver.solve(
        request=req,
        subjects=[sub_ds],
        allotments=[
            {"id": "alt_1", "subject_id": "sub_ds", "faculty_id": "fac_1", "department_id": "dept_cse", "semester": 3, "section": "A", "academic_year": "2026-2027"},
            {"id": "alt_2", "subject_id": "sub_ds", "faculty_id": "fac_nopref", "department_id": "dept_cse", "semester": 3, "section": "A", "academic_year": "2026-2027"},
        ],
        faculty_profiles={"fac_1": fac_1, "fac_nopref": fac_nopref},
        rooms=[room_1],
        labs=[],
        faculty_preferences=[
            {
                "id": "p1",
                "faculty_id": "fac_1",
                "department_id": "dept_cse",
                "academic_year": "2026-2027",
                "semester": 3,
                "status": "MODIFIED_AND_APPROVED",
                "preferences": [{"subject_id": "sub_other", "preference_rank": 1}],
                "hod_modified_preferences": [{"subject_id": "sub_ds", "preference_rank": 1}],
            }
        ],
    )
    assert res.status in ("OPTIMAL", "FEASIBLE")
    assert res.scheduled_session_count == 3
    assert any(s["faculty_id"] == "fac_1" for s in res.slots)


# ---------------------------------------------------------------------------
# 5. First-Year Mapping Safety & Invalid Client Cycle/Stream Rejection
# ---------------------------------------------------------------------------

def _setup_first_year_mock_db(monkeypatch, sections_docs: List[Dict[str, Any]]):
    from tests.mock_firestore import MockFirestoreClient
    from app.core.firebase import firebase_manager
    from app.core.cache import cache_manager

    mock_db = MockFirestoreClient()
    monkeypatch.setattr(firebase_manager, "_db", mock_db)
    monkeypatch.setattr(firebase_manager, "_is_initialized", True)
    monkeypatch.setattr(cache_manager, "get", AsyncMock(return_value=None))
    monkeypatch.setattr(cache_manager, "set", AsyncMock(return_value=True))
    monkeypatch.setattr(type(cache_manager), "is_redis_active", property(lambda _self: False))

    def _seed(col_name: str, docs: List[Dict[str, Any]]):
        col = mock_db.collection(col_name)
        for doc in docs:
            col.document(doc["id"]).set(dict(doc))

    _seed("academicYears", [
        {"id": "2026-2027", "year_label": "2026-2027", "is_active": True, "working_days": ["MONDAY", "TUESDAY", "WEDNESDAY", "THURSDAY", "FRIDAY"]},
    ])
    _seed("sections", sections_docs)
    _seed("rooms", [
        {"id": "room_101", "name": "101", "room_number": "101", "capacity": 65, "room_type": "CLASSROOM", "building_or_block": "Main", "is_active": True, "is_available": True, "availability_status": "AVAILABLE"},
        {"id": "room_301", "name": "301", "room_number": "301", "capacity": 65, "room_type": "CLASSROOM", "department_id": "dept_cse", "building_or_block": "Main", "is_active": True, "is_available": True, "availability_status": "AVAILABLE"},
    ])
    _seed("fixedClassrooms", [
        {"id": "fc_fy_2026-2027_1_A", "department_id": None, "academic_year": "2026-2027", "semester": 1, "section": "A", "classroom_id": "room_101"},
        {"id": "fc_dept_cse_2026-2027_3_A", "department_id": "dept_cse", "academic_year": "2026-2027", "semester": 3, "section": "A", "classroom_id": "room_301"},
    ])
    _seed("faculty", [
        {"id": "fac_phy", "name": "Dr. Phy", "email": "phy@sode-edu.in", "department_id": "dept_physics", "max_weekly_hours": 16, "is_active": True},
        {"id": "fac_chem", "name": "Dr. Chem", "email": "chem@sode-edu.in", "department_id": "dept_chemistry", "max_weekly_hours": 16, "is_active": True},
        {"id": "fac_math", "name": "Dr. Math", "email": "math@sode-edu.in", "department_id": "dept_math", "max_weekly_hours": 16, "is_active": True},
        {"id": "fac_cse", "name": "Dr. CSE", "email": "cse@sode-edu.in", "department_id": "dept_cse", "max_weekly_hours": 16, "is_active": True},
    ])
    _seed("subjects", [
        {"id": "phy_cse", "name": "Applied Physics for CSE", "subject_code": "BPHYS102", "department_id": "dept_physics", "semester": 1, "credits": 3, "hours_per_week": 3, "lecture_hours": 3, "tutorial_hours": 0, "practical_hours": 0, "subject_type": "THEORY", "cycle": "PHYSICS", "stream": "CSE"},
        {"id": "phy_eee", "name": "Applied Physics for EEE", "subject_code": "BPHYE102", "department_id": "dept_physics", "semester": 1, "credits": 3, "hours_per_week": 3, "lecture_hours": 3, "tutorial_hours": 0, "practical_hours": 0, "subject_type": "THEORY", "cycle": "PHYSICS", "stream": "EEE"},
        {"id": "chem_cse", "name": "Applied Chemistry for CSE", "subject_code": "BCHES102", "department_id": "dept_chemistry", "semester": 1, "credits": 3, "hours_per_week": 3, "lecture_hours": 3, "tutorial_hours": 0, "practical_hours": 0, "subject_type": "THEORY", "cycle": "CHEMISTRY", "stream": "CSE"},
        {"id": "math_both", "name": "Engineering Mathematics I", "subject_code": "BMATS101", "department_id": "dept_math", "semester": 1, "credits": 3, "hours_per_week": 3, "lecture_hours": 3, "tutorial_hours": 0, "practical_hours": 0, "subject_type": "THEORY", "cycle": "BOTH", "stream": "ALL"},
        {"id": "sub_ds", "name": "Data Structures", "subject_code": "BCS304", "department_id": "dept_cse", "semester": 3, "credits": 3, "hours_per_week": 3, "lecture_hours": 3, "tutorial_hours": 0, "practical_hours": 0, "subject_type": "THEORY"},
    ])
    _seed("allotments", [
        {"id": "alt_phy_cse", "subject_id": "phy_cse", "faculty_id": "fac_phy", "department_id": "dept_basic_science", "academic_year": "2026-2027", "semester": 1, "section": "A", "weekly_hours_allocated": 3},
        {"id": "alt_phy_eee", "subject_id": "phy_eee", "faculty_id": "fac_phy", "department_id": "dept_basic_science", "academic_year": "2026-2027", "semester": 1, "section": "A", "weekly_hours_allocated": 3},
        {"id": "alt_chem_cse", "subject_id": "chem_cse", "faculty_id": "fac_chem", "department_id": "dept_basic_science", "academic_year": "2026-2027", "semester": 1, "section": "A", "weekly_hours_allocated": 3},
        {"id": "alt_math", "subject_id": "math_both", "faculty_id": "fac_math", "department_id": "dept_basic_science", "academic_year": "2026-2027", "semester": 1, "section": "A", "weekly_hours_allocated": 3},
        {"id": "alt_cse3", "subject_id": "sub_ds", "faculty_id": "fac_cse", "department_id": "dept_cse", "academic_year": "2026-2027", "semester": 3, "section": "A", "weekly_hours_allocated": 3},
    ])
    return mock_db


def test_first_year_mapped_cse_physics_section(monkeypatch):
    _setup_first_year_mock_db(monkeypatch, [
        {"id": "sec_1a", "section": "A", "department_id": None, "academic_year": "2026-2027", "semester": 1, "student_year": "1st Year", "student_count": 60, "cycle": "PHYSICS", "stream": "CSE"},
    ])
    bs_ctx = AuthContext(uid="coord_bs", email="bs@sode-edu.in", role=UserRole.BASIC_SCIENCE_COORDINATOR, department_id="dept_basic_science")
    app.dependency_overrides[get_current_user_context] = lambda: bs_ctx
    try:
        client = TestClient(app)
        res = client.post("/api/v1/timetables/generate", json={
            "academic_year": "2026-2027", "semester": 1, "department_id": None, "section": "A", "dry_run": True
        })
        assert res.status_code == 200
        scheduled_subs = {s["subject_id"] for s in res.json()["slots"]}
        assert scheduled_subs == {"phy_cse", "math_both"}
        assert "phy_eee" not in scheduled_subs
        assert "chem_cse" not in scheduled_subs
    finally:
        app.dependency_overrides.clear()


def test_first_year_mapped_cse_chemistry_section(monkeypatch):
    _setup_first_year_mock_db(monkeypatch, [
        {"id": "sec_1a", "section": "A", "department_id": None, "academic_year": "2026-2027", "semester": 1, "student_year": "1st Year", "student_count": 60, "cycle": "CHEMISTRY", "stream": "CSE"},
    ])
    bs_ctx = AuthContext(uid="coord_bs", email="bs@sode-edu.in", role=UserRole.BASIC_SCIENCE_COORDINATOR, department_id="dept_basic_science")
    app.dependency_overrides[get_current_user_context] = lambda: bs_ctx
    try:
        client = TestClient(app)
        res = client.post("/api/v1/timetables/generate", json={
            "academic_year": "2026-2027", "semester": 1, "department_id": None, "section": "A", "dry_run": True
        })
        assert res.status_code == 200
        scheduled_subs = {s["subject_id"] for s in res.json()["slots"]}
        assert scheduled_subs == {"chem_cse", "math_both"}
        assert "phy_cse" not in scheduled_subs
        assert "phy_eee" not in scheduled_subs
    finally:
        app.dependency_overrides.clear()


def test_first_year_unmapped_section_blocks_unsafe_allocation(monkeypatch):
    _setup_first_year_mock_db(monkeypatch, [
        {"id": "sec_1a", "section": "A", "department_id": None, "academic_year": "2026-2027", "semester": 1, "student_year": "1st Year", "student_count": 60, "cycle": None, "stream": None},
    ])
    bs_ctx = AuthContext(uid="coord_bs", email="bs@sode-edu.in", role=UserRole.BASIC_SCIENCE_COORDINATOR, department_id="dept_basic_science")
    app.dependency_overrides[get_current_user_context] = lambda: bs_ctx
    try:
        client = TestClient(app)
        res = client.post("/api/v1/timetables/generate", json={
            "academic_year": "2026-2027", "semester": 1, "department_id": None, "section": "A", "dry_run": True
        })
        assert res.status_code == 422
        assert "missing verified cycle, stream mapping" in res.json()["detail"].lower()
    finally:
        app.dependency_overrides.clear()


def test_invalid_client_supplied_stream_rejected(monkeypatch):
    _setup_first_year_mock_db(monkeypatch, [
        {"id": "sec_1a", "section": "A", "department_id": "dept_basic_science", "academic_year": "2026-2027", "semester": 1, "student_year": "1st Year", "student_count": 60, "cycle": None, "stream": None},
    ])
    bs_ctx = AuthContext(uid="coord_bs", email="bs@sode-edu.in", role=UserRole.BASIC_SCIENCE_COORDINATOR, department_id="dept_basic_science")
    app.dependency_overrides[get_current_user_context] = lambda: bs_ctx
    try:
        client = TestClient(app)
        assert client.get("/api/v1/subjects/?semester=1&stream=BOGUS").status_code == 422
        assert client.patch("/api/v1/sections/sec_1a", json={"stream": "BOGUS"}).status_code == 422
        assert client.post("/api/v1/timetables/generate", json={
            "academic_year": "2026-2027", "semester": 1, "department_id": None, "section": "A", "stream": "BOGUS", "dry_run": True
        }).status_code == 422
    finally:
        app.dependency_overrides.clear()


def test_invalid_client_supplied_cycle_rejected(monkeypatch):
    _setup_first_year_mock_db(monkeypatch, [
        {"id": "sec_1a", "section": "A", "department_id": "dept_basic_science", "academic_year": "2026-2027", "semester": 1, "student_year": "1st Year", "student_count": 60, "cycle": None, "stream": None},
    ])
    bs_ctx = AuthContext(uid="coord_bs", email="bs@sode-edu.in", role=UserRole.BASIC_SCIENCE_COORDINATOR, department_id="dept_basic_science")
    app.dependency_overrides[get_current_user_context] = lambda: bs_ctx
    try:
        client = TestClient(app)
        assert client.get("/api/v1/subjects/?semester=1&cycle=BIOLOGY").status_code == 422
        assert client.patch("/api/v1/sections/sec_1a", json={"cycle": "BIOLOGY"}).status_code == 422
        assert client.post("/api/v1/timetables/generate", json={
            "academic_year": "2026-2027", "semester": 1, "department_id": None, "section": "A", "cycle": "BIOLOGY", "dry_run": True
        }).status_code == 422
    finally:
        app.dependency_overrides.clear()


def test_non_first_year_generation_unaffected_by_missing_cycle_stream(monkeypatch):
    _setup_first_year_mock_db(monkeypatch, [
        {"id": "sec_3a", "section": "A", "department_id": "dept_cse", "academic_year": "2026-2027", "semester": 3, "student_year": "2nd Year", "student_count": 60, "cycle": None, "stream": None},
    ])
    coord_ctx = AuthContext(uid="coord_cse", email="cse@sode-edu.in", role=UserRole.DEPARTMENT_COORDINATOR, department_id="dept_cse")
    app.dependency_overrides[get_current_user_context] = lambda: coord_ctx
    try:
        client = TestClient(app)
        res = client.post("/api/v1/timetables/generate", json={
            "academic_year": "2026-2027", "semester": 3, "department_id": "dept_cse", "section": "A", "dry_run": True
        })
        assert res.status_code == 200
        assert {s["subject_id"] for s in res.json()["slots"]} == {"sub_ds"}
    finally:
        app.dependency_overrides.clear()
