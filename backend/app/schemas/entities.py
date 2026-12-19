"""
Request and Response validation schemas for all Firestore collections.
Provides separate Create, Update, and Response definitions.
"""

from typing import List, Optional, Any, Dict
import math
from pydantic import BaseModel, Field, model_validator, field_validator
from app.models.entities import (
    UserRole,
    FacultyDesignation,
    SubjectType,
    RoomType,
    LabType,
    DayOfWeek,
    TimetableStatus,
    SemesterType,
    EMAIL_REGEX,
    PreferenceStatus,
    RankedSubjectPreference,
    FacultySubjectPreference,
    PracticalBatch,
    FixedClassroomAssignment,
    SourceType,
    VerificationStatus,
    Department,
    AcademicYear,
    Section,
    InstitutionalAssignment,
    LabBatchRecord,
    GenerationRun,
)


# =====================================================================
# 1. User Schemas
# =====================================================================

class UserRoleAssignmentSchema(BaseModel):
    role: UserRole
    department_id: Optional[str] = None


class UserCreate(BaseModel):
    id: str = Field(min_length=1, max_length=128, description="User ID or Firebase Auth UID")
    email: str = Field(description="Valid email address or placeholder")
    display_name: str = Field(min_length=1, max_length=100)
    role: UserRole = UserRole.STUDENT_VIEWER
    department_id: Optional[str] = None
    roles: List[UserRole] = Field(default_factory=list)
    role_assignments: List[UserRoleAssignmentSchema] = Field(default_factory=list)
    is_active: bool = True


class UserUpdate(BaseModel):
    display_name: Optional[str] = Field(default=None, min_length=1, max_length=100)
    role: Optional[UserRole] = None
    department_id: Optional[str] = None
    roles: Optional[List[UserRole]] = None
    role_assignments: Optional[List[UserRoleAssignmentSchema]] = None
    is_active: Optional[bool] = None


# =====================================================================
# 2. Faculty Schemas
# =====================================================================

class FacultyCreate(BaseModel):
    id: Optional[str] = Field(default=None, max_length=100, description="e.g. fac_dept_aids_dr_tejaswini_h. Auto-generated if omitted.")
    name: str = Field(min_length=1, max_length=100)
    email: str = Field(description="Email address or placeholder")
    department_id: str = Field(min_length=2, max_length=50)
    designation: FacultyDesignation = FacultyDesignation.ASSISTANT_PROFESSOR
    max_weekly_hours: int = Field(default=16, ge=4, le=40)
    min_weekly_hours: int = Field(default=12, ge=0, le=24)
    specializations: List[str] = Field(default_factory=list)
    is_placeholder: bool = False
    data_status: str = "COMPLETE"
    notes: Optional[str] = None
    has_login_access: bool = False
    is_active: bool = True


class FacultyUpdate(BaseModel):
    name: Optional[str] = Field(default=None, min_length=1, max_length=100)
    email: Optional[str] = None
    department_id: Optional[str] = None
    designation: Optional[FacultyDesignation] = None
    max_weekly_hours: Optional[int] = Field(default=None, ge=4, le=40)
    min_weekly_hours: Optional[int] = Field(default=None, ge=0, le=24)
    specializations: Optional[List[str]] = None
    is_placeholder: Optional[bool] = None
    data_status: Optional[str] = None
    notes: Optional[str] = None
    has_login_access: Optional[bool] = None
    is_active: Optional[bool] = None


class FacultyLoginProvisionRequest(BaseModel):
    password: Optional[str] = Field(default="123456", min_length=6, description="Initial temporary password if creating user")
    enable_login: bool = Field(default=True, description="Whether login is enabled or revoked")


class FacultyLoginProvisionResponse(BaseModel):
    faculty_id: str
    email: str
    uid: Optional[str] = None
    has_login_access: bool
    is_active: bool
    message: str


# =====================================================================
# 3. Subject Schemas
# =====================================================================

