"""
Read-Only Institutional Verification Service for the Dean Portal.

Aggregates finalized/published timetables across Basic Science and all Engineering
departments, computes faculty schedules & workloads, classroom/laboratory utilization,
and executes non-mutating conflict & data-consistency inspections.

Strict invariants:
- NEVER writes, mutates, locks, approves, or publishes any Firestore record.
- Excludes all non-final timetables (DRAFT, LOCKED, ARCHIVED).
- Handles missing/deleted referenced documents gracefully.
"""

from collections import defaultdict
import re
from typing import Any, Dict, List, Optional, Set, Tuple

from app.core.config import settings
from app.core.cache import cache_manager
from app.models.entities import TimetableStatus
from app.repositories import (
    department_repository,
    faculty_repository,
    institutional_duty_repository,
    lab_repository,
    room_repository,
    subject_repository,
    timetable_repository,
    timetable_slot_repository,
)
from app.services.workload_service import WorkloadCalculationService


FINAL_TIMETABLE_STATUSES: Set[str] = {
    TimetableStatus.FINALIZED.value,
    TimetableStatus.PUBLISHED.value,
}

CANONICAL_DAYS: Tuple[str, ...] = (
    "Monday",
    "Tuesday",
    "Wednesday",
    "Thursday",
    "Friday",
    "Saturday",
)

DAY_NORMALIZATION_MAP: Dict[str, str] = {
    "MON": "Monday",
    "MONDAY": "Monday",
    "TUE": "Tuesday",
    "TUESDAY": "Tuesday",
    "WED": "Wednesday",
    "WEDNESDAY": "Wednesday",
    "THU": "Thursday",
    "THURSDAY": "Thursday",
    "FRI": "Friday",
    "FRIDAY": "Friday",
    "SAT": "Saturday",
    "SATURDAY": "Saturday",
}

PERIOD_RANGE: Tuple[int, ...] = (1, 2, 3, 4, 5, 6, 7)


def _normalize_day(raw_day: Any) -> Optional[str]:
    if raw_day is None:
        return None
    key = str(raw_day).strip().upper()
    return DAY_NORMALIZATION_MAP.get(key)


def _parse_time_minutes(time_str: Any) -> Optional[int]:
    if not time_str or not isinstance(time_str, str):
        return None
    m = re.match(r"^\s*(\d{1,2}):(\d{2})\s*$", time_str)
    if not m:
        return None
    return int(m.group(1)) * 60 + int(m.group(2))


def _infer_duration(slot: Dict[str, Any], is_lab: bool) -> int:
    explicit = (
        slot.get("duration_slots")
        or slot.get("session_duration_slots")
        or slot.get("duration")
    )
    if explicit is not None:
        try:
            val = int(explicit)
            if val >= 1:
                return val
        except (TypeError, ValueError):
            pass

    start_m = _parse_time_minutes(slot.get("start_time"))
    end_m = _parse_time_minutes(slot.get("end_time"))
    if start_m is not None and end_m is not None and end_m > start_m:
        diff = end_m - start_m
        if diff >= 90:
            return 2
        return 1

    if is_lab:
        slot_id = str(slot.get("id") or "")
        if re.search(r"p\d+_p\d+", slot_id, re.IGNORECASE):
            return 2
        return 2

    return 1


def _extract_batch(slot: Dict[str, Any]) -> Optional[str]:
    raw = slot.get("batch") or slot.get("batch_id")
    if raw:
        clean = str(raw).strip().upper()
        if clean and clean != "WHOLE_SECTION":
            return clean
    name_hint = str(slot.get("subject_name") or "")
    m = re.search(r"\bBatch\s*(B\d+)\b", name_hint, re.IGNORECASE)
    if m:
        return m.group(1).upper()
    id_hint = str(slot.get("id") or "")
    m2 = re.search(r"_(b\d+)(?:_|$)", id_hint, re.IGNORECASE)
    if m2:
        return m2.group(1).upper()
    return None


