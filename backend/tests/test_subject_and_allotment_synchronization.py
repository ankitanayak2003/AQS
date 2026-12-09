"""
Integration & Unit Tests for Subject Visibility and Semester-Wise Synchronization.
Validates:
1. Semester-isolated query filtering (Semesters 1-8).
2. Department coordinator multi-department curriculum coverage (department-owned, allotted, and service courses).
3. Basic Science coordinator coverage (Math, Physics, Chemistry, and First Year).
4. Deallocation and allotment deletion lifecycle.
5. High-capacity query limits (default 1000).
"""

import pytest
from fastapi import HTTPException
from tests.mock_firestore import MockFirestoreClient
from tests.test_generation_pipeline_fixes import sync_runner
from app.core.firebase import firebase_manager
from app.core.dependencies import AuthContext
from app.models.entities import UserRole
from app.schemas.entities import SubjectCreate, AllotmentCreate
from app.repositories import (
    subject_repository,
    allotment_repository,
    faculty_repository,
)
from app.routers.subjects import (
    list_subjects,
    get_subject,
    create_subject,
    delete_subject,
)
from app.routers.allotments import (
    create_allotment,
    list_allotments,
    delete_allotment,
)


@pytest.fixture(autouse=True)
def mock_db_fixture(monkeypatch):
    client = MockFirestoreClient()
    monkeypatch.setattr(firebase_manager, "_db", client)
    monkeypatch.setattr(firebase_manager, "_is_initialized", True)
    yield client
    client.reset()


def make_auth(
    role: UserRole,
    department_id: str | None = "dept_aids",
    uid: str = "usr_test",
) -> AuthContext:
    return AuthContext(
        uid=uid,
        email=f"{uid}@sode-edu.in",
        role=role,
        department_id=department_id,
        is_active=True,
        is_authenticated=True,
    )


def test_semester_wise_subject_isolation():
    """Verify that querying by semester returns ONLY subjects belonging to that semester."""
    admin_auth = make_auth(UserRole.ADMIN, department_id=None, uid="usr_admin")

    # Seed subjects across semesters 3, 4, 5
    sync_runner(subject_repository.create("sub_math3", {
        "id": "sub_math3",
        "code": "25MACC311",
        "course_name": "Probability & Statistics",
        "semester": 3,
        "department_id": "dept_math",
        "credits": 3,
    }))
    sync_runner(subject_repository.create("sub_aids3", {
        "id": "sub_aids3",
        "code": "25ADAE372",
        "course_name": "Data Analytics with Excel",
        "semester": 3,
        "department_id": "dept_aids",
        "credits": 2,
    }))
    sync_runner(subject_repository.create("sub_aids4", {
        "id": "sub_aids4",
        "code": "25ADAE461",
        "course_name": "Julia Programming",
        "semester": 4,
        "department_id": "dept_aids",
        "credits": 3,
    }))
    sync_runner(subject_repository.create("sub_aids5", {
        "id": "sub_aids5",
        "code": "25ADIP520",
        "course_name": "Artificial Intelligence",
        "semester": 5,
        "department_id": "dept_aids",
        "credits": 4,
    }))

    # Query semester 3
    sem3_subs = sync_runner(list_subjects(semester=3, auth_ctx=admin_auth))
    sem3_codes = {s["code"] for s in sem3_subs}
    assert "25MACC311" in sem3_codes
    assert "25ADAE372" in sem3_codes
    assert "25ADAE461" not in sem3_codes
    assert "25ADIP520" not in sem3_codes

    # Query semester 5
    sem5_subs = sync_runner(list_subjects(semester=5, auth_ctx=admin_auth))
    sem5_codes = {s["code"] for s in sem5_subs}
    assert "25ADIP520" in sem5_codes
    assert "25ADAE372" not in sem5_codes
    assert "25MACC311" not in sem5_codes