class SubjectCreate(BaseModel):
    id: Optional[str] = Field(default=None, max_length=100, description="Optional custom ID. Auto-generated if omitted.")
    code: Optional[str] = Field(default=None, max_length=20, description="Optional VTU Course Code")
    course_name: Optional[str] = Field(default=None, min_length=1, max_length=150)
    title: Optional[str] = Field(default=None, min_length=1, max_length=150)
    department_id: Optional[str] = None
    semester: int = Field(default=3, ge=1, le=8)
    credits: int = Field(default=3, ge=0, le=10)
    l_t_p: str = Field(default="3:0:0")
    lecture_hours: Optional[int] = Field(default=None, ge=0, le=10)
    tutorial_hours: Optional[int] = Field(default=None, ge=0, le=10)
    practical_hours: Optional[int] = Field(default=None, ge=0, le=10)
    course_type: Optional[str] = Field(default="Theory")
    subject_type: Optional[SubjectType] = None
    weekly_hours: Optional[int] = Field(default=None, ge=0, le=20)
    is_lab: bool = False
    lab_batch_count: int = Field(default=1, ge=1, le=4)
    preferred_room_type: str = Field(default="CLASSROOM")
    academic_scheme: Optional[str] = "VTU Autonomous 2022/2025 Scheme"
    is_ipcc: bool = False
    requires_lab: bool = False
    requires_batch_split: bool = False
    source_type: Optional[SourceType] = SourceType.EXCEL
    source_url: Optional[str] = None
    source_reference: Optional[str] = None
    verification_status: Optional[VerificationStatus] = VerificationStatus.VERIFIED
    last_verified_at: Optional[str] = None
    verification_notes: Optional[str] = None
    cycle: Optional[str] = Field(default=None, description="Cycle name, e.g. Physics, Chemistry, Both")
    cycles: Optional[List[str]] = Field(default=None, description="List of cycles where subject is taught")
    stream: Optional[str] = Field(default=None, description="Stream name, e.g. CSE, EEE, ME")
    is_placeholder: bool = False
    data_status: str = "COMPLETE"

    @model_validator(mode="before")
    @classmethod
    def sync_subject_create(cls, data: Any) -> Any:
        if isinstance(data, dict):
            name = data.get("course_name") or data.get("title") or data.get("name")
            if name:
                data["course_name"] = name
                data["title"] = name
            ctype = data.get("course_type") or data.get("subject_type") or "Theory"
            data["course_type"] = str(ctype)
            if str(ctype).upper() in ("LAB", "SUBJECTTYPE.LAB", "PCCL") or "IPCC" in str(ctype).upper():
                data["is_lab"] = True
            ltp = data.get("l_t_p")
            if ltp and isinstance(ltp, str) and ":" in ltp:
                parts = ltp.split(":")
                if len(parts) == 3:
                    try:
                        l, t, p = int(parts[0]), int(parts[1]), int(parts[2])
                        if data.get("lecture_hours") is None:
                            data["lecture_hours"] = l
                        if data.get("tutorial_hours") is None:
                            data["tutorial_hours"] = t
                        if data.get("practical_hours") is None:
                            data["practical_hours"] = p
                        if p > 0:
                            data["is_lab"] = True
                        if data.get("weekly_hours") is None:
                            data["weekly_hours"] = max(1, l + t + p)
                    except ValueError:
                        pass
        return data


class SubjectUpdate(BaseModel):
    course_name: Optional[str] = Field(default=None, min_length=1, max_length=150)
    title: Optional[str] = Field(default=None, min_length=1, max_length=150)
    code: Optional[str] = Field(default=None, max_length=20)
    department_id: Optional[str] = None
    semester: Optional[int] = Field(default=None, ge=1, le=8)
    credits: Optional[int] = Field(default=None, ge=0, le=10)
    l_t_p: Optional[str] = None
    lecture_hours: Optional[int] = Field(default=None, ge=0, le=10)
    tutorial_hours: Optional[int] = Field(default=None, ge=0, le=10)
    practical_hours: Optional[int] = Field(default=None, ge=0, le=10)
    course_type: Optional[str] = None
    subject_type: Optional[SubjectType] = None
    weekly_hours: Optional[int] = Field(default=None, ge=0, le=20)
    is_lab: Optional[bool] = None
    lab_batch_count: Optional[int] = Field(default=None, ge=0)
    preferred_room_type: Optional[str] = None
    academic_scheme: Optional[str] = None
    is_ipcc: Optional[bool] = None
    requires_lab: Optional[bool] = None
    requires_batch_split: Optional[bool] = None
    source_type: Optional[SourceType] = None
    source_url: Optional[str] = None
    source_reference: Optional[str] = None
    verification_status: Optional[VerificationStatus] = None
    last_verified_at: Optional[str] = None
    verification_notes: Optional[str] = None
    cycle: Optional[str] = None
    cycles: Optional[List[str]] = None
    stream: Optional[str] = None
    is_placeholder: Optional[bool] = None
    data_status: Optional[str] = None

    @model_validator(mode="before")
    @classmethod
    def sync_subject_update(cls, data: Any) -> Any:
        if isinstance(data, dict):
            name = data.get("course_name") or data.get("title")
            if name:
                data["course_name"] = name
                data["title"] = name
            ctype = data.get("course_type") or data.get("subject_type")
            if ctype:
                data["course_type"] = str(ctype)
        return data


# =====================================================================
# 4. Room Schemas
# =====================================================================

class RoomCreate(BaseModel):
    id: Optional[str] = Field(default=None, min_length=2, max_length=100, description="e.g. room_ab04, lab_f101")
    name: str = Field(min_length=1, max_length=100)
    room_number: Optional[str] = None
    room_type: RoomType = RoomType.CLASSROOM
    ownership_type: str = "DEPARTMENT"  # DEPARTMENT, SHARED, INSTITUTIONAL
    shared_departments: List[str] = Field(default_factory=list)
    capacity: int = Field(default=60, ge=5, le=500)
    building_or_block: Optional[str] = None
    department_id: Optional[str] = None
    is_active: bool = True
    is_available: bool = True
    availability_status: str = "AVAILABLE"
    is_external: bool = False
    location: Optional[str] = None
    notes: Optional[str] = None
    source_type: Optional[SourceType] = SourceType.EXCEL
    source_url: Optional[str] = None
    source_reference: Optional[str] = None
    verification_status: Optional[VerificationStatus] = VerificationStatus.VERIFIED
    last_verified_at: Optional[str] = None
    verification_notes: Optional[str] = None
    created_by: Optional[str] = None