def _resolve_department_and_cycle(
    tt: Dict[str, Any],
    departments_map: Dict[str, Dict[str, Any]],
) -> Tuple[str, str, str, Optional[str]]:
    raw_dept = tt.get("department_id")
    tt_id = str(tt.get("id") or "").lower()
    explicit_cycle = tt.get("cycle")

    if raw_dept and str(raw_dept) in departments_map:
        dept = departments_map[str(raw_dept)]
        dept_id = str(raw_dept)
        dept_name = dept.get("name") or dept_id
        dept_code = dept.get("code") or dept_id.replace("dept_", "").upper()
        return dept_id, dept_name, dept_code, explicit_cycle

    if not raw_dept or str(raw_dept).upper() in ("BASIC_SCIENCE", "DEPT_BASIC_SCIENCE", "FIRST_YEAR"):
        cycle = explicit_cycle
        if not cycle:
            if "phy" in tt_id:
                cycle = "Physics Cycle"
            elif "chem" in tt_id:
                cycle = "Chemistry Cycle"
            elif "firstyear" in tt_id:
                cycle = "First Year"
        return (
            "BASIC_SCIENCE",
            "Basic Science & Foundational Engineering",
            "BS",
            cycle,
        )

    dept_str = str(raw_dept)
    return (
        dept_str,
        dept_str,
        dept_str.replace("dept_", "").upper(),
        explicit_cycle,
    )


def _normalize_room_type(facility_doc: Dict[str, Any], from_labs_collection: bool) -> str:
    if from_labs_collection:
        return "LABORATORY"
    raw_type = str(facility_doc.get("room_type") or "").upper()
    fac_id = str(facility_doc.get("id") or "").lower()
    if raw_type == "LAB" or fac_id.startswith("lab_"):
        return "LABORATORY"
    return "CLASSROOM"


