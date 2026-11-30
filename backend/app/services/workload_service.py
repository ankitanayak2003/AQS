"""
Centralized Institutional and VTU Workload Calculation Service for AQS.

Enforces:
1. Standard VTU designation-based maximum limits:
   - Assistant Professor: 16 hours/week
   - Associate Professor: 14 hours/week
   - Professor: 12 hours/week
   - HOD / Head of Department: 12 hours/week
2. Clear segregation of:
   - Teaching workload (actual contact periods in theory and practicals)
   - Institutional duty workload (recognized duty hours from coordinator roles, committees)
   - Total recognized weekly workload (teaching + institutional duty workload)
   - Timetable occupied periods (distinct periods blocked for teaching or duty)
3. Coordinator duty reduction:
   - Institutional coordinator duties reduce teaching allocation target
   - Count toward total recognized workload
4. Minimum workload as a reference target, not a hard barrier.
5. Shared single source of truth across generation, manual editing, validation, and dashboard display.
"""

from typing import List, Dict, Any, Optional
import logging
from app.models.entities import FacultyDesignation, SemesterType, utc_now_iso

logger = logging.getLogger("aqs.workload")

# Standard VTU / AICTE Weekly Workload Limits (Hours/Week)
DESIGNATION_MAX_HOURS: Dict[str, int] = {
    FacultyDesignation.ASSISTANT_PROFESSOR.value: 16,
    FacultyDesignation.ASSOCIATE_PROFESSOR.value: 14,
    FacultyDesignation.PROFESSOR.value: 12,
    FacultyDesignation.HOD.value: 12,
    FacultyDesignation.HEAD_OF_DEPARTMENT.value: 12,
    FacultyDesignation.ADJUNCT_FACULTY.value: 12,
    FacultyDesignation.VISITING_FACULTY.value: 10,
}

# Reference Target Minimum Workload
DESIGNATION_MIN_TARGET_HOURS: Dict[str, int] = {
    FacultyDesignation.ASSISTANT_PROFESSOR.value: 12,
    FacultyDesignation.ASSOCIATE_PROFESSOR.value: 10,
    FacultyDesignation.PROFESSOR.value: 8,
    FacultyDesignation.HOD.value: 6,
    FacultyDesignation.HEAD_OF_DEPARTMENT.value: 6,
    FacultyDesignation.ADJUNCT_FACULTY.value: 6,
    FacultyDesignation.VISITING_FACULTY.value: 4,
}


def get_designation_max_hours(designation: Optional[str], custom_max: Optional[int] = None) -> int:
    """Returns authoritative max weekly teaching hours for designation."""
    if custom_max and 4 <= custom_max <= 40:
        return custom_max
    if not designation:
        return 16
    norm = str(designation).strip()
    return DESIGNATION_MAX_HOURS.get(norm, 16)


def get_designation_min_target_hours(designation: Optional[str], custom_min: Optional[int] = None) -> int:
    """Returns reference target minimum hours for designation."""
    if custom_min is not None and 0 <= custom_min <= 24:
        return custom_min
    if not designation:
        return 12
    norm = str(designation).strip()
    return DESIGNATION_MIN_TARGET_HOURS.get(norm, 12)


def determine_semester_type(semester: Any) -> SemesterType:
    """
    Determines ODD/EVEN semester type strictly from semester number.
    Semesters 1, 3, 5, 7 are ODD.
    Semesters 2, 4, 6, 8 are EVEN.
    Raises ValueError on missing, non-integer, or out-of-range semester values.
    """
    if semester is None:
        raise ValueError("Semester number is required to determine semester type.")
    try:
        sem_int = int(semester)
    except (TypeError, ValueError):
        raise ValueError(f"Invalid semester value '{semester}'. Must be an integer between 1 and 8.")
    if sem_int not in range(1, 9):
        raise ValueError(f"Invalid semester number '{sem_int}'. Must be an integer between 1 and 8.")
    return SemesterType.ODD if sem_int % 2 != 0 else SemesterType.EVEN


