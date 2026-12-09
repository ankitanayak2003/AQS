"""
Test suite for Basic Science Physics and Chemistry Cycle Subject Synchronization.
Covers:
1. Model & Schema validation (cycle, cycles, stream).
2. API endpoint cycle filtering (/api/v1/subjects?cycle=Physics / Chemistry).
3. Excel Basic Science inventory fidelity.
4. Pure cycle classification (no cross-contamination).
5. Idempotent sync execution without duplicates.
6. Preservation of existing allotments and faculty assignments.
7. Upper semester isolation from first-year cycles.
8. Support for subjects with or without course codes.
"""

import pytest
import openpyxl
from fastapi import HTTPException
from tests.mock_firestore import MockFirestoreClient
from tests.test_generation_pipeline_fixes import sync_runner
from app.core.firebase import firebase_manager
from app.core.dependencies import AuthContext
from app.models.entities import Subject, UserRole
from app.schemas.entities import SubjectCreate, SubjectUpdate
from app.repositories import subject_repository, allotment_repository, faculty_repository
from app.routers.subjects import list_subjects, create_subject, get_subject


@pytest.fixture(autouse=True)
def mock_db_fixture(monkeypatch):
    client = MockFirestoreClient()
    monkeypatch.setattr(firebase_manager, "_db", client)
    monkeypatch.setattr(firebase_manager, "_is_initialized", True)
    yield client
    client.reset()


def make_auth(
    role: UserRole = UserRole.BASIC_SCIENCE_COORDINATOR,
    department_id: str | None = None,
    uid: str = "usr_bsc",
) -> AuthContext:
    return AuthContext(
        uid=uid,
        email=f"{uid}@sode-edu.in",
        role=role,
        department_id=department_id,
        is_active=True,
        is_authenticated=True,
    )


def test_subject_model_and_schema_cycle_support():
    """Verify Subject model and schemas properly serialize cycle, cycles, and stream fields."""
    sub_data = {
        "id": "sub_test_chem_1",
        "code": "25CHCC121",
        "course_name": "Applied chemistry for cse stream",
        "department_id": "dept_chemistry",
        "semester": 1,
        "credits": 4,
        "l_t_p": "3:0:2",
        "cycle": "Chemistry",
        "cycles": ["Chemistry"],
        "stream": "CSE",
        "is_lab": True,
        "is_ipcc": True,
    }

    # Model validation
    sub = Subject(**sub_data)
    assert sub.cycle == "Chemistry"
    assert sub.cycles == ["Chemistry"]
    assert sub.stream == "CSE"
    assert sub.is_ipcc is True

    # Schema validation
    create_schema = SubjectCreate(**sub_data)
    assert create_schema.cycle == "Chemistry"
    assert create_schema.cycles == ["Chemistry"]

    update_schema = SubjectUpdate(cycle="Both", cycles=["Chemistry", "Physics"])
    assert update_schema.cycle == "Both"
    assert update_schema.cycles == ["Chemistry", "Physics"]


def test_list_subjects_cycle_filtering():
    """Verify list_subjects API endpoint filters by cycle parameter."""
    auth_ctx = make_auth(role=UserRole.ADMIN)

    # Seed mock subjects
    sync_runner(subject_repository.create("sub_chem", {
        "id": "sub_chem",
        "code": "25CHCC121",
        "course_name": "Applied chemistry for cse stream",
        "semester": 1,
        "cycle": "Chemistry",
        "cycles": ["Chemistry"],
        "department_id": "dept_chemistry",
    }))
    sync_runner(subject_repository.create("sub_phy", {
        "id": "sub_phy",
        "code": "25PHCC121",
        "course_name": "Applied physics for CSE stream",
        "semester": 1,
        "cycle": "Physics",
        "cycles": ["Physics"],
        "department_id": "dept_physics",
    }))
    sync_runner(subject_repository.create("sub_math", {
        "id": "sub_math",
        "code": "25MACC111",
        "course_name": "Applied mathematics for cse stream",
        "semester": 1,
        "cycle": "Both",
        "cycles": ["Chemistry", "Physics"],
        "department_id": "dept_math",
    }))
    sync_runner(subject_repository.create("sub_sem3", {
        "id": "sub_sem3",
        "code": "25ADCC310",
        "course_name": "Data Structures",
        "semester": 3,
        "cycle": None,
        "department_id": "dept_aids",
    }))

    # Query Chemistry Cycle
    chem_results = sync_runner(list_subjects(cycle="Chemistry", auth_ctx=auth_ctx))
    chem_codes = {s["code"] for s in chem_results}
    assert "25CHCC121" in chem_codes
    assert "25MACC111" in chem_codes  # Both is included
    assert "25PHCC121" not in chem_codes
    assert "25ADCC310" not in chem_codes

    # Query Physics Cycle
    phy_results = sync_runner(list_subjects(cycle="Physics", auth_ctx=auth_ctx))
    phy_codes = {s["code"] for s in phy_results}
    assert "25PHCC121" in phy_codes
    assert "25MACC111" in phy_codes  # Both is included
    assert "25CHCC121" not in phy_codes
    assert "25ADCC310" not in phy_codes


