"""
Read-only institutional timetable visualization & verification endpoints for the Dean Portal.

Strictly enforces:
- Read-only access (GET endpoints only; no mutation routes).
- Role-based access restricted to Dean/Principal/Admin verification roles (`require_dean_or_admin`).
- Excludes non-final timetables (DRAFT, LOCKED, ARCHIVED).
"""

from typing import Any, Dict, List, Optional
from fastapi import APIRouter, Depends, Query

from app.core.dependencies import AuthContext, require_dean_or_admin
from app.services.dean_verification_service import dean_verification_service

router = APIRouter(
    prefix="/api/v1/dean-verification",
    tags=["Dean Final Timetable Verification"],
)


@router.get("/snapshot")
async def get_dean_verification_snapshot(
    academic_year: Optional[str] = None,
    semester: Optional[int] = Query(default=None, ge=1, le=8),
    department_id: Optional[str] = None,
    section: Optional[str] = None,
    auth_ctx: AuthContext = Depends(require_dean_or_admin),
) -> Dict[str, Any]:
    """
    Retrieves the complete read-only institutional verification snapshot across all
    finalized/published timetables, faculty schedules, classroom/lab utilization,
    and conflict/consistency inspection results.
    """
    actual_semester = None if hasattr(semester, "default") else semester
    snapshot = await dean_verification_service.get_verification_snapshot()

    filtered_timetables = snapshot["timetables"]
    if academic_year:
        filtered_timetables = [
            tt for tt in filtered_timetables if tt["academic_year"] == academic_year
        ]
    if actual_semester is not None:
        filtered_timetables = [
            tt for tt in filtered_timetables if tt.get("semester") == actual_semester
        ]
    if department_id:
        filtered_timetables = [
            tt for tt in filtered_timetables if tt["department_id"] == department_id
        ]
    if section:
        filtered_timetables = [
            tt
            for tt in filtered_timetables
            if str(tt["section"]).upper() == section.strip().upper()
        ]

    return {
        **snapshot,
        "timetables": filtered_timetables,
    }


@router.get("/summary")
async def get_dean_verification_summary(
    auth_ctx: AuthContext = Depends(require_dean_or_admin),
) -> Dict[str, Any]:
    """Returns dynamic institutional verification summary counts."""
    snapshot = await dean_verification_service.get_verification_snapshot()
    return snapshot["summary"]


@router.get("/timetables")
async def list_finalized_timetables_for_dean(
    academic_year: Optional[str] = None,
    semester: Optional[int] = Query(default=None, ge=1, le=8),
    department_id: Optional[str] = None,
    section: Optional[str] = None,
    auth_ctx: AuthContext = Depends(require_dean_or_admin),
) -> List[Dict[str, Any]]:
    """Lists finalized/published timetables institution-wide (excluding DRAFT and LOCKED)."""
    actual_semester = None if hasattr(semester, "default") else semester
    snapshot = await dean_verification_service.get_verification_snapshot()
    items = snapshot["timetables"]
    if academic_year:
        items = [tt for tt in items if tt["academic_year"] == academic_year]
    if actual_semester is not None:
        items = [tt for tt in items if tt.get("semester") == actual_semester]
    if department_id:
        items = [tt for tt in items if tt["department_id"] == department_id]
    if section:
        items = [
            tt
            for tt in items
            if str(tt["section"]).upper() == section.strip().upper()
        ]
    return items


@router.get("/faculty-schedules")
async def list_faculty_schedules_for_dean(
    department_id: Optional[str] = None,
    faculty_id: Optional[str] = None,
    auth_ctx: AuthContext = Depends(require_dean_or_admin),
) -> List[Dict[str, Any]]:
    """Returns cross-department weekly schedules & workloads for institutional faculty."""
    snapshot = await dean_verification_service.get_verification_snapshot()
    items = snapshot["faculty_schedules"]
    if department_id:
        items = [f for f in items if f["department_id"] == department_id]
    if faculty_id:
        items = [f for f in items if f["faculty_id"] == faculty_id]
    return items


@router.get("/facility-utilization")
async def list_facility_utilization_for_dean(
    facility_type: Optional[str] = None,
    department_id: Optional[str] = None,
    auth_ctx: AuthContext = Depends(require_dean_or_admin),
) -> List[Dict[str, Any]]:
    """Returns occupied & available periods for institutional classrooms and laboratories."""
    snapshot = await dean_verification_service.get_verification_snapshot()
    items = snapshot["facility_utilization"]
    if facility_type:
        norm = facility_type.strip().upper()
        items = [r for r in items if r["facility_type"] == norm]
    if department_id:
        items = [r for r in items if r["department_id"] == department_id]
    return items


@router.get("/verification-report")
async def get_dean_verification_report(
    auth_ctx: AuthContext = Depends(require_dean_or_admin),
) -> Dict[str, Any]:
    """Runs read-only institutional conflict and consistency checks across finalized timetables."""
    snapshot = await dean_verification_service.get_verification_snapshot()
    return snapshot["verification_report"]