class RoomUpdate(BaseModel):
    name: Optional[str] = Field(default=None, min_length=1, max_length=100)
    room_number: Optional[str] = None
    room_type: Optional[RoomType] = None
    ownership_type: Optional[str] = None
    shared_departments: Optional[List[str]] = None
    capacity: Optional[int] = Field(default=None, ge=5, le=500)
    building_or_block: Optional[str] = None
    department_id: Optional[str] = None
    is_active: Optional[bool] = None
    is_available: Optional[bool] = None
    availability_status: Optional[str] = None
    is_external: Optional[bool] = None
    location: Optional[str] = None
    notes: Optional[str] = None
    source_type: Optional[SourceType] = None
    source_url: Optional[str] = None
    source_reference: Optional[str] = None
    verification_status: Optional[VerificationStatus] = None
    last_verified_at: Optional[str] = None
    verification_notes: Optional[str] = None
    updated_by: Optional[str] = None


# =====================================================================
# 4b. Fixed Classroom Schemas (Provisional Allocation)
# =====================================================================

class FixedClassroomCreate(BaseModel):
    id: Optional[str] = None
    department_id: str
    academic_year: str = Field(pattern=r"^\d{4}-\d{4}$")
    semester: int = Field(ge=1, le=8)
    student_year: Optional[str] = None
    section: str = Field(min_length=1, max_length=5)
    classroom_id: Optional[str] = None
    classroom_name: Optional[str] = None
    capacity: int = Field(default=60, ge=10, le=300)
    allocation_status: str = "PROVISIONAL"
    is_provisional: bool = True
    notes: Optional[str] = None


class FixedClassroomUpdate(BaseModel):
    classroom_id: Optional[str] = None
    classroom_name: Optional[str] = None
    capacity: Optional[int] = Field(default=None, ge=10, le=300)
    allocation_status: Optional[str] = None
    is_provisional: Optional[bool] = None
    notes: Optional[str] = None


# =====================================================================
# 5. Lab Schemas
# =====================================================================

class LabCreate(BaseModel):
    id: str = Field(min_length=2, max_length=100, description="e.g. lab_ai_data_analytic_lab")
    name: str = Field(min_length=1, max_length=100)
    room_no: Optional[str] = None
    lab_type: LabType = LabType.COMPUTER_LAB
    capacity: int = Field(default=30, ge=5, le=120)
    workstations_count: int = Field(default=30, ge=0, le=120)
    department_id: str = "dept_general"
    building_or_block: Optional[str] = None
    is_available: bool = True
    availability_status: str = "AVAILABLE"
    is_external: bool = False
    external_venue_name: Optional[str] = None
    location: Optional[str] = None
    equipment: List[str] = Field(default_factory=list)
    notes: Optional[str] = None
    source_type: Optional[SourceType] = SourceType.EXCEL
    source_url: Optional[str] = None
    source_reference: Optional[str] = None
    verification_status: Optional[VerificationStatus] = VerificationStatus.VERIFIED
    last_verified_at: Optional[str] = None
    verification_notes: Optional[str] = None


class LabUpdate(BaseModel):
    name: Optional[str] = Field(default=None, min_length=1, max_length=100)
    room_no: Optional[str] = None
    lab_type: Optional[LabType] = None
    capacity: Optional[int] = Field(default=None, ge=5, le=120)
    workstations_count: Optional[int] = Field(default=None, ge=0, le=120)
    department_id: Optional[str] = None
    building_or_block: Optional[str] = None
    is_available: Optional[bool] = None
    availability_status: Optional[str] = None
    is_external: Optional[bool] = None
    external_venue_name: Optional[str] = None
    location: Optional[str] = None
    equipment: Optional[List[str]] = None
    notes: Optional[str] = None
    source_type: Optional[SourceType] = None
    source_url: Optional[str] = None
    source_reference: Optional[str] = None
    verification_status: Optional[VerificationStatus] = None
    last_verified_at: Optional[str] = None
    verification_notes: Optional[str] = None


# =====================================================================
# 6. Allotment Schemas
# =====================================================================

class PracticalBatchSchema(BaseModel):
    batch_id: str = Field(description="e.g. B1, B2")
    student_count: int = Field(default=30, ge=1, le=120)
    faculty_id: Optional[str] = None
    lab_id: Optional[str] = None


class AllotmentCreate(BaseModel):
    id: Optional[str] = Field(default=None, max_length=100, description="Auto-generated if omitted")
    academic_year: str = Field(pattern=r"^\d{4}-\d{4}$")
    semester: int = Field(ge=1, le=8)
    student_year: Optional[str] = None
    department_id: Optional[str] = Field(default=None, description="Must be None for First Year (semesters 1-2)")
    subject_id: str
    faculty_id: str
    subject_code: Optional[str] = None
    subject_name: Optional[str] = None
    faculty_name: Optional[str] = None
    section: str = Field(min_length=1, max_length=10)
    weekly_hours_allocated: Optional[int] = Field(default=None, ge=1, le=24)
    allocated_hours: Optional[int] = Field(default=None, ge=1, le=24)
    is_practical: bool = False
    total_students: Optional[int] = 60
    batch_count: int = 1
    batches: List[PracticalBatchSchema] = Field(default_factory=list)
    practical_duration_slots: int = 2
    is_locked: bool = Field(default=False, description="Dean or Admin locked institutional allotment")
    locked_by: Optional[str] = Field(default=None, description="UID / role of Dean/Admin who locked")
    lock_reason: Optional[str] = Field(default=None, description="Reason for lock")

    @model_validator(mode="before")
    @classmethod
    def sync_allotment_create(cls, data: Any) -> Any:
        if isinstance(data, dict):
            if isinstance(data.get("academic_year"), str):
                data["academic_year"] = data["academic_year"].replace("–", "-").strip()
            if isinstance(data.get("section"), str):
                data["section"] = data["section"].replace("Section", "").strip().upper()
            hours = data.get("allocated_hours") or data.get("weekly_hours_allocated") or 4
            data["weekly_hours_allocated"] = hours
            data["allocated_hours"] = hours
        return data


