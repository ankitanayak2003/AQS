"""
Timetable Constraint Validation Engine for AQS.
Validates proposed schedules against all institutional, VTU, facility,
batch, and cross-department conflict rules.
"""

from typing import List, Dict, Any, Optional
import re
from collections import defaultdict
from app.models.entities import (
    TimetableSlot,
    DayOfWeek,
    Subject,
    FacultyProfile,
    Room,
    Lab,
    Timetable,
)
from app.schemas.entities import TimetableValidationResponse
from app.core.facility_groups import get_physical_facility_key


def _is_shared_common_event(slot_a: TimetableSlot, slot_b: TimetableSlot) -> bool:
    """Returns True when two different timetables share the exact same institution-wide common event."""
    if slot_a.timetable_id == slot_b.timetable_id:
        return False
    a_evt = getattr(slot_a, "common_event_id", None)
    b_evt = getattr(slot_b, "common_event_id", None)
    if a_evt and b_evt and a_evt == b_evt:
        return True
    a_type = str(getattr(slot_a, "session_type", "") or "").upper()
    b_type = str(getattr(slot_b, "session_type", "") or "").upper()
    return a_type == "NSS" and b_type == "NSS"


class ScheduleValidationEngine:
    """Rigorous constraint validator for timetable grids."""

    def validate_slots(
        self,
        slots: List[TimetableSlot],
        subjects_map: Dict[str, Subject],
        faculty_map: Dict[str, FacultyProfile],
        rooms_map: Dict[str, Room],
        labs_map: Dict[str, Lab],
        institutional_locked_slots: Optional[List[Dict[str, Any]]] = None,
        external_department_slots: Optional[List[TimetableSlot]] = None,
        institutional_duties: Optional[List[Dict[str, Any]]] = None,
        lunch_period: int = 5,
        required_non_empty_days: Optional[List[str]] = None,
    ) -> TimetableValidationResponse:
        """
        Validates a collection of timetable slots against all institutional, VTU, facility,
        batch, and cross-department conflict rules.
        """
        clashes: List[Dict[str, Any]] = []
        messages: List[str] = []

        # Index structures for duplicate detection
        faculty_schedule = defaultdict(list)  # (faculty_id, day, slot_number) -> [slot]
        room_schedule = defaultdict(list)     # (room_id, day, slot_number) -> [slot]
        lab_schedule = defaultdict(list)      # (lab_id, day, slot_number) -> [slot]
        section_schedule = defaultdict(list)  # (day, slot_number, batch) -> [slot]
        practical_sessions = defaultdict(list)  # practical_session_id -> [slots]
        faculty_hours: Dict[str, float] = defaultdict(float)
        faculty_daily_lectures: Dict[tuple[str, str], int] = defaultdict(int)

        # Faculty session type index for adjacency checks: (faculty_id, day, period) -> is_lab
        faculty_period_types = {}

        from app.services.workload_service import compute_effective_session_workload

        # 1. Index external department slots (e.g. Basic Science faculty teaching in other branches)
        if external_department_slots:
            for ex_slot in external_department_slots:
                ex_is_lab = bool(getattr(ex_slot, "is_lab", False) or ex_slot.lab_id)
                ex_dur = max(1, int(getattr(ex_slot, "duration_slots", 1) or 1))
                ex_eff = compute_effective_session_workload(ex_dur, is_lab=ex_is_lab)
                ex_team: List[str] = []
                if ex_slot.faculty_id and str(ex_slot.faculty_id).strip() not in ("", "fac_unassigned", "Unassigned"):
                    ex_team.append(ex_slot.faculty_id)
                for cf in getattr(ex_slot, "co_faculty_ids", None) or []:
                    if cf and str(cf).strip() not in ("", "fac_unassigned", "Unassigned") and cf not in ex_team:
                        ex_team.append(cf)
                for ex_fid in ex_team:
                    faculty_hours[ex_fid] += ex_eff
                    ex_stype = str(getattr(ex_slot, "session_type", None) or "THEORY").upper()
                    if not ex_is_lab and ex_stype == "THEORY":
                        ex_day_str = ex_slot.day.value if hasattr(ex_slot.day, "value") else str(ex_slot.day).upper()
                        faculty_daily_lectures[(ex_fid, ex_day_str)] += ex_dur
                for step in range(ex_dur):
                    ex_occ_p = int(ex_slot.slot_number) + step
                    for ex_fid in ex_team:
                        faculty_schedule[(ex_fid, ex_slot.day, ex_occ_p)].append(ex_slot)
                    if ex_slot.room_id:
                        ex_r_key = get_physical_facility_key(
                            ex_slot.room_id, labs_by_id=labs_map, rooms_by_id=rooms_map
                        )
                        room_schedule[(ex_r_key, ex_slot.day, ex_occ_p)].append(ex_slot)
                        if ex_r_key.startswith("SHARED_LAB_"):
                            lab_schedule[(ex_r_key, ex_slot.day, ex_occ_p)].append(ex_slot)
                    if ex_slot.lab_id:
                        ex_l_key = get_physical_facility_key(
                            ex_slot.lab_id, labs_by_id=labs_map, rooms_by_id=rooms_map
                        )
                        lab_schedule[(ex_l_key, ex_slot.day, ex_occ_p)].append(ex_slot)

        # 2. Process all current timetable slots
        for slot in slots:
            sub = subjects_map.get(slot.subject_id)
            fac = faculty_map.get(slot.faculty_id)
            rm = rooms_map.get(slot.room_id) if slot.room_id else None
            lb = labs_map.get(slot.lab_id) if slot.lab_id else None

            sub_title = sub.course_name if sub else slot.subject_id
            fac_name = fac.name if fac else slot.faculty_id

            f_dur = getattr(slot, "duration_slots", 1) or 1
            # In the 7-period institutional grid (lunch_period == 5), Tea Break sits between Period 2 and Period 3,
            # and Lunch Break sits between Period 4 and Period 5. Neither break may be crossed by multi-period sessions.
            if lunch_period == 5:
                if f_dur > 1 and slot.slot_number <= 2 and (slot.slot_number + f_dur - 1) >= 3:
                    clashes.append({
                        "type": "TEA_BREAK_VIOLATION",
                        "severity": "ERROR",
                        "slot_id": slot.id,
                        "message": f"Multi-period session for '{sub_title}' crosses institutional tea break between Period 2 and Period 3.",
                    })
                if f_dur > 1 and slot.slot_number <= 4 and (slot.slot_number + f_dur - 1) >= 5:
                    clashes.append({
                        "type": "LUNCH_PERIOD_VIOLATION",
                        "severity": "ERROR",
                        "slot_id": slot.id,
                        "message": f"Multi-period session for '{sub_title}' crosses institutional lunch break between Period 4 and Period 5.",
                    })
            elif slot.slot_number == lunch_period:
                clashes.append({
                    "type": "LUNCH_PERIOD_VIOLATION",
                    "severity": "ERROR",
                    "slot_id": slot.id,
                    "message": f"Session for '{sub_title}' scheduled during institutional lunch break (Period {lunch_period}).",
                })
            is_lab_sess = bool(getattr(slot, "is_lab", False) or slot.lab_id)
            eff_sess_wl = compute_effective_session_workload(f_dur, is_lab=is_lab_sess)
            slot_fac_team: List[str] = []
            if slot.faculty_id and str(slot.faculty_id).strip() not in ("", "fac_unassigned", "Unassigned"):
                slot_fac_team.append(slot.faculty_id)
            for cf in getattr(slot, "co_faculty_ids", None) or []:
                if cf and str(cf).strip() not in ("", "fac_unassigned", "Unassigned") and cf not in slot_fac_team:
                    slot_fac_team.append(cf)
            for t_fid in slot_fac_team:
                faculty_hours[t_fid] += eff_sess_wl
                stype = str(getattr(slot, "session_type", None) or ("LAB" if is_lab_sess else "THEORY")).upper()
                if not is_lab_sess and stype == "THEORY":
                    day_str = slot.day.value if hasattr(slot.day, "value") else str(slot.day).upper()
                    faculty_daily_lectures[(t_fid, day_str)] += int(f_dur)

            for step in range(f_dur):
                current_p = slot.slot_number + step
                day_u = slot.day.value if hasattr(slot.day, "value") else str(slot.day).upper()
                slot_stype = str(getattr(slot, "session_type", "") or "").upper()
                slot_sid = str(getattr(slot, "subject_id", "") or "").strip().lower()
                slot_scode = str(getattr(slot, "subject_code", "") or "").strip().upper()
                slot_sname = str(getattr(slot, "subject_name", "") or "").strip().upper()
                is_mmm_inst = (
                    slot_sid in ("inst_mmm", "mmm")
                    or slot_scode == "MMM"
                    or "MENTOR MENTEE" in slot_sname
                    or slot_stype == "INSTITUTIONAL"
                )
                is_nss_inst = (
                    slot_stype == "NSS"
                    or slot_sid in ("inst_nss", "nss")
                    or slot_scode == "NSS"
                    or "NATIONAL SERVICE SCHEME" in slot_sname
                )
                if day_u == "SATURDAY" and current_p > 3 and not (is_mmm_inst or is_nss_inst):
                    clashes.append({
                        "type": "SATURDAY_AFTERNOON_VIOLATION",
                        "severity": "ERROR",
                        "day": day_u,
                        "slot_number": current_p,
                        "slot_id": slot.id,
                        "message": f"Session for '{sub_title}' violates Saturday restriction (Period {current_p} > 3 must remain empty).",
                    })
                if (
                    day_u == "TUESDAY"
                    and current_p in (6, 7)
                    and not (is_nss_inst or is_mmm_inst or getattr(slot, "is_common_event", False))
                ):
                    clashes.append({
                        "type": "NSS_RESERVED_SLOT_VIOLATION",
                        "severity": "ERROR",
                        "day": day_u,
                        "slot_number": current_p,
                        "slot_id": slot.id,
                        "message": (
                            f"Tuesday Period {current_p} is reserved institution-wide for NSS – National Service Scheme "
                            f"and cannot be occupied by '{sub_title}'."
                        ),
                    })
                for t_fid in slot_fac_team:
                    faculty_period_types[(t_fid, slot.day.value, current_p)] = is_lab_sess

                    # Check Faculty Double-Booking (lead and co-faculty)
                    f_key = (t_fid, slot.day, current_p)
                    existing_f = faculty_schedule[f_key]
                    conflicting_f = [ex for ex in existing_f if not _is_shared_common_event(slot, ex)]
                    if conflicting_f:
                        tf_prof = faculty_map.get(t_fid)
                        tf_name = tf_prof.name if tf_prof else t_fid
                        clashes.append({
                            "type": "FACULTY_DOUBLE_BOOKING",
                            "severity": "ERROR",
                            "faculty_id": t_fid,
                            "day": slot.day.value,
                            "slot_number": current_p,
                            "message": (
                                f"Faculty '{tf_name}' is double-booked on {slot.day.value} at Period {current_p} "
                                f"across sessions or departments."
                            ),
                        })
                    faculty_schedule[f_key].append(slot)

                # Check Classroom Double-Booking
                if slot.room_id:
                    phys_room_key = get_physical_facility_key(
                        slot.room_id, labs_by_id=labs_map, rooms_by_id=rooms_map
                    )
                    r_key = (phys_room_key, slot.day, current_p)
                    existing_r = room_schedule[r_key]
                    conflicting_r = [ex for ex in existing_r if not _is_shared_common_event(slot, ex)]
                    if conflicting_r:
                        rm_name = rm.name if rm else slot.room_id
                        clashes.append({
                            "type": "ROOM_DOUBLE_BOOKING",
                            "severity": "ERROR",
                            "room_id": slot.room_id,
                            "day": slot.day.value,
                            "slot_number": current_p,
                            "message": f"Classroom '{rm_name}' is double-booked on {slot.day.value} at Period {current_p}.",
                        })
                    room_schedule[r_key].append(slot)

                # Check Laboratory Double-Booking & Suitability
                if slot.lab_id:
                    phys_lab_key = get_physical_facility_key(
                        slot.lab_id, labs_by_id=labs_map, rooms_by_id=rooms_map
                    )
                    l_key = (phys_lab_key, slot.day, current_p)
                    existing_l = lab_schedule[l_key]
                    if existing_l:
                        lb_name = lb.name if lb else slot.lab_id
                        clashes.append({
                            "type": "LAB_DOUBLE_BOOKING",
                            "severity": "ERROR",
                            "lab_id": slot.lab_id,
                            "day": slot.day.value,
                            "slot_number": current_p,
                            "message": f"Laboratory '{lb_name}' is assigned to multiple batches or sessions on {slot.day.value} Period {current_p}.",
                        })
                    lab_schedule[l_key].append(slot)

                # Validate Lab Availability
                if lb:
                    if lb.availability_status in ("MAINTENANCE", "UNAVAILABLE") or not lb.is_available:
                        clashes.append({
                            "type": "LAB_UNAVAILABLE",
                            "severity": "ERROR",
                            "lab_id": slot.lab_id,
                            "message": f"Laboratory '{lb.name}' is under maintenance/unavailable and cannot be assigned.",
                        })

                    # Validate Lab Capacity against Batch Size
                    batch_size = slot.batch_student_count or 30
                    if batch_size > lb.capacity:
                        clashes.append({
                            "type": "LAB_CAPACITY_EXCEEDED",
                            "severity": "ERROR",
                            "lab_id": slot.lab_id,
                            "batch": slot.batch,
                            "message": f"Batch size ({batch_size}) exceeds laboratory '{lb.name}' capacity ({lb.capacity}).",
                        })

            # Check Student Batch / Whole-Section Conflicts across all occupied periods
            batch_id = slot.batch or "WHOLE_SECTION"
            for step in range(f_dur):
                current_p = slot.slot_number + step
                s_key = (slot.day, current_p, batch_id)
                existing_s = section_schedule[s_key]
                overlap_whole = section_schedule[(slot.day, current_p, "WHOLE_SECTION")] if batch_id != "WHOLE_SECTION" else []
                overlap_batches = (
                    section_schedule[(slot.day, current_p, "B1")] + section_schedule[(slot.day, current_p, "B2")]
                    if batch_id == "WHOLE_SECTION" else []
                )
                if existing_s or overlap_whole or overlap_batches:
                    clashes.append({
                        "type": "BATCH_OVERLAP",
                        "severity": "ERROR",
                        "day": slot.day.value,
                        "slot_number": current_p,
                        "batch": batch_id,
                        "message": f"Section/batch '{batch_id}' has overlapping sessions on {slot.day.value} Period {current_p}.",
                    })
                section_schedule[s_key].append(slot)

            # If slot is whole class, check clash with any active sub-batch
            if batch_id == "WHOLE_SECTION":
                for b_name in ("B1", "B2", "B3", "B4"):
                    sub_key = (slot.day, slot.slot_number, b_name)
                    if sub_key in section_schedule:
                        clashes.append({
                            "type": "SECTION_BATCH_COLLISION",
                            "severity": "ERROR",
                            "day": slot.day.value,
                            "slot_number": slot.slot_number,
                            "message": f"Whole class lecture collides with parallel practical batch '{b_name}'.",
                        })

            # Track practical and NSS sessions for consecutive period checks
            if slot.is_lab and slot.practical_session_id:
                practical_sessions[slot.practical_session_id].append(slot)
            elif getattr(slot, "session_type", None) == "NSS" and slot.practical_session_id:
                practical_sessions[slot.practical_session_id].append(slot)

            # Unresolved Laboratory Allocation Check
            if slot.allocation_status == "PENDING_LAB_ALLOCATION":
                clashes.append({
                    "type": "PENDING_LAB_ALLOCATION",
                    "severity": "WARNING",
                    "slot_id": slot.id,
                    "message": f"Practical session for '{sub_title}' is pending laboratory assignment.",
                })

        # 3. Check Consecutive Periods for Practical Sessions & Duration Rule (2P default, 3P CAED only)
        def _is_caed_slot(slot_obj: TimetableSlot) -> bool:
            sub_obj = subjects_map.get(slot_obj.subject_id)
            code_u = str(
                getattr(sub_obj, "course_code", "")
                or getattr(sub_obj, "code", "")
                or getattr(slot_obj, "subject_code", "")
                or slot_obj.subject_id
                or ""
            ).strip().upper()
            name_u = str(
                getattr(sub_obj, "course_name", "")
                or getattr(slot_obj, "subject_name", "")
                or ""
            ).strip().upper()
            return (
                code_u.startswith("25MECC13")
                or "MECC13" in code_u
                or bool(re.search(r"\bCAED\b", code_u))
                or "COMPUTER AIDED ENGINEERING DRAWING" in name_u
                or bool(re.search(r"\bCAED\b", name_u))
            )

        for slot in slots:
            f_dur = getattr(slot, "duration_slots", 1) or 1
            if (slot.is_lab or slot.lab_id) and f_dur >= 3 and not _is_caed_slot(slot):
                sub_obj = subjects_map.get(slot.subject_id)
                sub_title = sub_obj.course_name if sub_obj else slot.subject_id
                clashes.append({
                    "type": "INVALID_LAB_DURATION",
                    "severity": "ERROR",
                    "subject_id": slot.subject_id,
                    "day": slot.day.value if hasattr(slot.day, "value") else str(slot.day),
                    "slot_number": slot.slot_number,
                    "message": (
                        f"Laboratory '{sub_title}' has duration {f_dur} periods; "
                        "only CAED may occupy 3 consecutive periods (all other labs must be 2 periods)."
                    ),
                })

        for sess_id, sess_slots in practical_sessions.items():
            if len(sess_slots) < 2:
                clashes.append({
                    "type": "NON_CONSECUTIVE_PRACTICAL",
                    "severity": "ERROR",
                    "practical_session_id": sess_id,
                    "message": f"Practical session '{sess_id}' requires consecutive periods but has only {len(sess_slots)} slot.",
                })
            else:
                sorted_slots = sorted(sess_slots, key=lambda s: s.slot_number)
                is_caed_sess = any(_is_caed_slot(s) for s in sorted_slots)
                if not is_caed_sess and len(sorted_slots) > 2:
                    sub_obj = subjects_map.get(sorted_slots[0].subject_id)
                    sub_title = sub_obj.course_name if sub_obj else sorted_slots[0].subject_id
                    clashes.append({
                        "type": "INVALID_LAB_DURATION",
                        "severity": "ERROR",
                        "practical_session_id": sess_id,
                        "subject_id": sorted_slots[0].subject_id,
                        "message": (
                            f"Laboratory session '{sub_title}' occupies {len(sorted_slots)} periods; "
                            "only CAED may occupy 3 consecutive periods (all other labs must occupy 2 periods)."
                        ),
                    })
                for i in range(len(sorted_slots) - 1):
                    s1, s2 = sorted_slots[i], sorted_slots[i + 1]
                    if s2.slot_number != s1.slot_number + 1:
                        clashes.append({
                            "type": "NON_CONSECUTIVE_PRACTICAL",
                            "severity": "ERROR",
                            "practical_session_id": sess_id,
                            "message": (
                                f"Practical session '{sess_id}' is split non-consecutively "
                                f"between Period {s1.slot_number} and Period {s2.slot_number}."
                            ),
                        })
                    if s1.lab_id != s2.lab_id:
                        clashes.append({
                            "type": "LAB_CHANGE_DURING_SESSION",
                            "severity": "ERROR",
                            "practical_session_id": sess_id,
                            "message": f"Practical session '{sess_id}' changes labs mid-session ({s1.lab_id} -> {s2.lab_id}).",
                        })

        # 4. Check Theory/Lab Adjacency Restriction
        # Hard restriction: Do not schedule theory immediately before or after a faculty member's lab
        checked_adjacent_pairs = set()
        for (f_id, day_val, p_num), is_lab in faculty_period_types.items():
            if is_lab:
                fac = faculty_map.get(f_id)
                f_name = fac.name if fac else f_id

                # Check period immediately before
                if (f_id, day_val, p_num - 1) in faculty_period_types:
                    if not faculty_period_types[(f_id, day_val, p_num - 1)]:  # was theory
                        pair_key = (f_id, day_val, p_num - 1, p_num)
                        if pair_key not in checked_adjacent_pairs:
                            checked_adjacent_pairs.add(pair_key)
                            clashes.append({
                                "type": "THEORY_LAB_ADJACENCY_VIOLATION",
                                "severity": "ERROR",
                                "faculty_id": f_id,
                                "day": day_val,
                                "period": p_num,
                                "message": (
                                    f"Theory/Lab adjacency restriction: Faculty '{f_name}' has a theory class "
                                    f"scheduled immediately before a practical lab session on {day_val} (Period {p_num-1} and {p_num})."
                                ),
                            })

                # Check period immediately after
                if (f_id, day_val, p_num + 1) in faculty_period_types:
                    if not faculty_period_types[(f_id, day_val, p_num + 1)]:  # was theory
                        pair_key = (f_id, day_val, p_num, p_num + 1)
                        if pair_key not in checked_adjacent_pairs:
                            checked_adjacent_pairs.add(pair_key)
                            clashes.append({
                                "type": "THEORY_LAB_ADJACENCY_VIOLATION",
                                "severity": "ERROR",
                                "faculty_id": f_id,
                                "day": day_val,
                                "period": p_num,
                                "message": (
                                    f"Theory/Lab adjacency restriction: Faculty '{f_name}' has a theory class "
                                    f"scheduled immediately after a practical lab session on {day_val} (Period {p_num} and {p_num+1})."
                                ),
                            })

        # 5. Check Institutional Duty Conflicts
        if institutional_duties:
            for duty in institutional_duties:
                if not duty.get("is_active", True):
                    continue
                d_fac = duty.get("faculty_id")
                d_role = duty.get("role_name", "Institutional Duty")
                for bp in duty.get("blocked_periods", []):
                    b_day = str(bp.get("day", "")).upper()
                    b_p = bp.get("period") or bp.get("slot_number")
                    if b_day and b_p:
                        # Check clash across faculty schedule
                        matching_duty_slots = [
                            s for (fac, d_enum, p_no), s_list in faculty_schedule.items()
                            if fac == d_fac and getattr(d_enum, "value", str(d_enum)).upper() == b_day and p_no == int(b_p)
                            for s in s_list
                        ]
                        if matching_duty_slots:
                            fac = faculty_map.get(d_fac)
                            f_name = fac.name if fac else d_fac
                            clashes.append({
                                "type": "INSTITUTIONAL_DUTY_CONFLICT",
                                "severity": "ERROR",
                                "faculty_id": d_fac,
                                "day": b_day,
                                "slot_number": int(b_p),
                                "message": f"Faculty '{f_name}' is scheduled during an institutional duty ({d_role}) on {b_day} Period {b_p}.",
                            })

        # 6. Check Faculty Workload Limits
        from app.services.workload_service import get_designation_max_hours
        for fac_id, total_h in faculty_hours.items():
            fac = faculty_map.get(fac_id)
            desig = getattr(fac, "designation", None)
            custom_max = getattr(fac, "max_weekly_hours", None)
            max_h = get_designation_max_hours(getattr(desig, "value", str(desig or "")), custom_max)
            duty_hours = sum(
                float(duty.get("duty_hours_per_week") or duty.get("hours", 0.0))
                for duty in (institutional_duties or [])
                if duty.get("is_active", True) and duty.get("faculty_id") == fac_id
            )
            allowed_hours = max(0.0, max_h - duty_hours)
            if total_h > allowed_hours:
                clashes.append({
                    "type": "FACULTY_OVERLOAD",
                    "severity": "ERROR",
                    "faculty_id": fac_id,
                    "total_hours": total_h,
                    "max_hours": allowed_hours,
                    "message": (
                        f"Faculty '{fac.name if fac else fac_id}' is assigned {total_h} hours, "
                        f"exceeding the available weekly workload limit ({allowed_hours:g}h)."
                    ),
                })

        # 6b. Check Daily Theory Lecture Limit (max 3 theory/lecture hours per faculty per day)
        for (fac_id, day_val), lec_hours in faculty_daily_lectures.items():
            if lec_hours > 3:
                fac = faculty_map.get(fac_id)
                clashes.append({
                    "type": "THEORY_DAILY_LIMIT_EXCEEDED",
                    "severity": "ERROR",
                    "faculty_id": fac_id,
                    "day": day_val,
                    "lecture_hours": lec_hours,
                    "max_daily_lectures": 3,
                    "message": (
                        f"Faculty '{fac.name if fac else fac_id}' has {lec_hours} theory lecture hours on {day_val}, "
                        "exceeding the maximum of 3 lecture hours per day."
                    ),
                })

        # 7. Check Dean-Locked Slots Preservation
        if institutional_locked_slots:
            flattened_locks = []
            for locked in institutional_locked_slots:
                p_slots = locked.get("period_slots")
                if p_slots and isinstance(p_slots, list):
                    for ps in p_slots:
                        item = dict(locked)
                        item["day"] = str(ps.get("day", "")).upper()
                        item["period"] = ps.get("period") or ps.get("slot_number")
                        flattened_locks.append(item)
                else:
                    item = dict(locked)
                    if item.get("day"):
                        item["day"] = str(item["day"]).upper()
                    flattened_locks.append(item)

            for locked in flattened_locks:
                l_day = str(locked.get("day") or "").upper()
                l_period = locked.get("slot_number") or locked.get("startPeriod") or locked.get("period")
                if l_period is not None:
                    try:
                        l_period = int(l_period)
                    except (ValueError, TypeError):
                        l_period = None

                if not l_day or l_period is None:
                    continue

                matching = [
                    s for s in slots
                    if (s.day.value if hasattr(s.day, "value") else str(s.day)).upper() == l_day
                    and s.slot_number == l_period
                ]
                if not matching:
                    lock_desc = locked.get("name") or locked.get("subject_name") or locked.get("subject_id") or "Institutional Slot"
                    clashes.append({
                        "type": "DEAN_LOCK_VIOLATION",
                        "severity": "ERROR",
                        "message": f"Dean-locked institutional slot '{lock_desc}' is missing on {l_day} Period {l_period}.",
                    })

        # 8. Check Non-Empty Working Days (Monday-Friday; Tuesday counts classes outside P6-P7)
        if required_non_empty_days:
            scheduled_days = set()
            for s in slots:
                s_day_u = (s.day.value if hasattr(s.day, "value") else str(s.day)).upper()
                if s_day_u == "TUESDAY":
                    s_dur = max(1, int(getattr(s, "duration_slots", 1) or 1))
                    occ_ps = [int(s.slot_number) + st for st in range(s_dur)]
                    if any(op not in (6, 7) for op in occ_ps):
                        scheduled_days.add(s_day_u)
                else:
                    scheduled_days.add(s_day_u)
            for req_day in required_non_empty_days:
                norm_req_day = str(req_day).upper()
                if norm_req_day not in scheduled_days:
                    clashes.append({
                        "type": "EMPTY_WORKING_DAY",
                        "severity": "ERROR",
                        "day": norm_req_day,
                        "message": (
                            f"Working day {norm_req_day} has zero scheduled classes. "
                            "Every applicable working day from Monday to Friday must contain at least one placement."
                        ),
                    })

        error_count = sum(1 for c in clashes if c.get("severity") == "ERROR")
        warning_count = sum(1 for c in clashes if c.get("severity") == "WARNING")
        is_valid = error_count == 0

        if is_valid:
            messages.append("Schedule passed all conflict and facility validation rules without errors.")
        else:
            messages.append(f"Validation failed with {error_count} hard conflict errors and {warning_count} warnings.")

        return TimetableValidationResponse(
            is_valid=is_valid,
            error_count=error_count,
            warning_count=warning_count,
            clashes=clashes,
            messages=messages,
        )


schedule_validator = ScheduleValidationEngine()