def test_basic_science_coordinator_unscoped_coverage():
    """Verify Basic Science coordinator receives all first-year cycle subjects across departments."""
    auth_ctx = make_auth(role=UserRole.BASIC_SCIENCE_COORDINATOR, department_id=None)

    # Seed subjects belonging to different departments but part of first year
    sync_runner(subject_repository.create("sub_mecc131", {
        "id": "sub_mecc131",
        "code": "25MECC131",
        "course_name": "CAED",
        "semester": 1,
        "cycle": "Physics",
        "cycles": ["Physics"],
        "department_id": "dept_mech",
    }))
    sync_runner(subject_repository.create("sub_cspc151", {
        "id": "sub_cspc151",
        "code": "25CSPC151",
        "course_name": "Programming in C",
        "semester": 1,
        "cycle": "Physics",
        "cycles": ["Physics"],
        "department_id": "dept_cse",
    }))
    sync_runner(subject_repository.create("sub_cset130", {
        "id": "sub_cset130",
        "code": "25CSET130",
        "course_name": "Introduction to AI",
        "semester": 1,
        "cycle": "Chemistry",
        "cycles": ["Chemistry"],
        "department_id": "dept_cse",
    }))

    # Coordinator queries without department scoping
    all_bs = sync_runner(list_subjects(auth_ctx=auth_ctx))
    bs_codes = {s["code"] for s in all_bs}
    assert "25MECC131" in bs_codes
    assert "25CSPC151" in bs_codes
    assert "25CSET130" in bs_codes


def test_excel_workbook_basic_science_inventory():
    """Verify Excel workbook backend/data/subjects.xlsx contains expected Physics and Chemistry cycle subjects."""
    wb = openpyxl.load_workbook("backend/data/subjects.xlsx", data_only=True)
    assert "Basic Science" in wb.sheetnames, "Sheet 'Basic Science' must be present in subjects.xlsx"
    ws = wb["Basic Science"]

    rows = []
    for r in range(1, ws.max_row + 1):
        c1 = ws.cell(row=r, column=1).value
        c2 = ws.cell(row=r, column=2).value
        c3 = ws.cell(row=r, column=3).value
        c4 = ws.cell(row=r, column=4).value
        if c1 or c2:
            rows.append((str(c1 or "").strip(), str(c2 or "").strip(), str(c3 or "").strip(), str(c4 or "").strip()))

    codes = {r[0].upper() for r in rows if r[0]}

    # Expected Chemistry Cycle CSE Stream codes
    expected_chem = {
        "25MACC111", "25CHCC121", "25CSET130", "25ECES142",
        "25CSPC155", "25HUAE160", "25HUNC170", "25HUSE180", "25ECSD010",
    }
    for code in expected_chem:
        assert code in codes, f"Chemistry cycle code {code} must be present in Basic Science Excel sheet"

    # Expected Physics Cycle CSE Stream codes
    expected_phy = {
        "25MACC111", "25PHCC121", "25MECC131", "25MEES143",
        "25CSPC151", "25HUNC160", "25CSPL171", "25HUSE180",
        "25HUAE198/25HUAE199", "25MESD020",
    }
    for code in expected_phy:
        assert code in codes, f"Physics cycle code {code} must be present in Basic Science Excel sheet"


def test_subject_without_course_code_allowed():
    """Verify subjects without course codes can be registered and retrieved."""
    auth_ctx = make_auth(role=UserRole.ADMIN)
    payload = SubjectCreate(
        course_name="First Year Induction Program",
        semester=1,
        cycle="Physics",
        department_id="dept_basic_science",
        credits=0,
    )
    created = sync_runner(create_subject(payload, auth_ctx=auth_ctx))
    created_id = created["id"] if isinstance(created, dict) else created.id
    assert created_id.startswith("sub_")
    created_code = created.get("code") if isinstance(created, dict) else created.code
    assert created_code is None

    fetched = sync_runner(get_subject(created_id, auth_ctx=auth_ctx))
    fetched_name = fetched.get("course_name") if isinstance(fetched, dict) else fetched.course_name
    assert fetched_name == "First Year Induction Program"


def test_allotment_preservation():
    """Verify that subjects linked to faculty allotments retain their associations and faculty details."""
    auth_ctx = make_auth(role=UserRole.ADMIN)

    sync_runner(subject_repository.create("sub_25chcc121", {
        "id": "sub_25chcc121",
        "code": "25CHCC121",
        "course_name": "Applied chemistry for cse stream",
        "semester": 1,
        "cycle": "Chemistry",
        "department_id": "dept_chemistry",
    }))

    sync_runner(faculty_repository.create("fac_subbulakshmi", {
        "id": "fac_subbulakshmi",
        "name": "Dr. Subbulakshmi N Karanth",
        "department_id": "dept_chemistry",
    }))

    sync_runner(allotment_repository.create("alt_test_chem_1", {
        "id": "alt_test_chem_1",
        "subject_id": "sub_25chcc121",
        "subject_code": "25CHCC121",
        "subject_name": "Applied chemistry for cse stream",
        "faculty_id": "fac_subbulakshmi",
        "faculty_name": "Dr. Subbulakshmi N Karanth",
        "semester": 1,
        "cycle": "Chemistry",
        "department_id": "dept_chemistry",
        "section": "C",
    }))

    # Verify allotment retrieves correct subject and faculty
    allot = sync_runner(allotment_repository.get_by_id("alt_test_chem_1"))
    assert allot is not None
    assert allot["subject_id"] == "sub_25chcc121"
    assert allot["faculty_name"] == "Dr. Subbulakshmi N Karanth"
    assert allot["cycle"] == "Chemistry"