class AllotmentUpdate(BaseModel):
    subject_id: Optional[str] = None
    faculty_id: Optional[str] = None
    student_year: Optional[str] = None
    subject_code: Optional[str] = None
    subject_name: Optional[str] = None
    faculty_name: Optional[str] = None
    section: Optional[str] = Field(default=None, min_length=1, max_length=10)
    weekly_hours_allocated: Optional[int] = Field(default=None, ge=1, le=24)
    allocated_hours: Optional[int] = Field(default=None, ge=1, le=24)
    is_practical: Optional[bool] = None
    total_students: Optional[int] = None
    batch_count: Optional[int] = None
    batches: Optional[List[PracticalBatchSchema]] = None
    practical_duration_slots: Optional[int] = None
    is_locked: Optional[bool] = None
    locked_by: Optional[str] = None
    lock_reason: Optional[str] = None

    @model_validator(mode="before")
    @classmethod
    def sync_allotment_update(cls, data: Any) -> Any:
        if isinstance(data, dict):
            hours = data.get("allocated_hours") or data.get("weekly_hours_allocated")
            if hours is not None:
                data["weekly_hours_allocated"] = hours
                data["allocated_hours"] = hours
        return data


# =====================================================================
# 7. Timetable Schemas
# =====================================================================

class TimetableCreate(BaseModel):
    id: str = Field(min_length=3, max_length=100, description="e.g. tt_2026_odd_cse_5a")
    academic_year: str = Field(pattern=r"^\d{4}-\d{4}$")
    semester_type: SemesterType = SemesterType.ODD
    department_id: Optional[str] = Field(default=None, description="Optional for First Year mixed batches")
    semester: int = Field(ge=1, le=8)
    section: str = Field(min_length=1, max_length=5)
    status: TimetableStatus = TimetableStatus.DRAFT
    generation_status: str = "PENDING"
    validation_errors: List[str] = Field(default_factory=list)
    solver_diagnostics: Optional[Dict[str, Any]] = None
    is_complete: Optional[bool] = None
    required_session_count: Optional[int] = None
    scheduled_session_count: Optional[int] = None
    unscheduled_session_count: Optional[int] = None
    required_hours: Optional[int] = None
    scheduled_hours: Optional[int] = None
    unscheduled_sessions: List[Dict[str, Any]] = Field(default_factory=list)
    unscheduled_reasons: List[str] = Field(default_factory=list)
    solver_status: Optional[str] = None
    generation_diagnostics: Optional[Dict[str, Any]] = None


class TimetableUpdate(BaseModel):
    status: Optional[TimetableStatus] = None
    generation_status: Optional[str] = None
    validation_errors: Optional[List[str]] = None
    solver_diagnostics: Optional[Dict[str, Any]] = None


class TimetableDraftPlacement(BaseModel):
    id: Optional[str] = None
    day: str = Field(description="Day of week (Monday, Tuesday, etc.)")
    start_period: int = Field(ge=1, le=8, description="Start period 1-8")
    duration: int = Field(default=1, ge=1, le=4, description="Duration in periods")
    subject_id: Optional[str] = None
    subject_code: str = Field(min_length=1, description="Course code, e.g. 25CSCC310")
    subject_name: Optional[str] = None
    subject_title: Optional[str] = None
    faculty_id: Optional[str] = None
    co_faculty_ids: List[str] = Field(default_factory=list)
    faculty_name: Optional[str] = None
    room: Optional[str] = None
    room_id: Optional[str] = None
    lab_id: Optional[str] = None
    is_locked: bool = False
    is_practical: bool = False
    is_lab: Optional[bool] = None
    batch: Optional[str] = None
    lock_reason: Optional[str] = None


class TimetableDraftSaveRequest(BaseModel):
    timetable_id: str = Field(min_length=3, max_length=120)
    academic_year: str = Field(default="2026-2027")
    semester: int = Field(ge=1, le=8)
    semester_type: Optional[SemesterType] = None
    department_id: Optional[str] = Field(default=None, description="Must be None for First Year")
    section: str = Field(min_length=1, max_length=10)
    cycle: Optional[str] = Field(default=None, description="'Physics' or 'Chemistry' for First Year")
    status: TimetableStatus = TimetableStatus.DRAFT
    placements: List[TimetableDraftPlacement] = Field(default_factory=list)

    @field_validator("academic_year", mode="before")
    @classmethod
    def clean_academic_year(cls, v: Any) -> str:
        if isinstance(v, str):
            return v.replace("–", "-").strip()
        return "2026-2027"

    @field_validator("section", mode="before")
    @classmethod
    def clean_section(cls, v: Any) -> str:
        if isinstance(v, str):
            return v.replace("Section", "").strip().upper()
        return "A"