class WorkloadCalculationService:
    """Authoritative, shared workload calculation engine for AQS."""

    @staticmethod
    def calculate_workload_metrics_sync(
        faculty_id: str,
        designation: Optional[str] = None,
        custom_max_hours: Optional[int] = None,
        custom_min_hours: Optional[int] = None,
        slots: Optional[List[Dict[str, Any]]] = None,
        allotments: Optional[List[Dict[str, Any]]] = None,
        institutional_duties: Optional[List[Dict[str, Any]]] = None,
    ) -> Dict[str, Any]:
        """
        Pure in-memory synchronous calculation of workload metrics.
        Used directly by the solver during scheduling, by validators, and by manual editing handlers.
        """
        max_allowed = get_designation_max_hours(designation, custom_max_hours)
        min_target = get_designation_min_target_hours(designation, custom_min_hours)

        total_theory = 0.0
        total_lab = 0.0
        occupied_slot_keys = set()
        allotment_ids = []

        # 1. Process Timetable Slots (Highest fidelity: actual scheduled periods)
        if slots:
            for s in slots:
                if s.get("faculty_id") != faculty_id:
                    continue
                day = str(s.get("day", "")).upper()
                p = s.get("period") or s.get("slot_number", 1)
                dur = int(s.get("duration") or s.get("duration_slots") or 1)
                is_lab = bool(s.get("is_lab") or s.get("lab_id"))

                if is_lab:
                    total_lab += float(dur)
                else:
                    total_theory += float(dur)

                for step in range(dur):
                    occupied_slot_keys.add((day, p + step))

        # 2. Process Allotments (if slots not provided, or for unplaced allocations)
        elif allotments:
            for alt in allotments:
                if alt.get("faculty_id") != faculty_id:
                    continue
                alt_id = alt.get("id")
                if alt_id:
                    allotment_ids.append(alt_id)

                hours = float(alt.get("allocated_hours") or alt.get("weekly_hours_allocated") or 0.0)
                is_lab = bool(alt.get("is_lab") or alt.get("is_practical"))
                if is_lab:
                    total_lab += hours
                else:
                    total_theory += hours

        teaching_workload = total_theory + total_lab

        # 3. Process Institutional Duties
        duty_hours_total = 0.0
        teaching_reduction_total = 0.0
        duty_details = []

        if institutional_duties:
            for d in institutional_duties:
                if not d.get("is_active", True):
                    continue
                duty_h = float(d.get("duty_hours_per_week") or d.get("hours", 0.0))
                red_h = float(d.get("teaching_reduction_hours") or d.get("reduction", duty_h))
                duty_hours_total += duty_h
                teaching_reduction_total += red_h

                duty_details.append({
                    "id": d.get("id"),
                    "role_name": d.get("role_name") or d.get("role", "Institutional Duty"),
                    "duty_hours": duty_h,
                    "teaching_reduction": red_h,
                    "notes": d.get("notes"),
                })

                # Check blocked periods
                for bp in d.get("blocked_periods", []):
                    b_day = str(bp.get("day", "")).upper()
                    b_p = bp.get("period") or bp.get("slot_number")
                    if b_day and b_p:
                        occupied_slot_keys.add((b_day, int(b_p)))

        # 4. Synthesize Final Metrics
        total_recognized_workload = teaching_workload + duty_hours_total
        target_teaching = max(0.0, float(max_allowed) - teaching_reduction_total)
        is_overloaded = total_recognized_workload > max_allowed
        is_underloaded = teaching_workload < min_target and not is_overloaded

        return {
            "faculty_id": faculty_id,
            "designation": designation or "Assistant Professor",
            "max_allowed_hours": max_allowed,
            "min_target_hours": min_target,
            "total_theory_hours": total_theory,
            "total_lab_hours": total_lab,
            "total_hours": total_recognized_workload,  # Backward compatible total
            "teaching_workload": teaching_workload,
            "institutional_duty_workload": duty_hours_total,
            "total_recognized_workload": total_recognized_workload,
            "timetable_occupied_periods": len(occupied_slot_keys),
            "target_teaching_workload": target_teaching,
            "teaching_reduction_hours": teaching_reduction_total,
            "is_overloaded": is_overloaded,
            "is_underloaded": is_underloaded,
            "duty_details": duty_details,
            "allotment_ids": allotment_ids,
        }

    async def calculate_faculty_workload_from_db(
        self, faculty_id: str, academic_year: str, semester: Optional[int] = None
    ) -> Dict[str, Any]:
        """
        Asynchronously calculates workload from live Firestore database records:
        - Faculty profile
        - Active timetable slots for the specified academic year and semester
        - Institutional duty records
        - Allotments for the specified academic year and semester
        """
        from app.repositories import (
            faculty_repository,
            timetable_slot_repository,
            timetable_repository,
            allotment_repository,
            institutional_duty_repository,
        )

        fac = await faculty_repository.get_or_raise(faculty_id)
        designation = fac.get("designation")
        custom_max = fac.get("max_weekly_hours")
        custom_min = fac.get("min_weekly_hours")

        # 1. Fetch slots where faculty teaches
        all_faculty_slots = await timetable_slot_repository.list_all(
            filters={"faculty_id": faculty_id}, limit=500
        )

        if semester is not None:
            determine_semester_type(semester)
            matching_tts = await timetable_repository.list_all(
                filters={"academic_year": academic_year, "semester": int(semester)}, limit=500
            )
            valid_tt_ids = {tt["id"] for tt in matching_tts}
            slots = [s for s in all_faculty_slots if s.get("timetable_id") in valid_tt_ids]
        else:
            slots = all_faculty_slots

        # 2. Fetch allotments for this academic year and semester
        alt_filters: Dict[str, Any] = {"faculty_id": faculty_id, "academic_year": academic_year}
        if semester is not None:
            alt_filters["semester"] = int(semester)

        allotments = await allotment_repository.list_all(
            filters=alt_filters, limit=500
        )

        # 3. Fetch institutional duties
        duties = await institutional_duty_repository.list_all(
            filters={"faculty_id": faculty_id, "academic_year": academic_year, "is_active": True},
            limit=100,
        )

        return self.calculate_workload_metrics_sync(
            faculty_id=faculty_id,
            designation=designation,
            custom_max_hours=custom_max,
            custom_min_hours=custom_min,
            slots=slots,
            allotments=allotments,
            institutional_duties=duties,
        )

    async def recalculate_and_persist_faculty_workload(
        self,
        faculty_id: str,
        academic_year: str,
        semester: Optional[int] = None,
        department_id: Optional[str] = None,
    ) -> Dict[str, Any]:
        """
        Calculates authoritative workload metrics and persists/updates the WorkloadRecord in Firestore.
        Enforces dynamic semester type (ODD/EVEN) and ensures records from different semesters
        never overwrite each other by including semester number and type in record_id and document.
        Raises ValueError if semester is missing or invalid.
        """
        from app.repositories import workload_record_repository, faculty_repository

        if semester is None:
            raise ValueError(
                "Semester number is required to calculate and persist workload records. "
                "Guessing or defaulting semester is disallowed."
            )

        sem_type = determine_semester_type(semester)
        sem_num = int(semester)

        metrics = await self.calculate_faculty_workload_from_db(
            faculty_id=faculty_id, academic_year=academic_year, semester=sem_num
        )
        dept_id = department_id
        if not dept_id:
            fac = await faculty_repository.get_by_id(faculty_id)
            dept_id = fac.get("department_id", "dept_general") if fac else "dept_general"

        clean_ay = academic_year.replace("-", "_")
        clean_fac = faculty_id.replace("fac_", "")
        sem_type_str = sem_type.value.lower()
        record_id = f"wl_{clean_ay}_{sem_type_str}_sem{sem_num}_{clean_fac}"

        record_data = {
            "id": record_id,
            "academic_year": academic_year,
            "semester": sem_num,
            "semester_type": sem_type.value,
            "faculty_id": faculty_id,
            "department_id": dept_id,
            **metrics,
            "updated_at": utc_now_iso(),
        }

        existing = await workload_record_repository.get_by_id(record_id)
        if existing:
            await workload_record_repository.update(record_id, record_data)
        else:
            record_data["created_at"] = utc_now_iso()
            await workload_record_repository.create(record_id, record_data)

        return record_data


workload_service = WorkloadCalculationService()