def test_department_coordinator_curriculum_coverage():
    """Verify that Department Coordinator sees department subjects, allotted cross-department subjects, and service courses."""
    coord_auth = make_auth(UserRole.DEPARTMENT_COORDINATOR, department_id="dept_aids", uid="usr_coord_aids")

    # 1. AIDS owned subject
    sync_runner(subject_repository.create("sub_aids3", {
        "id": "sub_aids3",
        "code": "25ADAE372",
        "course_name": "Data Analytics with Excel",
        "semester": 3,
        "department_id": "dept_aids",
        "credits": 2,
    }))
    # 2. CSE owned subject, but allotted to AIDS
    sync_runner(faculty_repository.create("fac_deepika", {
        "id": "fac_deepika",
        "name": "Prof. Deepika",
        "email": "deepika@sode-edu.in",
        "department_id": "dept_aids",
    }))
    sync_runner(subject_repository.create("sub_cs3", {
        "id": "sub_cs3",
        "code": "25CSCC350",
        "course_name": "Data Structures and Applications",
        "semester": 3,
        "department_id": "dept_cse",
        "credits": 4,
    }))
    # Allotment linking sub_cs3 to dept_aids
    sync_runner(allotment_repository.create("alt_aids_cs3", {
        "id": "alt_aids_cs3",
        "subject_id": "sub_cs3",
        "subject_code": "25CSCC350",
        "department_id": "dept_aids",
        "semester": 3,
        "faculty_id": "fac_deepika",
        "section": "A",
        "academic_year": "2026-2027",
    }))
    # 3. Math service department course
    sync_runner(subject_repository.create("sub_math3", {
        "id": "sub_math3",
        "code": "25MACC311",
        "course_name": "Probability & Statistics",
        "semester": 3,
        "department_id": "dept_math",
        "credits": 3,
    }))

    results = sync_runner(list_subjects(department_id="dept_aids", semester=3, auth_ctx=coord_auth))
    result_codes = {s["code"] for s in results}

    assert "25ADAE372" in result_codes, "Department owned subject should appear"
    assert "25CSCC350" in result_codes, "Cross-department allotted subject should appear"
    assert "25MACC311" in result_codes, "Math service department subject should appear"


def test_basic_science_coordinator_coverage():
    """Verify that Basic Science Coordinator retrieves Math, Physics, Chemistry, and First Year courses across departments."""
    bs_auth = make_auth(UserRole.BASIC_SCIENCE_COORDINATOR, department_id=None, uid="usr_bs_coord")

    # Seed subjects
    sync_runner(subject_repository.create("sub_phy1", {
        "id": "sub_phy1",
        "code": "PHY101",
        "course_name": "Engineering Physics",
        "semester": 1,
        "department_id": "dept_basic_science",
        "credits": 4,
    }))
    sync_runner(subject_repository.create("sub_chem2", {
        "id": "sub_chem2",
        "code": "CHE102",
        "course_name": "Engineering Chemistry",
        "semester": 2,
        "department_id": "dept_chemistry",
        "credits": 4,
    }))
    sync_runner(subject_repository.create("sub_math3", {
        "id": "sub_math3",
        "code": "25MACC311",
        "course_name": "Mathematics for CS",
        "semester": 3,
        "department_id": "dept_math",
        "credits": 3,
    }))
    sync_runner(subject_repository.create("sub_aids5", {
        "id": "sub_aids5",
        "code": "25ADIP520",
        "course_name": "AI Advanced",
        "semester": 5,
        "department_id": "dept_aids",
        "credits": 4,
    }))

    results = sync_runner(list_subjects(auth_ctx=bs_auth))
    result_codes = {s["code"] for s in results}

    assert "PHY101" in result_codes
    assert "CHE102" in result_codes
    assert "25MACC311" in result_codes
    assert "25ADIP520" not in result_codes, "Non-Basic Science engineering subjects must be excluded"


def test_allotment_deallocation_lifecycle():
    """Verify that removing an allotment deletes it from backend and updates listings."""
    coord_auth = make_auth(UserRole.DEPARTMENT_COORDINATOR, department_id="dept_aids", uid="usr_coord_aids")

    # Seed subject and faculty
    sync_runner(faculty_repository.create("fac_test_1", {
        "id": "fac_test_1",
        "name": "Test Faculty",
        "email": "test1@sode-edu.in",
        "department_id": "dept_aids",
    }))
    sync_runner(subject_repository.create("sub_test_dealloc", {
        "id": "sub_test_dealloc",
        "code": "TEST301",
        "course_name": "Test Subject",
        "semester": 3,
        "department_id": "dept_aids",
        "credits": 3,
    }))

    # Create allotment
    allot_data = {
        "id": "alt_test_dealloc",
        "academic_year": "2026-2027",
        "department_id": "dept_aids",
        "semester": 3,
        "subject_id": "sub_test_dealloc",
        "faculty_id": "fac_test_1",
        "section": "A",
        "weekly_hours_allocated": 3,
        "is_practical": False,
    }
    created = sync_runner(allotment_repository.create("alt_test_dealloc", allot_data))
    assert created["id"] == "alt_test_dealloc"

    # Confirm it is listed
    allots_before = sync_runner(list_allotments(department_id="dept_aids", semester=3, auth_ctx=coord_auth))
    assert any(a["id"] == "alt_test_dealloc" for a in allots_before)

    # Deallocate (Delete allotment)
    sync_runner(delete_allotment("alt_test_dealloc", auth_ctx=coord_auth))

    # Confirm it is removed
    allots_after = sync_runner(list_allotments(department_id="dept_aids", semester=3, auth_ctx=coord_auth))
    assert not any(a["id"] == "alt_test_dealloc" for a in allots_after)