class TimetableDraftSaveResponse(BaseModel):
    success: bool = True
    timetable_id: str
    status: str
    slot_count: int
    message: str
    slots: List[Dict[str, Any]] = Field(default_factory=list)
    workload_warnings: List[str] = Field(default_factory=list)


# =====================================================================
# 8. TimetableSlot Schemas
# =====================================================================

class TimetableSlotCreate(BaseModel):
    id: str = Field(min_length=3, max_length=100, description="e.g. slot_tt5a_mon_1")
    timetable_id: str
    day: DayOfWeek
    slot_number: int = Field(ge=1, le=8)
    start_time: str = Field(pattern=r"^\d{2}:\d{2}$")
    end_time: str = Field(pattern=r"^\d{2}:\d{2}$")
    subject_id: str
    faculty_id: str
    co_faculty_ids: List[str] = Field(default_factory=list)
    room_id: Optional[str] = None
    lab_id: Optional[str] = None
    is_lab: bool = False
    is_external_lab: bool = False
    batch: Optional[str] = None
    batch_student_count: Optional[int] = None
    duration_slots: int = 1
    practical_session_id: Optional[str] = None
    allocation_status: str = "SCHEDULED"
    allocation_notes: Optional[str] = None


class TimetableSlotUpdate(BaseModel):
    day: Optional[DayOfWeek] = None
    slot_number: Optional[int] = Field(default=None, ge=1, le=8)
    period: Optional[int] = Field(default=None, ge=1, le=8)
    duration: Optional[int] = Field(default=None, ge=1, le=4)
    start_time: Optional[str] = Field(default=None, pattern=r"^\d{2}:\d{2}$")
    end_time: Optional[str] = Field(default=None, pattern=r"^\d{2}:\d{2}$")
    subject_id: Optional[str] = None
    faculty_id: Optional[str] = None
    co_faculty_ids: Optional[List[str]] = None
    room_id: Optional[str] = None
    lab_id: Optional[str] = None
    is_lab: Optional[bool] = None
    is_external_lab: Optional[bool] = None
    batch: Optional[str] = None
    batch_student_count: Optional[int] = None
    duration_slots: Optional[int] = None
    practical_session_id: Optional[str] = None
    allocation_status: Optional[str] = None
    allocation_notes: Optional[str] = None


# =====================================================================
# 9. WorkloadRecord Schemas
# =====================================================================

class WorkloadRecordCreate(BaseModel):
    id: str = Field(min_length=3, max_length=100, description="e.g. wl_2026_2027_odd_sem3_fac01")
    academic_year: str = Field(pattern=r"^\d{4}-\d{4}$")
    semester: Optional[int] = Field(default=None, ge=1, le=8, description="Semester number (1-8)")
    semester_type: SemesterType = SemesterType.ODD
    faculty_id: str
    department_id: str
    total_theory_hours: Optional[float] = Field(default=0.0, ge=0.0)
    total_lab_hours: Optional[float] = Field(default=0.0, ge=0.0)
    total_hours: Optional[float] = Field(default=0.0, ge=0.0)
    max_allowed_hours: Optional[int] = Field(default=16, ge=4, le=40)
    is_overloaded: bool = False
    teaching_workload: Optional[float] = Field(default=0.0, ge=0.0)
    institutional_duty_workload: Optional[float] = Field(default=0.0, ge=0.0)
    total_recognized_workload: Optional[float] = Field(default=0.0, ge=0.0)
    timetable_occupied_periods: Optional[int] = Field(default=0, ge=0)
    target_teaching_workload: Optional[float] = Field(default=16.0, ge=0.0)
    duty_details: List[Dict[str, Any]] = Field(default_factory=list)
    allotment_ids: List[str] = Field(default_factory=list)


class WorkloadRecordUpdate(BaseModel):
    semester: Optional[int] = Field(default=None, ge=1, le=8)
    semester_type: Optional[SemesterType] = None
    total_theory_hours: Optional[float] = Field(default=None, ge=0.0)
    total_lab_hours: Optional[float] = Field(default=None, ge=0.0)
    total_hours: Optional[float] = Field(default=None, ge=0.0)
    max_allowed_hours: Optional[int] = Field(default=None, ge=4, le=40)
    is_overloaded: Optional[bool] = None
    teaching_workload: Optional[float] = Field(default=None, ge=0.0)
    institutional_duty_workload: Optional[float] = Field(default=None, ge=0.0)
    total_recognized_workload: Optional[float] = Field(default=None, ge=0.0)
    timetable_occupied_periods: Optional[int] = Field(default=None, ge=0)
    target_teaching_workload: Optional[float] = Field(default=None, ge=0.0)
    duty_details: Optional[List[Dict[str, Any]]] = None
    allotment_ids: Optional[List[str]] = None


# =====================================================================
# 10. Preference Schemas
# =====================================================================

class RankedPreferenceInput(BaseModel):
    preference_rank: int = Field(ge=1, le=3, description="Rank 1, 2, or 3")
    subject_id: str
    subject_name: Optional[str] = None
    subject_code: Optional[str] = None
    notes: Optional[str] = None


