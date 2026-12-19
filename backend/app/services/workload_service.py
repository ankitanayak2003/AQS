"""
Centralized Institutional and VTU Workload Calculation Service for AQS.

Enforces:
1. Standard VTU designation-based maximum limits:
   - Assistant Professor: 18 hours/week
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
import asyncio
import inspect
import logging
from app.models.entities import FacultyDesignation, SemesterType, utc_now_iso

logger = logging.getLogger("aqs.workload")

# Standard VTU / AICTE Weekly Workload Limits (Hours/Week)
DESIGNATION_MAX_HOURS: Dict[str, int] = {
    FacultyDesignation.ASSISTANT_PROFESSOR.value: 18,
    FacultyDesignation.ASSOCIATE_PROFESSOR.value: 14,
    FacultyDesignation.PROFESSOR.value: 12,
    FacultyDesignation.HOD.value: 12,
    FacultyDesignation.HEAD_OF_DEPARTMENT.value: 12,
    FacultyDesignation.DEAN.value: 12,
    FacultyDesignation.ADJUNCT_FACULTY.value: 12,
    FacultyDesignation.VISITING_FACULTY.value: 10,
}

# Reference Soft Target Minimum & Preferred Ranges (Hours/Week)
DESIGNATION_MIN_TARGET_HOURS: Dict[str, int] = {
    FacultyDesignation.ASSISTANT_PROFESSOR.value: 18,
    FacultyDesignation.ASSOCIATE_PROFESSOR.value: 12,
    FacultyDesignation.PROFESSOR.value: 8,
    FacultyDesignation.HOD.value: 8,
    FacultyDesignation.HEAD_OF_DEPARTMENT.value: 8,
    FacultyDesignation.DEAN.value: 8,
    FacultyDesignation.ADJUNCT_FACULTY.value: 6,
    FacultyDesignation.VISITING_FACULTY.value: 4,
}

DESIGNATION_SOFT_TARGET_RANGES: Dict[str, tuple[int, int]] = {
    FacultyDesignation.PROFESSOR.value: (8, 10),
    FacultyDesignation.HOD.value: (8, 10),
    FacultyDesignation.HEAD_OF_DEPARTMENT.value: (8, 10),
    FacultyDesignation.DEAN.value: (8, 10),
    FacultyDesignation.ASSOCIATE_PROFESSOR.value: (12, 14),
    FacultyDesignation.ASSISTANT_PROFESSOR.value: (16, 18),
    FacultyDesignation.ADJUNCT_FACULTY.value: (6, 10),
    FacultyDesignation.VISITING_FACULTY.value: (4, 8),
}


def normalize_designation_name(designation: Optional[str]) -> Optional[str]:
    """Normalizes common designation naming variations without misclassifying Associate vs Assistant."""
    if not designation:
        return None
    raw = str(designation).strip()
    if raw in DESIGNATION_MAX_HOURS:
        return raw
    low = raw.lower()
    if "head of department" in low or low == "hod" or "hod" in low.split():
        return FacultyDesignation.HOD.value
    if low == "dean" or "dean" in low.split():
        return FacultyDesignation.DEAN.value
    if "associate" in low or "assoc" in low:
        return FacultyDesignation.ASSOCIATE_PROFESSOR.value
    if "assistant" in low or "asst" in low:
        return FacultyDesignation.ASSISTANT_PROFESSOR.value
    if "professor" in low or low == "prof":
        return FacultyDesignation.PROFESSOR.value
    if "adjunct" in low:
        return FacultyDesignation.ADJUNCT_FACULTY.value
    if "visiting" in low:
        return FacultyDesignation.VISITING_FACULTY.value
    return raw


def get_designation_max_hours(designation: Optional[str], custom_max: Optional[int] = None) -> int:
    """Returns authoritative max weekly teaching hours for designation."""
    if custom_max and 4 <= custom_max <= 40:
        return custom_max
    norm = normalize_designation_name(designation)
    if not norm:
        return 18
    return DESIGNATION_MAX_HOURS.get(norm, 18)


def get_designation_min_target_hours(designation: Optional[str], custom_min: Optional[int] = None) -> int:
    """Returns soft target minimum hours for designation."""
    if custom_min is not None and 0 <= custom_min <= 24:
        return custom_min
    norm = normalize_designation_name(designation)
    if not norm:
        return 16
    return DESIGNATION_MIN_TARGET_HOURS.get(norm, 16)


def get_designation_soft_target_range(designation: Optional[str]) -> tuple[int, int]:
    """Returns (preferred_min, preferred_max) soft target range for designation."""
    norm = normalize_designation_name(designation)
    if not norm:
        return (16, 18)
    return DESIGNATION_SOFT_TARGET_RANGES.get(norm, (16, 18))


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


def compute_effective_session_workload(duration_slots: int = 1, is_lab: bool = False) -> float:
    """
    Authoritative effective workload formula:
    - Practical/lab sessions contribute 0.5 effective workload hours per occupied period
      (so a 2-period lab block contributes exactly 1.0 effective workload hour per assigned faculty).
    - Theory/tutorial/other sessions contribute their actual duration in hours.
    """
    dur = max(0, int(duration_slots or 0))
    if is_lab:
        return 0.5 * float(dur)
    return float(dur)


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
        external_slots: Optional[List[Dict[str, Any]]] = None,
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
        combined_slots: List[Dict[str, Any]] = []
        if slots:
            combined_slots.extend(slots)
        if external_slots:
            combined_slots.extend(external_slots)

        if combined_slots:
            for s in combined_slots:
                if s.get("faculty_id") != faculty_id and faculty_id not in (s.get("co_faculty_ids") or []):
                    continue
                day = str(s.get("day", "")).upper()
                p = s.get("period") or s.get("slot_number", 1)
                dur = int(s.get("duration") or s.get("duration_slots") or 1)
                is_lab = bool(s.get("is_lab") or s.get("lab_id"))
                eff_wl = compute_effective_session_workload(dur, is_lab=is_lab)

                if is_lab:
                    total_lab += eff_wl
                else:
                    total_theory += eff_wl

                for step in range(dur):
                    occupied_slot_keys.add((day, int(p) + step))

        # 2. Process Allotments (if slots not provided, or for unplaced allocations)
        elif allotments:
            for alt in allotments:
                if alt.get("faculty_id") != faculty_id and faculty_id not in (alt.get("co_faculty_ids") or []):
                    continue
                alt_id = alt.get("id")
                if alt_id:
                    allotment_ids.append(alt_id)

                hours = float(alt.get("allocated_hours") or alt.get("weekly_hours_allocated") or 0.0)
                is_lab = bool(alt.get("is_lab") or alt.get("is_practical"))
                if is_lab:
                    total_lab += 0.5 * hours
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
                if d.get("faculty_id") and d.get("faculty_id") != faculty_id:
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
            "effective_workload_hours": teaching_workload,
            "occupied_periods": len(occupied_slot_keys),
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

        # 1. Fetch slots where faculty teaches (lead or co-faculty)
        if semester is not None:
            determine_semester_type(semester)
            matching_tts = await timetable_repository.list_all(
                filters={"academic_year": academic_year, "semester": int(semester)}, limit=500
            )
            valid_tt_ids = [tt["id"] for tt in matching_tts if tt.get("id")]
            slots = []
            for idx in range(0, len(valid_tt_ids), 30):
                chunk = valid_tt_ids[idx : idx + 30]
                tt_slots = await timetable_slot_repository.list_all_paginated(
                    in_filter=("timetable_id", chunk)
                )
                slots.extend(
                    s for s in tt_slots
                    if s.get("faculty_id") == faculty_id or faculty_id in (s.get("co_faculty_ids") or [])
                )
        else:
            all_slots = await timetable_slot_repository.list_all_paginated()
            slots = [
                s for s in all_slots
                if s.get("faculty_id") == faculty_id or faculty_id in (s.get("co_faculty_ids") or [])
            ]

        # 2. Fetch allotments for this academic year and semester
        alt_filters: Dict[str, Any] = {"faculty_id": faculty_id, "academic_year": academic_year}
        if semester is not None:
            alt_filters["semester"] = int(semester)

        allotments = await allotment_repository.list_all(
            filters=alt_filters, limit=500
        )

        # 3. Fetch institutional duties scoped by academic_year and semester (if set on duty)
        raw_duties = await institutional_duty_repository.list_all(
            filters={"faculty_id": faculty_id, "academic_year": academic_year, "is_active": True},
            limit=100,
        )
        duties = [
            d for d in raw_duties
            if semester is None or d.get("semester") is None or int(d.get("semester")) == int(semester)
        ]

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

    async def recalculate_and_persist_batch_from_context(
        self,
        faculty_ids: List[str],
        academic_year: str,
        semester: int,
        faculty_profiles: Dict[str, Any],
        semester_slots: List[Dict[str, Any]],
        semester_allotments: List[Dict[str, Any]],
        active_duties: List[Dict[str, Any]],
        default_department_id: Optional[str] = None,
    ) -> List[Dict[str, Any]]:
        """
        Calculates and persists WorkloadRecords for a list of faculty using already-loaded
        in-memory scheduling context and a single batched Firestore commit (zero per-faculty DB reads).
        """
        from app.repositories import workload_record_repository
        from app.core.firebase import firebase_manager

        if not faculty_ids:
            return []

        sem_type = determine_semester_type(semester)
        sem_num = int(semester)
        clean_ay = academic_year.replace("-", "_")
        sem_type_str = sem_type.value.lower()
        now_iso = utc_now_iso()

        records: List[Dict[str, Any]] = []
        for fac_id in faculty_ids:
            prof = faculty_profiles.get(fac_id)
            if not prof:
                continue
            desig = prof.get("designation") if isinstance(prof, dict) else getattr(prof, "designation", None)
            desig_val = getattr(desig, "value", desig)
            cmax = prof.get("max_weekly_hours") if isinstance(prof, dict) else getattr(prof, "max_weekly_hours", None)
            cmin = prof.get("min_weekly_hours") if isinstance(prof, dict) else getattr(prof, "min_weekly_hours", None)
            dept_id = (
                (prof.get("department_id") if isinstance(prof, dict) else getattr(prof, "department_id", None))
                or default_department_id
                or "dept_general"
            )

            fac_duties = [d for d in (active_duties or []) if d.get("faculty_id") == fac_id]
            fac_allots = [a for a in (semester_allotments or []) if a.get("faculty_id") == fac_id]
            fac_slots = [
                s for s in (semester_slots or [])
                if s.get("faculty_id") == fac_id or fac_id in (s.get("co_faculty_ids") or [])
            ]

            metrics = self.calculate_workload_metrics_sync(
                faculty_id=fac_id,
                designation=desig_val,
                custom_max_hours=cmax,
                custom_min_hours=cmin,
                slots=fac_slots,
                allotments=fac_allots,
                institutional_duties=fac_duties,
            )

            clean_fac = fac_id.replace("fac_", "")
            record_id = f"wl_{clean_ay}_{sem_type_str}_sem{sem_num}_{clean_fac}"
            records.append({
                "id": record_id,
                "academic_year": academic_year,
                "semester": sem_num,
                "semester_type": sem_type.value,
                "faculty_id": fac_id,
                "department_id": dept_id,
                **metrics,
                "updated_at": now_iso,
            })

        if not records:
            return []

        db = firebase_manager.get_db()
        wl_col = workload_record_repository._get_collection_ref()

        def _commit_sync(b):
            if "timeout" in inspect.signature(b.commit).parameters:
                return b.commit(timeout=20.0)
            return b.commit()

        def _persist_one_sync(rec: Dict[str, Any]) -> None:
            doc_ref = wl_col.document(rec["id"])
            if "timeout" in inspect.signature(doc_ref.get).parameters:
                existing = doc_ref.get(timeout=10.0)
            else:
                existing = doc_ref.get()
            if getattr(existing, "exists", False):
                payload = {k: v for k, v in rec.items() if v is not None}
                payload.pop("id", None)
                payload.pop("created_at", None)
                payload["updated_at"] = now_iso
                doc_ref.update(payload)
            else:
                rec_create = dict(rec)
                rec_create.setdefault("created_at", now_iso)
                if hasattr(doc_ref, "create"):
                    doc_ref.create(rec_create)
                else:
                    doc_ref.set(rec_create)

        async def _persist_individually():
            for rec in records:
                await asyncio.wait_for(
                    asyncio.to_thread(_persist_one_sync, rec),
                    timeout=15.0,
                )
            await workload_record_repository._bump_sched_epoch()

        if hasattr(db, "batch"):
            try:
                batch = db.batch()
                op_count = 0
                for rec in records:
                    payload = dict(rec)
                    payload.setdefault("created_at", now_iso)
                    batch.set(wl_col.document(rec["id"]), payload, merge=True)
                    op_count += 1
                    if op_count >= 400:
                        await asyncio.wait_for(asyncio.to_thread(_commit_sync, batch), timeout=25.0)
                        batch = db.batch()
                        op_count = 0
                if op_count > 0:
                    await asyncio.wait_for(asyncio.to_thread(_commit_sync, batch), timeout=25.0)
                await workload_record_repository._bump_sched_epoch()
            except (asyncio.TimeoutError, TimeoutError):
                # Do not launch concurrent individual writes when batch commit timed out (outcome unknown).
                raise
            except Exception as exc:
                logger.warning("Batched workload persistence failed; retrying individually: %s", exc)
                await _persist_individually()
        else:
            await _persist_individually()

        return records


workload_service = WorkloadCalculationService()