class DeanVerificationService:
    """Read-only institutional timetable visualization & verification aggregator."""

    async def get_verification_snapshot(self, bypass_cache: bool = False) -> Dict[str, Any]:
        """
        Loads finalized/published timetables and related institutional collections
        from Firestore using Cache-Aside with stampede protection.
        """
        return await cache_manager.get_or_set(
            cache_manager.key_dean_verification_snapshot(),
            self._build_verification_snapshot_uncached,
            ttl_seconds=settings.CACHE_TTL_DEAN_VERIFICATION,
            bypass_cache=bypass_cache,
            cache_empty=True,
        )

    async def _build_verification_snapshot_uncached(self) -> Dict[str, Any]:
        """Executes authoritative read-only Firestore aggregation."""
        all_tts = await timetable_repository.list_all(limit=500)
        finalized_tts = [
            tt
            for tt in all_tts
            if str(tt.get("status") or "").upper() in FINAL_TIMETABLE_STATUSES
            and tt.get("is_active", True) is not False
        ]
        finalized_ids = {str(tt.get("id")) for tt in finalized_tts if tt.get("id")}

        all_slots = await timetable_slot_repository.list_all(limit=5000)
        finalized_raw_slots = [
            s for s in all_slots if str(s.get("timetable_id") or "") in finalized_ids
        ]

        raw_depts = await department_repository.list_all(limit=100)
        departments_map: Dict[str, Dict[str, Any]] = {
            str(d["id"]): d for d in raw_depts if d.get("id")
        }

        raw_subjects = await subject_repository.list_all(limit=1000)
        subjects_map: Dict[str, Dict[str, Any]] = {
            str(s["id"]): s for s in raw_subjects if s.get("id")
        }

        raw_faculty = await faculty_repository.list_all(limit=1000)
        faculty_map: Dict[str, Dict[str, Any]] = {
            str(f["id"]): f for f in raw_faculty if f.get("id")
        }

        raw_rooms = await room_repository.list_all(limit=500)
        raw_labs = await lab_repository.list_all(limit=500)
        raw_duties = await institutional_duty_repository.list_all(
            filters={"is_active": True}, limit=500
        )

        # Build unified facility catalog (rooms + labs, labs taking LABORATORY classification)
        facilities_map: Dict[str, Dict[str, Any]] = {}
        for r in raw_rooms:
            fid = str(r.get("id") or "")
            if not fid:
                continue
            f_type = _normalize_room_type(r, from_labs_collection=False)
            dept_info = departments_map.get(str(r.get("department_id") or ""), {})
            facilities_map[fid] = {
                "facility_id": fid,
                "name": r.get("name") or r.get("room_number") or fid,
                "room_number": r.get("room_number") or r.get("room_no") or r.get("name") or fid,
                "facility_type": f_type,
                "department_id": r.get("department_id") or "SHARED",
                "department_name": dept_info.get("name")
                or ("Institutional Shared" if not r.get("department_id") else str(r.get("department_id"))),
                "capacity": r.get("capacity"),
                "ownership_type": r.get("ownership_type") or ("SHARED" if not r.get("department_id") else "DEPARTMENT"),
                "availability_status": r.get("availability_status") or "AVAILABLE",
            }

        for lb in raw_labs:
            fid = str(lb.get("id") or "")
            if not fid:
                continue
            dept_info = departments_map.get(str(lb.get("department_id") or ""), {})
            facilities_map[fid] = {
                "facility_id": fid,
                "name": lb.get("name") or fid,
                "room_number": lb.get("room_no") or lb.get("room_number") or lb.get("name") or fid,
                "facility_type": "LABORATORY",
                "department_id": lb.get("department_id") or "SHARED",
                "department_name": dept_info.get("name")
                or ("Institutional Shared" if not lb.get("department_id") else str(lb.get("department_id"))),
                "capacity": lb.get("capacity"),
                "ownership_type": "DEPARTMENT" if lb.get("department_id") else "SHARED",
                "availability_status": lb.get("availability_status") or "AVAILABLE",
            }

        # Index timetable metadata
        tt_meta_map: Dict[str, Dict[str, Any]] = {}
        slots_by_tt: Dict[str, List[Dict[str, Any]]] = defaultdict(list)

        for tt in finalized_tts:
            tt_id = str(tt["id"])
            dept_id, dept_name, dept_code, cycle = _resolve_department_and_cycle(tt, departments_map)
            sem_num = tt.get("semester")
            sem_type = tt.get("semester_type")
            if not sem_type and sem_num is not None:
                try:
                    sem_type = "ODD" if int(sem_num) % 2 != 0 else "EVEN"
                except (TypeError, ValueError):
                    sem_type = None

            tt_meta_map[tt_id] = {
                "id": tt_id,
                "academic_year": str(tt.get("academic_year") or "2026-2027"),
                "semester": sem_num,
                "semester_type": sem_type or "ODD",
                "department_id": dept_id,
                "department_name": dept_name,
                "department_code": dept_code,
                "cycle": cycle,
                "section": str(tt.get("section") or "A"),
                "status": str(tt.get("status") or "").upper(),
                "updated_at": tt.get("updated_at") or tt.get("created_at"),
                "fixed_classroom_id": tt.get("fixed_classroom_id"),
            }

        # Enrich finalized slots
        enriched_slots: List[Dict[str, Any]] = []
        distinct_section_periods: Set[Tuple[str, str, int]] = set()
        represented_faculty_ids: Set[str] = set()
        utilized_classrooms: Set[str] = set()
        utilized_labs: Set[str] = set()

        for raw_slot in finalized_raw_slots:
            tt_id = str(raw_slot.get("timetable_id") or "")
            tt_meta = tt_meta_map.get(tt_id)
            if not tt_meta:
                continue

            slot_id = str(raw_slot.get("id") or "")
            day_norm = _normalize_day(raw_slot.get("day"))
            period_raw = raw_slot.get("period") if raw_slot.get("period") is not None else raw_slot.get("slot_number")
            try:
                period_num = int(period_raw) if period_raw is not None else None
            except (TypeError, ValueError):
                period_num = None

            sub_id = raw_slot.get("subject_id")
            sub_doc = subjects_map.get(str(sub_id)) if sub_id else None
            sub_code = (sub_doc or {}).get("course_code") or (sub_doc or {}).get("code") or raw_slot.get("subject_code") or ""
            sub_name = (sub_doc or {}).get("course_name") or (sub_doc or {}).get("name") or raw_slot.get("subject_name") or str(sub_id or "Unknown Subject")

            fac_id = raw_slot.get("faculty_id")
            fac_doc = faculty_map.get(str(fac_id)) if fac_id else None
            fac_name = (fac_doc or {}).get("name") or raw_slot.get("faculty_name") or (str(fac_id) if fac_id else "Unassigned")
            fac_dept_id = (fac_doc or {}).get("department_id") or raw_slot.get("department_id")
            fac_dept_info = departments_map.get(str(fac_dept_id or ""), {})
            fac_dept_name = fac_dept_info.get("name") or (str(fac_dept_id) if fac_dept_id else None)

            raw_lab_id = raw_slot.get("lab_id")
            raw_room_id = raw_slot.get("room_id")
            primary_fac_id = str(raw_lab_id or raw_room_id or "") or None
            facility_doc = facilities_map.get(primary_fac_id) if primary_fac_id else None

            sub_type_upper = str((sub_doc or {}).get("subject_type") or (sub_doc or {}).get("course_type") or "").upper()
            is_lab = bool(
                raw_slot.get("is_lab")
                or raw_slot.get("is_practical")
                or raw_lab_id
                or (raw_room_id and str(raw_room_id).lower().startswith("lab_"))
                or sub_type_upper in ("LAB", "PRACTICAL")
            )
            duration = _infer_duration(raw_slot, is_lab=is_lab)
            batch = _extract_batch(raw_slot)

            facility_type = (
                facility_doc.get("facility_type")
                if facility_doc
                else ("LABORATORY" if is_lab else "CLASSROOM")
            )
            facility_name = (
                (facility_doc or {}).get("name")
                or raw_slot.get("room_name")
                or raw_slot.get("lab_name")
                or (primary_fac_id or "Unassigned Facility")
            )

            enriched = {
                "id": slot_id,
                "timetable_id": tt_id,
                "academic_year": tt_meta["academic_year"],
                "semester": tt_meta["semester"],
                "semester_type": tt_meta["semester_type"],
                "department_id": tt_meta["department_id"],
                "department_name": tt_meta["department_name"],
                "department_code": tt_meta["department_code"],
                "cycle": tt_meta["cycle"],
                "section": tt_meta["section"],
                "day": day_norm,
                "raw_day": raw_slot.get("day"),
                "period": period_num,
                "duration": duration,
                "subject_id": str(sub_id) if sub_id else None,
                "subject_exists": bool(sub_id and sub_doc is not None),
                "subject_code": sub_code,
                "subject_name": sub_name,
                "faculty_id": str(fac_id) if fac_id else None,
                "faculty_exists": bool(fac_id and fac_doc is not None),
                "faculty_name": fac_name,
                "faculty_department_id": fac_dept_id,
                "faculty_department_name": fac_dept_name,
                "room_id": str(raw_room_id) if raw_room_id else None,
                "lab_id": str(raw_lab_id) if raw_lab_id else None,
                "facility_id": primary_fac_id,
                "facility_exists": bool(primary_fac_id and facility_doc is not None),
                "facility_name": facility_name,
                "facility_type": facility_type,
                "batch": batch,
                "is_lab": is_lab,
                "is_locked": bool(raw_slot.get("is_locked", False)),
            }

            enriched_slots.append(enriched)
            slots_by_tt[tt_id].append(enriched)

            if day_norm and period_num in PERIOD_RANGE:
                for offset in range(duration):
                    p = period_num + offset
                    if p in PERIOD_RANGE:
                        distinct_section_periods.add((tt_id, day_norm, p))

            if fac_id:
                represented_faculty_ids.add(str(fac_id))

            if primary_fac_id:
                if facility_type == "LABORATORY":
                    utilized_labs.add(primary_fac_id)
                else:
                    utilized_classrooms.add(primary_fac_id)

        # Build timetables output with sorted slots
        timetables_out: List[Dict[str, Any]] = []
        academic_years_set: Set[str] = set()
        semesters_set: Set[int] = set()
        departments_out_map: Dict[str, Dict[str, Any]] = {}
        sections_set: Set[str] = set()

        day_order = {d: i for i, d in enumerate(CANONICAL_DAYS)}
        for tt_id, meta in tt_meta_map.items():
            tt_slots = sorted(
                slots_by_tt.get(tt_id, []),
                key=lambda s: (
                    day_order.get(str(s.get("day")), 99),
                    s.get("period") or 99,
                    s.get("batch") or "",
                ),
            )
            academic_years_set.add(meta["academic_year"])
            if meta["semester"] is not None:
                try:
                    semesters_set.add(int(meta["semester"]))
                except (TypeError, ValueError):
                    pass
            departments_out_map[meta["department_id"]] = {
                "id": meta["department_id"],
                "name": meta["department_name"],
                "code": meta["department_code"],
            }
            sections_set.add(meta["section"])

            timetables_out.append({
                **meta,
                "slot_count": len(tt_slots),
                "slots": tt_slots,
            })

        timetables_out.sort(
            key=lambda t: (
                t["academic_year"],
                t["department_name"],
                t["semester"] or 0,
                t["section"],
            )
        )

        # Build Faculty Schedules & Workload Summary (institution-wide)
        slots_by_faculty: Dict[str, List[Dict[str, Any]]] = defaultdict(list)
        for s in enriched_slots:
            if s["faculty_id"]:
                slots_by_faculty[s["faculty_id"]].append(s)

        duties_by_faculty: Dict[str, List[Dict[str, Any]]] = defaultdict(list)
        for duty in raw_duties:
            dfid = duty.get("faculty_id")
            if dfid:
                duties_by_faculty[str(dfid)].append(duty)

        faculty_schedules: List[Dict[str, Any]] = []
        seen_faculty_ids: Set[str] = set()

        def _build_faculty_entry(fid: str, fdoc: Optional[Dict[str, Any]]) -> Dict[str, Any]:
            f_slots = sorted(
                slots_by_faculty.get(fid, []),
                key=lambda s: (
                    day_order.get(str(s.get("day")), 99),
                    s.get("period") or 99,
                    s.get("section") or "",
                ),
            )
            f_duties = duties_by_faculty.get(fid, [])
            workload = WorkloadCalculationService.calculate_workload_metrics_sync(
                faculty_id=fid,
                designation=(fdoc or {}).get("designation"),
                custom_max_hours=(fdoc or {}).get("max_weekly_hours"),
                custom_min_hours=(fdoc or {}).get("min_weekly_hours"),
                slots=[
                    {
                        "faculty_id": fid,
                        "day": s["day"] or "",
                        "period": s["period"] or 1,
                        "duration_slots": s["duration"],
                        "is_lab": s["is_lab"],
                        "lab_id": s["lab_id"],
                    }
                    for s in f_slots
                ],
                institutional_duties=f_duties,
            )
            dept_id = (fdoc or {}).get("department_id") or "UNASSIGNED"
            dept_info = departments_map.get(str(dept_id), {})
            return {
                "faculty_id": fid,
                "name": (fdoc or {}).get("name") or (f_slots[0]["faculty_name"] if f_slots else fid),
                "designation": (fdoc or {}).get("designation") or "Faculty",
                "department_id": dept_id,
                "department_name": dept_info.get("name") or str(dept_id),
                "email": (fdoc or {}).get("email"),
                "scheduled_periods_count": sum(s["duration"] for s in f_slots),
                "slots": f_slots,
                "workload": workload,
            }

        for fid, fdoc in faculty_map.items():
            seen_faculty_ids.add(fid)
            faculty_schedules.append(_build_faculty_entry(fid, fdoc))

        # Include any orphan faculty IDs referenced in finalized slots
        for fid in slots_by_faculty:
            if fid not in seen_faculty_ids:
                faculty_schedules.append(_build_faculty_entry(fid, None))

        faculty_schedules.sort(
            key=lambda f: (-len(f["slots"]), f["department_name"], f["name"])
        )

        # Build Classroom & Laboratory Utilization
        slots_by_facility: Dict[str, List[Dict[str, Any]]] = defaultdict(list)
        for s in enriched_slots:
            if s["facility_id"]:
                slots_by_facility[s["facility_id"]].append(s)

        facility_utilization: List[Dict[str, Any]] = []
        seen_facility_ids: Set[str] = set()

        def _build_facility_entry(fid: str, fmeta: Dict[str, Any]) -> Dict[str, Any]:
            occ_slots = sorted(
                slots_by_facility.get(fid, []),
                key=lambda s: (
                    day_order.get(str(s.get("day")), 99),
                    s.get("period") or 99,
                    s.get("section") or "",
                ),
            )
            occupied_map: Dict[Tuple[str, int], List[Dict[str, Any]]] = defaultdict(list)
            for s in occ_slots:
                if s["day"] and s["period"] in PERIOD_RANGE:
                    for offset in range(s["duration"]):
                        p = s["period"] + offset
                        if p in PERIOD_RANGE:
                            occupied_map[(s["day"], p)].append(s)

            available_by_day: Dict[str, List[int]] = {}
            occupied_by_day: Dict[str, List[int]] = {}
            for d in CANONICAL_DAYS:
                occ_ps = [p for p in PERIOD_RANGE if (d, p) in occupied_map]
                avail_ps = [p for p in PERIOD_RANGE if (d, p) not in occupied_map]
                occupied_by_day[d] = occ_ps
                available_by_day[d] = avail_ps

            return {
                **fmeta,
                "occupied_slot_count": len(occ_slots),
                "occupied_period_count": len(occupied_map),
                "total_weekly_periods": len(CANONICAL_DAYS) * len(PERIOD_RANGE),
                "occupied_slots": occ_slots,
                "occupied_periods_by_day": occupied_by_day,
                "available_periods_by_day": available_by_day,
            }

        for fid, fmeta in facilities_map.items():
            seen_facility_ids.add(fid)
            facility_utilization.append(_build_facility_entry(fid, fmeta))

        for fid in slots_by_facility:
            if fid not in seen_facility_ids:
                sample = slots_by_facility[fid][0]
                facility_utilization.append(
                    _build_facility_entry(
                        fid,
                        {
                            "facility_id": fid,
                            "name": sample.get("facility_name") or fid,
                            "room_number": sample.get("facility_name") or fid,
                            "facility_type": sample.get("facility_type") or "CLASSROOM",
                            "department_id": sample.get("department_id") or "UNKNOWN",
                            "department_name": sample.get("department_name") or "Unknown",
                            "capacity": None,
                            "ownership_type": "UNKNOWN",
                            "availability_status": "UNVERIFIED",
                        },
                    )
                )

        facility_utilization.sort(
            key=lambda r: (
                -r["occupied_period_count"],
                r["facility_type"],
                r["department_name"],
                r["name"],
            )
        )

        # Run Read-Only Institutional Verification & Conflict Inspection
        verification_report = self._build_verification_report(
            timetables_out=timetables_out,
            enriched_slots=enriched_slots,
        )

        return {
            "summary": {
                "finalized_timetables_count": len(timetables_out),
                "departments_represented_count": len(departments_out_map),
                "faculty_represented_count": len(represented_faculty_ids),
                "classrooms_utilized_count": len(utilized_classrooms),
                "labs_utilized_count": len(utilized_labs),
                "total_scheduled_periods": len(distinct_section_periods),
                "total_slot_records": len(enriched_slots),
            },
            "filters": {
                "academic_years": sorted(academic_years_set),
                "semesters": sorted(semesters_set),
                "departments": sorted(
                    departments_out_map.values(), key=lambda d: d["name"]
                ),
                "sections": sorted(sections_set),
            },
            "timetables": timetables_out,
            "faculty_schedules": faculty_schedules,
            "facility_utilization": facility_utilization,
            "verification_report": verification_report,
        }

    def _build_verification_report(
        self,
        timetables_out: List[Dict[str, Any]],
        enriched_slots: List[Dict[str, Any]],
    ) -> Dict[str, Any]:
        conflicts: List[Dict[str, Any]] = []
        consistency_issues: List[Dict[str, Any]] = []

        faculty_grid: Dict[Tuple[str, str, int], List[Dict[str, Any]]] = defaultdict(list)
        classroom_grid: Dict[Tuple[str, str, int], List[Dict[str, Any]]] = defaultdict(list)
        lab_grid: Dict[Tuple[str, str, int], List[Dict[str, Any]]] = defaultdict(list)

        # Check empty finalized timetables
        for tt in timetables_out:
            if tt["slot_count"] == 0:
                consistency_issues.append({
                    "category": "INCOMPLETE_TIMETABLE",
                    "severity": "WARNING",
                    "timetable_id": tt["id"],
                    "slot_id": None,
                    "day": None,
                    "period": None,
                    "department_name": tt["department_name"],
                    "section": tt["section"],
                    "message": (
                        f"Finalized timetable '{tt['id']}' ({tt['department_name']} Sec {tt['section']}) "
                        "contains 0 scheduled slots."
                    ),
                })

        for slot in enriched_slots:
            day = slot["day"]
            period = slot["period"]
            duration = slot["duration"]
            tt_label = f"{slot['department_name']} Sem {slot['semester']} Sec {slot['section']}"

            # 1. Incomplete slot geometry check
            if not day or period not in PERIOD_RANGE:
                consistency_issues.append({
                    "category": "INCOMPLETE_ENTRY",
                    "severity": "WARNING",
                    "timetable_id": slot["timetable_id"],
                    "slot_id": slot["id"],
                    "day": slot.get("raw_day"),
                    "period": period,
                    "department_name": slot["department_name"],
                    "section": slot["section"],
                    "message": f"Slot '{slot['id']}' ({tt_label}) has missing or invalid day/period.",
                })
                continue

            # 2. Missing referenced records checks
            if not slot["subject_id"] or not slot["subject_exists"]:
                consistency_issues.append({
                    "category": "MISSING_SUBJECT",
                    "severity": "WARNING",
                    "timetable_id": slot["timetable_id"],
                    "slot_id": slot["id"],
                    "day": day,
                    "period": period,
                    "department_name": slot["department_name"],
                    "section": slot["section"],
                    "message": (
                        f"Missing or unresolved subject reference '{slot['subject_id'] or 'NONE'}' "
                        f"in {tt_label} on {day} Period {period}."
                    ),
                })

            if not slot["faculty_id"] or not slot["faculty_exists"]:
                consistency_issues.append({
                    "category": "MISSING_FACULTY",
                    "severity": "WARNING",
                    "timetable_id": slot["timetable_id"],
                    "slot_id": slot["id"],
                    "day": day,
                    "period": period,
                    "department_name": slot["department_name"],
                    "section": slot["section"],
                    "message": (
                        f"Missing or unresolved faculty reference '{slot['faculty_id'] or 'NONE'}' "
                        f"for {slot['subject_name']} in {tt_label} on {day} Period {period}."
                    ),
                })

            if not slot["facility_id"] or not slot["facility_exists"]:
                consistency_issues.append({
                    "category": "MISSING_FACILITY",
                    "severity": "WARNING",
                    "timetable_id": slot["timetable_id"],
                    "slot_id": slot["id"],
                    "day": day,
                    "period": period,
                    "department_name": slot["department_name"],
                    "section": slot["section"],
                    "message": (
                        f"Missing or unresolved room/lab reference '{slot['facility_id'] or 'NONE'}' "
                        f"for {slot['subject_name']} in {tt_label} on {day} Period {period}."
                    ),
                })

            # 3. Batch & Lab Duration consistency checks
            if slot["is_lab"]:
                if not slot["batch"]:
                    consistency_issues.append({
                        "category": "INCONSISTENT_BATCH",
                        "severity": "WARNING",
                        "timetable_id": slot["timetable_id"],
                        "slot_id": slot["id"],
                        "day": day,
                        "period": period,
                        "department_name": slot["department_name"],
                        "section": slot["section"],
                        "message": (
                            f"Practical session '{slot['subject_name']}' in {tt_label} "
                            f"({day} Period {period}) is missing a B1/B2 batch identifier."
                        ),
                    })
                if duration < 2:
                    consistency_issues.append({
                        "category": "INCONSISTENT_BATCH",
                        "severity": "WARNING",
                        "timetable_id": slot["timetable_id"],
                        "slot_id": slot["id"],
                        "day": day,
                        "period": period,
                        "department_name": slot["department_name"],
                        "section": slot["section"],
                        "message": (
                            f"Practical session '{slot['subject_name']}' in {tt_label} "
                            f"({day} Period {period}) has duration {duration} instead of 2 periods."
                        ),
                    })
            elif slot["batch"]:
                consistency_issues.append({
                    "category": "INCONSISTENT_BATCH",
                    "severity": "WARNING",
                    "timetable_id": slot["timetable_id"],
                    "slot_id": slot["id"],
                    "day": day,
                    "period": period,
                    "department_name": slot["department_name"],
                    "section": slot["section"],
                    "message": (
                        f"Theory session '{slot['subject_name']}' in {tt_label} "
                        f"({day} Period {period}) unexpectedly carries batch tag '{slot['batch']}'."
                    ),
                })

            # 4. Expand across physical period range for conflict detection
            for offset in range(duration):
                p = period + offset
                if p not in PERIOD_RANGE:
                    continue
                if slot["faculty_id"]:
                    faculty_grid[(slot["faculty_id"], day, p)].append(slot)
                if slot["facility_id"]:
                    if slot["facility_type"] == "LABORATORY":
                        lab_grid[(slot["facility_id"], day, p)].append(slot)
                    else:
                        classroom_grid[(slot["facility_id"], day, p)].append(slot)

        # Evaluate Conflicts
        for (fid, day, period), items in sorted(faculty_grid.items()):
            if len(items) > 1:
                distinct_sessions = {
                    (x["timetable_id"], x["subject_code"], x["batch"] or "WHOLE")
                    for x in items
                }
                if len(distinct_sessions) > 1 or len(items) > 1:
                    overlap_has_lab = any(x["is_lab"] for x in items)
                    summary_desc = "; ".join(
                        f"{x['department_code']} Sem {x['semester']} Sec {x['section']} "
                        f"({x['subject_code'] or x['subject_name']}"
                        f"{' [' + x['batch'] + ']' if x['batch'] else ''})"
                        for x in items
                    )
                    conflicts.append({
                        "category": "FACULTY_CONFLICT",
                        "severity": "ERROR",
                        "entity_id": fid,
                        "entity_name": items[0]["faculty_name"],
                        "day": day,
                        "period": period,
                        "includes_lab_overlap": overlap_has_lab,
                        "timetable_ids": sorted({x["timetable_id"] for x in items}),
                        "message": (
                            f"Faculty '{items[0]['faculty_name']}' has {len(items)} concurrent assignments "
                            f"on {day} Period {period}: {summary_desc}."
                        ),
                    })

        for (rid, day, period), items in sorted(classroom_grid.items()):
            if len(items) > 1:
                summary_desc = "; ".join(
                    f"{x['department_code']} Sem {x['semester']} Sec {x['section']} ({x['subject_code'] or x['subject_name']})"
                    for x in items
                )
                conflicts.append({
                    "category": "CLASSROOM_CONFLICT",
                    "severity": "ERROR",
                    "entity_id": rid,
                    "entity_name": items[0]["facility_name"],
                    "day": day,
                    "period": period,
                    "includes_lab_overlap": False,
                    "timetable_ids": sorted({x["timetable_id"] for x in items}),
                    "message": (
                        f"Classroom '{items[0]['facility_name']}' is double-booked on {day} Period {period}: {summary_desc}."
                    ),
                })

        for (lid, day, period), items in sorted(lab_grid.items()):
            if len(items) > 1:
                summary_desc = "; ".join(
                    f"{x['department_code']} Sem {x['semester']} Sec {x['section']} "
                    f"({x['subject_code'] or x['subject_name']}"
                    f"{' [' + x['batch'] + ']' if x['batch'] else ''})"
                    for x in items
                )
                conflicts.append({
                    "category": "LABORATORY_CONFLICT",
                    "severity": "ERROR",
                    "entity_id": lid,
                    "entity_name": items[0]["facility_name"],
                    "day": day,
                    "period": period,
                    "includes_lab_overlap": True,
                    "timetable_ids": sorted({x["timetable_id"] for x in items}),
                    "message": (
                        f"Laboratory '{items[0]['facility_name']}' is assigned to multiple sessions simultaneously "
                        f"on {day} Period {period}: {summary_desc}."
                    ),
                })

        faculty_conflict_count = sum(1 for c in conflicts if c["category"] == "FACULTY_CONFLICT")
        classroom_conflict_count = sum(1 for c in conflicts if c["category"] == "CLASSROOM_CONFLICT")
        lab_conflict_count = sum(1 for c in conflicts if c["category"] == "LABORATORY_CONFLICT")

        missing_sub = sum(1 for i in consistency_issues if i["category"] == "MISSING_SUBJECT")
        missing_fac = sum(1 for i in consistency_issues if i["category"] == "MISSING_FACULTY")
        missing_facility = sum(1 for i in consistency_issues if i["category"] == "MISSING_FACILITY")
        incomplete_entry = sum(
            1 for i in consistency_issues if i["category"] in ("INCOMPLETE_ENTRY", "INCOMPLETE_TIMETABLE")
        )
        inconsistent_batch = sum(1 for i in consistency_issues if i["category"] == "INCONSISTENT_BATCH")

        if conflicts:
            overall_status = "CONFLICTS_DETECTED"
        elif consistency_issues:
            overall_status = "WARNINGS_ONLY"
        else:
            overall_status = "VERIFIED_CLEAN"

        return {
            "overall_status": overall_status,
            "summary": {
                "total_conflicts": len(conflicts),
                "faculty_conflicts": faculty_conflict_count,
                "classroom_conflicts": classroom_conflict_count,
                "laboratory_conflicts": lab_conflict_count,
                "total_consistency_issues": len(consistency_issues),
                "missing_subject_count": missing_sub,
                "missing_faculty_count": missing_fac,
                "missing_facility_count": missing_facility,
                "incomplete_entry_count": incomplete_entry,
                "inconsistent_batch_count": inconsistent_batch,
            },
            "conflicts": conflicts,
            "consistency_issues": consistency_issues,
        }


dean_verification_service = DeanVerificationService()