class FacultyPreferenceSubmit(BaseModel):
    academic_year: str = Field(pattern=r"^\d{4}-\d{4}$")
    semester: int = Field(ge=1, le=8)
    department_id: str
    preferences: List[RankedPreferenceInput] = Field(default_factory=list, description="Up to 3 ranked choices")


class HODPreferenceReview(BaseModel):
    status: PreferenceStatus = PreferenceStatus.APPROVED
    hod_comments: Optional[str] = None
    hod_modified_preferences: Optional[List[RankedPreferenceInput]] = None


class PreferenceFinalizeRequest(BaseModel):
    finalized_by: Optional[str] = None
    notes: Optional[str] = None


class SectionUpdate(BaseModel):
    cycle: Optional[str] = None
    stream: Optional[str] = None
    student_year: Optional[str] = None
    student_count: Optional[int] = Field(default=None, ge=1)
    batch_count: Optional[int] = Field(default=None, ge=1)
    fixed_classroom_id: Optional[str] = None


# =====================================================================
# 11. Excel Import & Solver Schemas
# =====================================================================

class ExcelImportRequest(BaseModel):
    dry_run: bool = Field(default=True, description="When true, performs full parse and validation without writing")
    overwrite_existing: bool = Field(default=False, description="When true, overwrites existing records")


class ImportSummaryCategory(BaseModel):
    parsed: int = 0
    added: int = 0
    updated: int = 0
    skipped: int = 0
    invalid: int = 0


class ImportSummaryReport(BaseModel):
    dry_run: bool
    faculty: ImportSummaryCategory
    rooms: ImportSummaryCategory
    labs: ImportSummaryCategory
    subjects: ImportSummaryCategory
    total_records: int
    details: List[str] = Field(default_factory=list)


class TimetableGenerationRequest(BaseModel):
    academic_year: str = Field(default="2026-2027", pattern=r"^\d{4}-\d{4}$")
    semester: int = Field(ge=1, le=8)
    department_id: Optional[str] = Field(default=None, description="Optional for First Year mixed batches")
    section: str = Field(min_length=1, max_length=5)
    student_count: int = Field(default=60, ge=10, le=120)
    batch_count: int = Field(default=2, ge=1, le=4)
    days: Optional[List[DayOfWeek]] = Field(
        default=None,
        description="Optional working days list. If omitted, resolved from the academic year configuration or defaults to Monday-Friday.",
    )
    working_days_count: Optional[int] = Field(
        default=None,
        description="Optional explicit working days count (e.g. 5 or 6). If omitted, resolved from academic year.",
    )
    periods_per_day: int = Field(default=7, ge=5, le=8)
    lunch_period: int = Field(default=5, ge=4, le=6)
    max_solve_time_seconds: int = Field(default=15, ge=5, le=60)
    subject_ids: Optional[List[str]] = Field(default=None, description="Optional explicit list of subject IDs allocated to this class")
    cycle: Optional[str] = Field(default=None, description="Optional cycle metadata for First Year sections")
    stream: Optional[str] = Field(default=None, description="Optional stream metadata e.g. CSE, EEE, ME")
    dry_run: bool = Field(default=False, description="When true, executes solver & validation strictly in-memory with zero Firestore writes")


class TimetableGenerationResponse(BaseModel):
    status: str  # OPTIMAL, FEASIBLE, INFEASIBLE, ERROR
    timetable_id: str
    slots_generated: int
    slots: List[Dict[str, Any]]
    is_complete: bool = False
    required_session_count: int = 0
    scheduled_session_count: int = 0
    unscheduled_session_count: int = 0
    required_hours: int = 0
    scheduled_hours: int = 0
    unscheduled_sessions: List[Dict[str, Any]] = Field(default_factory=list)
    unscheduled_reasons: List[str] = Field(default_factory=list)
    solver_status: Optional[str] = None
    generation_diagnostics: Dict[str, Any] = Field(default_factory=dict)
    diagnostics: Optional[Dict[str, Any]] = None
    validation_messages: List[str] = Field(default_factory=list)


class TimetableValidationResponse(BaseModel):
    is_valid: bool
    error_count: int
    warning_count: int
    clashes: List[Dict[str, Any]] = Field(default_factory=list)
    messages: List[str] = Field(default_factory=list)


# =====================================================================
# 12. Department Schemas
# =====================================================================

class DepartmentCreate(BaseModel):
    id: str = Field(min_length=2, max_length=50, description="e.g. dept_aids")
    name: str = Field(min_length=1, max_length=100)
    code: str = Field(min_length=1, max_length=20)
    aliases: List[str] = Field(default_factory=list)
    category: str = Field(default="ENGINEERING_PROGRAM")
    is_academic_program: bool = True
    hod_faculty_id: Optional[str] = None


class DepartmentUpdate(BaseModel):
    name: Optional[str] = Field(default=None, min_length=1, max_length=100)
    code: Optional[str] = Field(default=None, min_length=1, max_length=20)
    aliases: Optional[List[str]] = None
    category: Optional[str] = None
    is_academic_program: Optional[bool] = None
    hod_faculty_id: Optional[str] = None


class DepartmentResponse(DepartmentCreate):
    created_at: Optional[str] = None
    updated_at: Optional[str] = None


# =====================================================================
# 13. Academic Year & Section Schemas
# =====================================================================

class AcademicYearCreate(BaseModel):
    id: str = Field(description="e.g. ay_2026_2027")
    name: str = Field(description="e.g. 2026-2027")
    start_year: int = 2026
    end_year: int = 2027
    is_current: bool = True
    current_term: SemesterType = SemesterType.ODD


class SectionCreate(BaseModel):
    id: str = Field(description="e.g. sec_2026_aids_sem3_a")
    department_id: Optional[str] = Field(default=None, description="Optional for First Year mixed batches")
    academic_year: str = "2026-2027"
    semester: int = Field(ge=1, le=8)
    section: str = Field(min_length=1, max_length=5)
    student_year: Optional[str] = None
    student_count: int = Field(default=60, ge=1)
    batch_count: int = Field(default=2, ge=1)
    fixed_classroom_id: Optional[str] = None


# =====================================================================
# 14. Institutional Assignment Schemas (Dean Locked)
# =====================================================================

class InstitutionalAssignmentCreate(BaseModel):
    id: str
    academic_year: str = "2026-2027"
    semester: int = Field(ge=1, le=8)
    department_id: str
    subject_id: str
    faculty_id: str
    section: str
    allocated_hours: int = 3
    is_locked: bool = True
    locked_by: Optional[str] = "Dr. Sudarshan Rao (Dean Academics)"
    lock_reason: Optional[str] = "Institutional academic assignment locked by Dean"


# =====================================================================
# 15. Lab Batch & Generation Run Schemas
# =====================================================================

class LabBatchCreate(BaseModel):
    id: str
    department_id: str
    semester: int = Field(ge=1, le=8)
    section: str
    batch_name: str
    student_count: int = 30
    subject_id: Optional[str] = None
    lab_id: Optional[str] = None
    faculty_id: Optional[str] = None


class GenerationRunCreate(BaseModel):
    id: str
    academic_year: str = "2026-2027"
    department_id: str
    semester: int = Field(ge=1, le=8)
    section: Optional[str] = None
    status: str = "COMPLETED"
    solver_status: str = "OPTIMAL"
    wall_time_seconds: float = 0.0
    conflicts_detected: int = 0
    generated_slots_count: int = 0
    timetable_id: Optional[str] = None
    created_by: Optional[str] = None


# =====================================================================
# 16. Soft Constraint Schemas
# =====================================================================

class SoftConstraintCreate(BaseModel):
    id: Optional[str] = None
    name: str = Field(min_length=1, max_length=150)
    description: Optional[str] = ""
    category: str = "FACULTY_PREFERENCE"
    rule_type: str
    is_enabled: bool = True
    priority: int = Field(default=2, ge=1, le=5)
    weight: float = Field(default=10.0, ge=0.0, le=100.0, description="Objective weight (0.0 to 100.0)")
    scope_type: str = "INSTITUTION"
    scope_id: Optional[str] = "ALL"
    parameters: Dict[str, Any] = Field(default_factory=dict)
    source: str = "manual"

    @field_validator("rule_type")
    def validate_rule_type(cls, v: str) -> str:
        from app.services.constraint_catalogue import SUPPORTED_SOFT_CONSTRAINTS
        normalized = str(v or "").strip().upper()
        if normalized not in SUPPORTED_SOFT_CONSTRAINTS:
            raise ValueError(f"Unsupported soft constraint rule_type '{v}'.")
        return normalized

    @field_validator("scope_type")
    def validate_scope_type(cls, v: str) -> str:
        normalized = str(v or "").strip().upper()
        if normalized not in {"INSTITUTION", "BASIC_SCIENCE", "DEPARTMENT"}:
            raise ValueError(f"Unsupported constraint scope_type '{v}'. Must be INSTITUTION, BASIC_SCIENCE, or DEPARTMENT.")
        return normalized

    @field_validator("weight")
    def validate_weight(cls, v: float) -> float:
        if v is not None:
            if math.isnan(v) or math.isinf(v):
                raise ValueError("Constraint weight must be finite and cannot be NaN or infinity.")
            if v < 0.0 or v > 100.0:
                raise ValueError(f"Constraint weight must be between 0.0 and 100.0 (got {v}).")
        return v


class SoftConstraintUpdate(BaseModel):
    name: Optional[str] = None
    description: Optional[str] = None
    category: Optional[str] = None
    is_enabled: Optional[bool] = None
    priority: Optional[int] = Field(default=None, ge=1, le=5)
    weight: Optional[float] = Field(default=None, ge=0.0, le=100.0, description="Objective weight (0.0 to 100.0)")
    scope_type: Optional[str] = None
    scope_id: Optional[str] = None
    parameters: Optional[Dict[str, Any]] = None

    @field_validator("scope_type")
    def validate_scope_type(cls, v: Optional[str]) -> Optional[str]:
        if v is None:
            return v
        normalized = str(v).strip().upper()
        if normalized not in {"INSTITUTION", "BASIC_SCIENCE", "DEPARTMENT"}:
            raise ValueError(f"Unsupported constraint scope_type '{v}'. Must be INSTITUTION, BASIC_SCIENCE, or DEPARTMENT.")
        return normalized

    @field_validator("weight")
    def validate_weight(cls, v: Optional[float]) -> Optional[float]:
        if v is not None:
            if math.isnan(v) or math.isinf(v):
                raise ValueError("Constraint weight must be finite and cannot be NaN or infinity.")
            if v < 0.0 or v > 100.0:
                raise ValueError(f"Constraint weight must be between 0.0 and 100.0 (got {v}).")
        return v


class ConstraintPreviewRequest(BaseModel):
    instruction: str = Field(min_length=3, max_length=500, description="Plain English constraint prompt")
    department_id: Optional[str] = None


class ConstraintPreviewResponse(BaseModel):
    operation: str = Field(description="ADD, REMOVE, ENABLE, DISABLE, UPDATE_WEIGHT, CHANGE_SCOPE, QUERY, UNSUPPORTED, REJECTED")
    target_rule_type: str
    rule_name: str
    category: str
    scope_type: str
    scope_id: str
    weight: float
    priority: int
    parameters: Dict[str, Any]
    explanation: str
    is_safe: bool = True
    safety_message: Optional[str] = None
    confidence_score: float = 1.0
    intent: Optional[str] = None
    constraint_id: Optional[str] = None
    current_weight: Optional[float] = None
    requested_weight: Optional[float] = None
    requires_confirmation: bool = True
    requires_clarification: bool = False
    is_supported: bool = True
    rejection_reason: Optional[str] = None
    additional_constraints: List[Dict[str, Any]] = Field(default_factory=list)
    rejected_constraints: List[Dict[str, Any]] = Field(default_factory=list)


class ConstraintApplyRequest(BaseModel):
    operation: str
    target_rule_type: str
    rule_name: str
    category: str
    scope_type: str
    scope_id: str
    weight: float
    priority: int
    parameters: Dict[str, Any] = Field(default_factory=dict)
    source_instruction: Optional[str] = None


class InstitutionalDutyCreate(BaseModel):
    id: Optional[str] = None
    faculty_id: str
    faculty_name: Optional[str] = None
    role_name: str
    department_id: Optional[str] = None
    academic_year: str
    duty_hours_per_week: float = Field(default=3.0, ge=0.0)
    teaching_reduction_hours: float = Field(default=3.0, ge=0.0)
    blocked_periods: List[Dict[str, Any]] = Field(default_factory=list)
    is_active: bool = True
    notes: Optional[str] = None


class InstitutionalDutyUpdate(BaseModel):
    role_name: Optional[str] = None
    duty_hours_per_week: Optional[float] = Field(default=None, ge=0.0)
    teaching_reduction_hours: Optional[float] = Field(default=None, ge=0.0)
    blocked_periods: Optional[List[Dict[str, Any]]] = None
    is_active: Optional[bool] = None
    notes: Optional[str] = None


class CommonEventCreate(BaseModel):
    id: Optional[str] = None
    academic_year: str = Field(default="2026-2027", pattern=r"^\d{4}-\d{4}$")
    semester_type: SemesterType = SemesterType.ODD
    semesters: List[int] = Field(default_factory=list)
    department_ids: List[str] = Field(default_factory=list)
    sections: List[str] = Field(default_factory=list)
    event_type: str = Field(default="NSS", description="NSS, PLACEMENT, COMMON_ACTIVITY")
    subject_id: Optional[str] = None
    subject_code: Optional[str] = None
    subject_name: str
    day: DayOfWeek
    start_period: int = Field(ge=1, le=7)
    duration_periods: int = Field(default=2, ge=1, le=4)
    faculty_id: Optional[str] = None
    co_faculty_ids: List[str] = Field(default_factory=list)
    faculty_name: Optional[str] = None
    co_faculty_ids: List[str] = Field(default_factory=list)
    room_id: Optional[str] = None
    room_name: Optional[str] = None
    is_active: bool = True


class CommonEventCoordinateRequest(BaseModel):
    academic_year: str = Field(default="2026-2027", pattern=r"^\d{4}-\d{4}$")
    semester_type: SemesterType = SemesterType.ODD
    semesters: List[int] = Field(default_factory=lambda: [3, 4])
    department_ids: List[str] = Field(default_factory=list)
    sections: List[str] = Field(default_factory=list)
    event_type: str = Field(default="NSS")
    subject_id: Optional[str] = "sub_25hunc391"
    subject_code: Optional[str] = "25HUNC391"
    subject_name: str = "National Service Scheme"
    duration_periods: int = Field(default=2, ge=1, le=4)
    faculty_id: Optional[str] = None
    co_faculty_ids: List[str] = Field(default_factory=list)
    room_id: Optional[str] = None
    lunch_period: int = Field(default=5, ge=4, le=6)
    periods_per_day: int = Field(default=7, ge=5, le=8)
    dry_run: bool = False


class CommonEventRelocateRequest(BaseModel):
    target_day: DayOfWeek
    target_start_period: int = Field(ge=1, le=7)
    academic_year: Optional[str] = Field(default=None, pattern=r"^\d{4}-\d{4}$")
    periods_per_day: int = Field(default=7, ge=5, le=8)
    lunch_period: int = Field(default=5, ge=4, le=6)
    expected_versions: Optional[Dict[str, int]] = None
    dry_run: bool = False

