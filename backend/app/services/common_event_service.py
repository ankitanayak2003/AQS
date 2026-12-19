"""
Institution-Wide Common Events & Subject Classification Service for AQS.

Provides:
1. Metadata-driven classification for NSS, Placement/TPO, Laboratory, Theory, and Tutorial courses
   based strictly on verified subject schemas (not naive string assumptions on regular AEC/HSMC theory).
2. Shared institution-wide coordination for common events (such as 2-consecutive-period NSS
   and TPO Placement blocks) across participating departments and sections without duplicating events
   or allowing cross-department coordinator overwrites.
"""

import os
import re
import logging
from collections import defaultdict
from typing import Dict, Any, List, Optional, Tuple, Set
from ortools.sat.python import cp_model

from app.models.entities import (
    DayOfWeek,
    Subject,
    FacultyProfile,
    Room,
    Lab,
    TimetableSlot,
)
from app.services.workload_service import determine_semester_type
from app.services.validator import schedule_validator

logger = logging.getLogger("aqs.common_events")

_NSS_WORD_RE = re.compile(r"\b(nss|national\s+service\s+scheme)\b", re.IGNORECASE)
_NSS_CODE_RE = re.compile(r"^(?:[0-9]{2})?(?:hu|hs|nc|ae)?nc(?:391|410)|nss", re.IGNORECASE)
_PLACEMENT_WORD_RE = re.compile(
    r"\b(placement|placement\s*&\s*soft\s*skills|campus\s+recruitment|tpo\s+training|career\s+readiness|aptitude\s+training)\b",
    re.IGNORECASE,
)


def classify_subject_priority_role(subject: Any) -> str:
    """
    Classifies a subject into its scheduling priority tier:
    - 'NSS': Priority 2 (Institution-wide 2 consecutive periods)
    - 'PLACEMENT': Priority 2 (Placement & TPO training activities)
    - 'LAB': Priority 1 (Practical laboratories / PCCL / IPCC lab component)
    - 'THEORY': Priority 3 (Lecture sessions)
    - 'TUTORIAL': Priority 4 (Tutorial sessions)
    """
    if isinstance(subject, dict):
        sub_id = str(subject.get("id") or "")
        code = str(subject.get("code") or subject.get("course_code") or "")
        name = str(subject.get("course_name") or subject.get("title") or "")
        ctype = str(subject.get("course_type") or "")
        evt_cat = str(subject.get("event_category") or "").strip().upper()
        is_lab = bool(subject.get("is_lab"))
        prac_h = subject.get("practical_hours") or 0
        lec_h = subject.get("lecture_hours")
        tut_h = subject.get("tutorial_hours") or 0
    else:
        sub_id = str(getattr(subject, "id", "") or "")
        code = str(getattr(subject, "code", None) or getattr(subject, "course_code", "") or "")
        name = str(getattr(subject, "course_name", None) or getattr(subject, "title", "") or "")
        ctype = str(getattr(subject, "course_type", "") or "")
        evt_cat = str(getattr(subject, "event_category", "") or "").strip().upper()
        is_lab = bool(getattr(subject, "is_lab", False))
        prac_h = getattr(subject, "practical_hours", 0) or 0
        lec_h = getattr(subject, "lecture_hours", None)
        tut_h = getattr(subject, "tutorial_hours", 0) or 0

    if evt_cat == "NSS":
        return "NSS"
    if evt_cat == "PLACEMENT":
        return "PLACEMENT"

    # NSS identification via code (e.g. 25HUNC391 / 25HUNC410), ID, or explicit NSS name
    if (
        _NSS_WORD_RE.search(name)
        or (code and _NSS_CODE_RE.match(code.strip()))
        or "nss" in sub_id.lower()
    ):
        return "NSS"

    # Placement identification strictly avoiding regular AEC/PEC/HSMC courses
    if (
        _PLACEMENT_WORD_RE.search(name)
        or "placement" in sub_id.lower()
        or "tpo" in sub_id.lower()
    ):
        return "PLACEMENT"

    if is_lab or prac_h > 0 or ctype.upper() == "PCCL":
        return "LAB"
    if (lec_h is None or lec_h == 0) and tut_h > 0:
        return "TUTORIAL"
    return "THEORY"


def _normalize_day(val: Any) -> str:
    raw = val.value if hasattr(val, "value") else str(val or "")
    return raw.strip().upper()


def _normalize_section(val: Any) -> str:
    return str(val or "").replace("Section", "").strip().upper()


def normalize_common_events_from_sources(
    common_events: Optional[List[Dict[str, Any]]],
    institutional_assignments: Optional[List[Dict[str, Any]]],
) -> List[Dict[str, Any]]:
    """
    Merges dedicated 'commonInstitutionalEvents' documents with legacy 'institutionalAssignments'
    into a normalized common-event list. Explicit commonInstitutionalEvents take precedence.
    """
    merged: Dict[str, Dict[str, Any]] = {}

    for ev in common_events or []:
        if not ev or ev.get("is_active", True) is False:
            continue
        eid = ev.get("id") or f"cev_{len(merged)}"
        day_str = _normalize_day(ev.get("day"))
        start_p = int(ev.get("start_period") or 1)
        dur = int(ev.get("duration_periods") or (2 if str(ev.get("event_type", "")).upper() == "NSS" else 1))
        evt_type = str(ev.get("event_type") or "NSS").upper()
        if evt_type == "NSS" and dur < 2:
            dur = 2
        merged[eid] = {
            **ev,
            "id": eid,
            "event_type": evt_type,
            "day": day_str,
            "start_period": start_p,
            "duration_periods": dur,
            "source": ev.get("source", "common_institutional_event"),
        }

    # Backward-compatible ingest of legacy institutionalAssignments for NSS/Placement/Common
    for inst in institutional_assignments or []:
        if not inst or not inst.get("is_active", True):
            continue
        sub_name = str(inst.get("subject_name") or "")
        sub_id = str(inst.get("subject_id") or "")
        evt_type = "COMMON_ACTIVITY"
        if _NSS_WORD_RE.search(sub_name) or "nss" in sub_id.lower():
            evt_type = "NSS"
        elif _PLACEMENT_WORD_RE.search(sub_name) or "placement" in sub_id.lower() or "tpo" in sub_id.lower():
            evt_type = "PLACEMENT"
        else:
            # Skip non-common assignments unless explicitly marked
            continue

        p_slots = inst.get("period_slots") or []
        if not p_slots:
            continue
        sorted_slots = sorted(
            [
                (
                    _normalize_day(ps.get("day")),
                    int(ps.get("period") or ps.get("slot_number") or 1),
                )
                for ps in p_slots
                if ps.get("day") and (ps.get("period") or ps.get("slot_number"))
            ],
            key=lambda x: (x[0], x[1]),
        )
        if not sorted_slots:
            continue

        day_str = sorted_slots[0][0]
        periods = [p for d, p in sorted_slots if d == day_str]
        start_p = min(periods)
        dur = len(periods)
        if evt_type == "NSS" and dur != 2:
            dur = 2

        eid = inst.get("id") or f"inst_{evt_type.lower()}"
        if eid in merged:
            continue
        sem_val = inst.get("semester")
        sem_type = determine_semester_type(sem_val).value if sem_val else "ODD"
        dept_val = inst.get("department_id")
        sec_val = _normalize_section(inst.get("section"))
        merged[eid] = {
            "id": eid,
            "academic_year": inst.get("academic_year", "2026-2027"),
            "semester_type": sem_type,
            "semesters": [int(sem_val)] if sem_val else [],
            "department_ids": [dept_val] if dept_val else [],
            "sections": [sec_val] if sec_val else [],
            "event_type": evt_type,
            "subject_id": sub_id or f"sub_{evt_type.lower()}",
            "subject_code": inst.get("subject_code") or ("NSS" if evt_type == "NSS" else "TPO"),
            "subject_name": sub_name or evt_type,
            "day": day_str,
            "start_period": start_p,
            "duration_periods": dur,
            "faculty_id": inst.get("faculty_id"),
            "faculty_name": inst.get("faculty_name"),
            "co_faculty_ids": inst.get("co_faculty_ids") or [],
            "room_id": inst.get("room_id"),
            "room_name": inst.get("room_name"),
            "is_active": True,
            "source": "institutional_assignment",
        }

    return list(merged.values())


def extract_common_events_for_scope(
    common_events: List[Dict[str, Any]],
    academic_year: str,
    semester: int,
    department_id: Optional[str],
    section: str,
    days: List[str],
    periods: List[int],
    lunch_period: int,
) -> Dict[str, Any]:
    """
    Filters shared common events applicable to the target generation scope and validates
    consistency (consecutive 2-period NSS requirement, lunch avoidance, shared instructor masks,
    and inter-event window overlaps).
    """
    target_sem_type = determine_semester_type(semester).value
    clean_sec = _normalize_section(section)
    matched: List[Dict[str, Any]] = []
    errors: List[str] = []
    occupied_section_windows: Dict[Tuple[str, int], Dict[str, Any]] = {}
    external_faculty_busy: Dict[Tuple[str, str, int], bool] = {}
    external_rooms_busy: Dict[Tuple[str, str, int], bool] = {}

    for ev in common_events:
        if ev.get("academic_year") and ev["academic_year"] != academic_year:
            continue
        if ev.get("semester_type") and str(ev["semester_type"]).upper() != target_sem_type:
            continue

        sems = ev.get("semesters") or []
        if sems and semester not in sems:
            continue

        depts = ev.get("department_ids") or []
        dept_matches = True
        if depts:
            if department_id is None:
                dept_matches = any(
                    str(d).lower() in ("dept_basic_science", "basic_science", "firstyear", "none")
                    for d in depts
                )
            else:
                dept_matches = department_id in depts

        secs = [_normalize_section(s) for s in (ev.get("sections") or []) if s]
        sec_matches = (not secs) or (clean_sec in secs)

        day_str = _normalize_day(ev.get("day"))
        evt_type = str(ev.get("event_type") or "COMMON_ACTIVITY").upper()
        if evt_type == "NSS":
            # Institutional rule: Common NSS must occupy periods 6 and 7.
            start_p = 6
            dur = 2
            ev = {**ev, "start_period": 6, "duration_periods": 2}
        else:
            start_p = int(ev.get("start_period") or 1)
            dur = int(ev.get("duration_periods") or 1)

        fac_ids: List[str] = []
        if ev.get("faculty_id"):
            fac_ids.append(ev["faculty_id"])
        for cf in ev.get("co_faculty_ids") or []:
            if cf and cf not in fac_ids:
                fac_ids.append(cf)
        room_id = ev.get("room_id")

        if dept_matches and sec_matches:
            # Validate consecutive periods & lunch safety for participating section
            if evt_type == "NSS" and dur != 2:
                errors.append(
                    f"Common NSS event '{ev.get('subject_name')}' must occupy exactly 2 consecutive periods (configured {dur})."
                )
                continue
            if day_str not in days:
                errors.append(
                    f"Common event '{ev.get('subject_name')}' day '{day_str}' is outside configured working days {days}."
                )
                continue
            between_4_5_lunch = (len(periods) == 7 and 5 in periods and lunch_period == 5)
            for offset in range(dur):
                occ_p = start_p + offset
                if occ_p not in periods or (not between_4_5_lunch and occ_p == lunch_period) or (
                    between_4_5_lunch and dur > 1 and start_p <= 4 and (start_p + dur - 1) >= 5
                ):
                    errors.append(
                        f"Common event '{ev.get('subject_name')}' on {day_str} covers invalid/lunch period {occ_p}."
                    )
                    break
                if (day_str, occ_p) in occupied_section_windows:
                    other = occupied_section_windows[(day_str, occ_p)]
                    # Same shared event ID does not duplicate
                    if other.get("id") != ev.get("id"):
                        errors.append(
                            f"Common event '{ev.get('subject_name')}' overlaps with '{other.get('subject_name')}' on {day_str} Period {occ_p}."
                        )
                        break
                occupied_section_windows[(day_str, occ_p)] = ev
            else:
                matched.append(ev)
        else:
            # Non-participating sections/departments STILL must not clash with shared instructor or room!
            for offset in range(dur):
                occ_p = start_p + offset
                for fid in fac_ids:
                    external_faculty_busy[(fid, day_str, occ_p)] = True
                if room_id:
                    external_rooms_busy[(room_id, day_str, occ_p)] = True

    return {
        "matched_events": matched,
        "errors": errors,
        "external_faculty_busy": external_faculty_busy,
        "external_rooms_busy": external_rooms_busy,
    }


def coordinate_common_event_window(
    existing_slots: List[Dict[str, Any]],
    existing_common_events: List[Dict[str, Any]],
    days: List[str],
    periods_per_day: int,
    lunch_period: int,
    duration_periods: int,
    faculty_ids: List[str],
    room_id: Optional[str] = None,
    prefer_late_periods: bool = True,
) -> Optional[Dict[str, Any]]:
    """
    Uses CP-SAT to select a conflict-free institutional time window (e.g. 2 consecutive periods
    for shared NSS) avoiding existing timetable slots, lunch breaks, and instructor/venue conflicts.
    """
    cp = cp_model.CpModel()
    valid_periods = [p for p in range(1, periods_per_day + 1) if p != lunch_period]

    busy_slots: Set[Tuple[str, int]] = set()
    for s in existing_slots:
        d_val = _normalize_day(s.get("day"))
        p_val = s.get("period") or s.get("slot_number")
        dur = int(s.get("duration") or s.get("duration_slots") or 1)
        if not d_val or not p_val:
            continue
        s_fac = s.get("faculty_id")
        s_co = s.get("co_faculty_ids") or []
        s_room = s.get("room_id")
        fac_conflict = any(fid and (fid == s_fac or fid in s_co) for fid in faculty_ids)
        room_conflict = bool(room_id and s_room == room_id)
        if fac_conflict or room_conflict or not faculty_ids:
            for step in range(dur):
                busy_slots.add((d_val, int(p_val) + step))

    for ev in existing_common_events:
        if ev.get("is_active", True) is False:
            continue
        d_val = _normalize_day(ev.get("day"))
        sp = int(ev.get("start_period") or 1)
        dur = int(ev.get("duration_periods") or 1)
        for step in range(dur):
            busy_slots.add((d_val, sp + step))

    candidates: Dict[Tuple[str, int], Any] = {}
    obj_terms = []
    for d in days:
        for p in valid_periods:
            window = [p + step for step in range(duration_periods)]
            if any(wp not in valid_periods or wp == lunch_period for wp in window):
                continue
            if any((d, wp) in busy_slots for wp in window):
                continue
            var = cp.NewBoolVar(f"win_{d}_{p}")
            candidates[(d, p)] = var
            score = (p * 10) if prefer_late_periods else ((periods_per_day - p) * 10)
            obj_terms.append(score * var)

    if not candidates:
        return None

    cp.Add(sum(candidates.values()) == 1)
    cp.Maximize(sum(obj_terms))

    solver = cp_model.CpSolver()
    solver.parameters.max_time_in_seconds = 5.0
    status = solver.Solve(cp)
    if status not in (cp_model.OPTIMAL, cp_model.FEASIBLE):
        return None

    for (d, p), var in candidates.items():
        if solver.Value(var) == 1:
            return {"day": d, "start_period": p, "duration_periods": duration_periods}
    return None


def _slot_period(slot: Dict[str, Any]) -> int:
    return int(slot.get("slot_number") or slot.get("period") or 1)


def _slot_faculty_team(slot: Dict[str, Any]) -> List[str]:
    team: List[str] = []
    if slot.get("faculty_id"):
        team.append(slot["faculty_id"])
    for cf in slot.get("co_faculty_ids") or []:
        if cf and cf not in team:
            team.append(cf)
    return team


def _slot_venue_id(slot: Dict[str, Any]) -> Optional[str]:
    return slot.get("lab_id") if (slot.get("is_lab") or slot.get("lab_id")) else slot.get("room_id")


def _partition_timetable_slots(
    tt_meta: Dict[str, Any],
    tt_slots: List[Dict[str, Any]],
    event: Dict[str, Any],
    old_day: str,
    old_periods: Set[int],
    target_day: str,
    target_periods: Set[int],
) -> Dict[str, Any]:
    """
    Separates a participating timetable's slots into:
    - moved_nss_slots: existing slots belonging to the relocated NSS event
    - displaced_units: atomic 1- or 2-period units intersecting target_periods (must move)
    - fixed_anchors: remaining unaffected slots staying pinned at their existing positions
    """
    event_id = str(event.get("id") or "")
    evt_sub_id = str(event.get("subject_id") or "")
    moved_nss_slots: List[Dict[str, Any]] = []
    regular_slots: List[Dict[str, Any]] = []

    for sl in tt_slots:
        s_day = _normalize_day(sl.get("day"))
        s_p = _slot_period(sl)
        s_sub = str(sl.get("subject_id") or "")
        s_type = str(sl.get("session_type") or "").upper()
        s_evt = str(sl.get("common_event_id") or "")

        is_moved_nss = (
            (event_id and s_evt == event_id)
            or (evt_sub_id and s_sub == evt_sub_id and s_day == old_day and s_p in old_periods)
            or (s_type == "NSS" and s_day == old_day and s_p in old_periods)
        )
        if is_moved_nss:
            moved_nss_slots.append(sl)
        else:
            regular_slots.append(sl)

    # Group multi-period practical blocks atomically
    grouped_map: Dict[str, List[Dict[str, Any]]] = defaultdict(list)
    singles: List[Dict[str, Any]] = []
    for sl in sorted(regular_slots, key=lambda x: (_normalize_day(x.get("day")), _slot_period(x), str(x.get("id") or ""))):
        psid = sl.get("practical_session_id")
        if psid:
            grouped_map[f"ps:{psid}"].append(sl)
        else:
            singles.append(sl)

    # Fallback consecutive pairing for lab slots missing practical_session_id
    used_single_ids: Set[str] = set()
    lab_singles = [sl for sl in singles if sl.get("is_lab") or sl.get("is_practical")]
    for idx, sl1 in enumerate(lab_singles):
        sid1 = str(sl1.get("id") or f"idx_{idx}")
        if sid1 in used_single_ids:
            continue
        d1, p1 = _normalize_day(sl1.get("day")), _slot_period(sl1)
        partner = None
        for idx2 in range(idx + 1, len(lab_singles)):
            sl2 = lab_singles[idx2]
            sid2 = str(sl2.get("id") or f"idx_{idx2}")
            if sid2 in used_single_ids:
                continue
            if (
                _normalize_day(sl2.get("day")) == d1
                and _slot_period(sl2) == p1 + 1
                and sl2.get("subject_id") == sl1.get("subject_id")
                and sl2.get("batch") == sl1.get("batch")
                and sl2.get("faculty_id") == sl1.get("faculty_id")
                and sl2.get("lab_id") == sl1.get("lab_id")
            ):
                partner = sl2
                used_single_ids.add(sid1)
                used_single_ids.add(sid2)
                grouped_map[f"pair:{sid1}"].extend([sl1, sl2])
                break
        if partner is None:
            used_single_ids.add(sid1)
            grouped_map[f"single:{sid1}"].append(sl1)

    for sl in singles:
        if not (sl.get("is_lab") or sl.get("is_practical")):
            sid = str(sl.get("id") or id(sl))
            grouped_map[f"single:{sid}"].append(sl)

    displaced_units: List[Dict[str, Any]] = []
    fixed_anchors: List[Dict[str, Any]] = []

    tt_id = tt_meta["id"]
    for grp_key, grp_slots in grouped_map.items():
        grp_sorted = sorted(grp_slots, key=_slot_period)
        day_str = _normalize_day(grp_sorted[0].get("day"))
        periods_occupied = [_slot_period(s) for s in grp_sorted]
        overlaps_target = (day_str == target_day) and any(p in target_periods for p in periods_occupied)

        if overlaps_target:
            base = grp_sorted[0]
            dur = len(grp_sorted)
            u_id = f"disp_{tt_id}_{len(displaced_units) + 1}_{base.get('subject_id', 'sub')}"
            displaced_units.append({
                "unit_id": u_id,
                "timetable_id": tt_id,
                "department_id": tt_meta.get("department_id"),
                "section": tt_meta.get("section"),
                "subject_id": base.get("subject_id"),
                "subject_code": base.get("subject_code"),
                "subject_name": base.get("subject_name"),
                "faculty_id": base.get("faculty_id"),
                "co_faculty_ids": list(base.get("co_faculty_ids") or []),
                "faculty_name": base.get("faculty_name"),
                "is_lab": bool(base.get("is_lab") or base.get("is_practical") or str(base.get("session_type") or "").upper() == "LAB"),
                "is_tutorial": bool(base.get("is_tutorial") or str(base.get("session_type") or "").upper() == "TUTORIAL"),
                "session_type": base.get("session_type") or ("LAB" if base.get("is_lab") else "THEORY"),
                "batch": base.get("batch"),
                "batch_id": base.get("batch_id"),
                "batch_student_count": base.get("batch_student_count") or (30 if base.get("batch") else 60),
                "duration": dur,
                "orig_day": day_str,
                "orig_start_period": min(periods_occupied),
                "orig_venue_id": _slot_venue_id(base),
                "orig_slot_ids": [s["id"] for s in grp_sorted if s.get("id")],
                "orig_slots": grp_sorted,
            })
        else:
            fixed_anchors.extend(grp_sorted)

    # Link displaced parallel batch labs that shared original start period so they stay paired
    lab_by_start: Dict[Tuple[str, int], List[Dict[str, Any]]] = defaultdict(list)
    for du in displaced_units:
        if du["is_lab"] and du.get("batch"):
            lab_by_start[(du["orig_day"], du["orig_start_period"])].append(du)
    for (_, _), pair_list in lab_by_start.items():
        if len(pair_list) == 2:
            pair_list[0]["paired_with"] = pair_list[1]["unit_id"]

    return {
        "moved_nss_slots": moved_nss_slots,
        "displaced_units": displaced_units,
        "fixed_anchors": fixed_anchors,
    }


def relocate_nss_with_exchange(
    event: Dict[str, Any],
    target_day: str,
    target_start_period: int,
    participating_timetables: List[Dict[str, Any]],
    slots_by_timetable: Dict[str, List[Dict[str, Any]]],
    non_participating_slots: List[Dict[str, Any]],
    other_common_events: List[Dict[str, Any]],
    rooms: List[Dict[str, Any]],
    labs: List[Dict[str, Any]],
    subjects_map: Dict[str, Dict[str, Any]],
    faculty_map: Dict[str, Dict[str, Any]],
    days: List[str],
    periods_per_day: int = 7,
    lunch_period: int = 5,
    max_solve_time_seconds: float = 15.0,
) -> Dict[str, Any]:
    """
    Moves a 2-consecutive-period shared NSS event from its existing window (old_day, old_start..+1)
    to (target_day, target_start..+1) across all participating sections simultaneously using
    unified CP-SAT optimization with automatic slot exchange:
    - Releases old NSS periods and prioritizes placing displaced target-window subjects there.
    - Respects global faculty, room, lab, batch, adjacency, and same-subject-per-day constraints.
    - Prevents middle free periods across updated section schedules.
    - Validates weekly hours & conflict-free completeness before returning the commit plan.
    """
    target_day = _normalize_day(target_day)
    old_day = _normalize_day(event.get("day"))
    old_start = int(event.get("start_period") or 1)
    dur = int(event.get("duration_periods") or 2)
    valid_periods = sorted([p for p in range(1, periods_per_day + 1) if p != lunch_period])

    if dur != 2:
        return {
            "status": "INFEASIBLE",
            "reason": f"NSS event '{event.get('id')}' has duration {dur}; NSS must occupy strictly 2 consecutive periods.",
            "affected_sections": [],
            "affected_subjects": [],
        }
    if target_day not in days:
        return {
            "status": "INFEASIBLE",
            "reason": f"Target day '{target_day}' is outside configured academic working days {days}.",
            "affected_sections": [],
            "affected_subjects": [],
        }
    target_pair = [target_start_period, target_start_period + 1]
    if any(p not in valid_periods or p == lunch_period for p in target_pair):
        return {
            "status": "INFEASIBLE",
            "reason": f"Target NSS periods {target_pair} cross lunch break (Period {lunch_period}) or exceed periods_per_day ({periods_per_day}).",
            "affected_sections": [],
            "affected_subjects": [],
        }
    if old_day == target_day and old_start == target_start_period:
        return {
            "status": "NO_OP",
            "reason": f"NSS is already scheduled on {target_day} Periods {target_pair[0]}-{target_pair[1]}.",
            "exchanges": [],
            "deletes_by_tt": {},
            "creates_by_tt": {},
            "participating_timetable_ids": [t["id"] for t in participating_timetables],
        }
    if not participating_timetables:
        return {
            "status": "INFEASIBLE",
            "reason": "No participating section timetables found for NSS relocation scope.",
            "affected_sections": [],
            "affected_subjects": [],
        }

    # Check if any participating timetable is already PUBLISHED
    published_tts = [t["id"] for t in participating_timetables if str(t.get("status", "")).upper() == "PUBLISHED"]
    if published_tts:
        return {
            "status": "INFEASIBLE",
            "reason": f"Cannot relocate NSS on PUBLISHED timetables without unpublishing first: {published_tts}",
            "affected_sections": published_tts,
            "affected_subjects": [],
        }

    old_periods_set = {old_start, old_start + 1}
    target_periods_set = set(target_pair)

    evt_faculty_team: List[str] = []
    if event.get("faculty_id"):
        evt_faculty_team.append(event["faculty_id"])
    for cf in event.get("co_faculty_ids") or []:
        if cf and cf not in evt_faculty_team:
            evt_faculty_team.append(cf)
    evt_room_id: Optional[str] = event.get("room_id")

    # Build global external busy masks from non-participating timetables & other common events
    ext_faculty_busy: Set[Tuple[str, str, int]] = set()
    ext_venue_busy: Set[Tuple[str, str, int]] = set()
    for s in non_participating_slots:
        s_day = _normalize_day(s.get("day"))
        s_p = _slot_period(s)
        for fid in _slot_faculty_team(s):
            ext_faculty_busy.add((fid, s_day, s_p))
        vid = _slot_venue_id(s)
        if vid:
            ext_venue_busy.add((vid, s_day, s_p))

    for cev in other_common_events:
        if not cev or cev.get("is_active", True) is False or cev.get("id") == event.get("id"):
            continue
        c_day = _normalize_day(cev.get("day"))
        c_sp = int(cev.get("start_period") or 1)
        c_dur = int(cev.get("duration_periods") or 1)
        c_facs = ([cev["faculty_id"]] if cev.get("faculty_id") else []) + list(cev.get("co_faculty_ids") or [])
        c_room = cev.get("room_id")
        for step in range(c_dur):
            for fid in c_facs:
                ext_faculty_busy.add((fid, c_day, c_sp + step))
            if c_room:
                ext_venue_busy.add((c_room, c_day, c_sp + step))

    # Pre-validate NSS shared instructor & venue at proposed target window against external schedules
    for tp in target_pair:
        for fid in evt_faculty_team:
            if (fid, target_day, tp) in ext_faculty_busy:
                return {
                    "status": "INFEASIBLE",
                    "reason": f"NSS instructor '{fid}' is already scheduled in a non-participating section on {target_day} Period {tp}.",
                    "affected_sections": [t["id"] for t in participating_timetables],
                    "affected_subjects": [event.get("subject_name") or "NSS"],
                }
        if evt_room_id and (evt_room_id, target_day, tp) in ext_venue_busy:
            return {
                "status": "INFEASIBLE",
                "reason": f"Shared NSS venue '{evt_room_id}' is occupied on {target_day} Period {tp}.",
                "affected_sections": [t["id"] for t in participating_timetables],
                "affected_subjects": [event.get("subject_name") or "NSS"],
            }

    # Partition each participating timetable cleanly
    partitions: Dict[str, Dict[str, Any]] = {}
    all_displaced: List[Dict[str, Any]] = []
    all_fixed_anchors: List[Dict[str, Any]] = []
    before_hours_by_tt: Dict[str, Dict[str, int]] = {}

    for tt in participating_timetables:
        tt_id = tt["id"]
        tt_slots = slots_by_timetable.get(tt_id, [])
        part = _partition_timetable_slots(
            tt_meta=tt,
            tt_slots=tt_slots,
            event=event,
            old_day=old_day,
            old_periods=old_periods_set,
            target_day=target_day,
            target_periods=target_periods_set,
        )
        partitions[tt_id] = part
        all_displaced.extend(part["displaced_units"])
        all_fixed_anchors.extend(part["fixed_anchors"])

        # Track non-NSS subject hour counts before relocation (by (subject_id, batch))
        hr_counts: Dict[str, int] = defaultdict(int)
        for sl in tt_slots:
            if sl in part["moved_nss_slots"]:
                continue
            key = f"{sl.get('subject_id')}::{sl.get('batch') or 'WHOLE'}"
            hr_counts[key] += 1
        before_hours_by_tt[tt_id] = dict(hr_counts)

    # Check kept fixed anchors against NSS shared faculty/venue conflicts at target window
    # (Note: no anchor in participating sections lies in target_pair, so external clash only.)
    active_rooms = [r for r in rooms if r.get("is_active", True) and r.get("is_available", True)]
    active_labs = [l for l in labs if l.get("is_active", True) and l.get("is_available", True)]
    room_by_id = {r["id"]: r for r in active_rooms if r.get("id")}
    lab_by_id = {l["id"]: l for l in active_labs if l.get("id")}

    # If all participating sections were completely free at target window -> no displaced units needed!
    cp = cp_model.CpModel()
    Y: Dict[Tuple[str, str, int], Any] = {}
    X: Dict[Tuple[str, str, int, str], Any] = {}
    objective_terms: List[Any] = []

    for du in all_displaced:
        u_id = du["unit_id"]
        tt_id = du["timetable_id"]
        tt_dept = du.get("department_id")
        dur = du["duration"]
        orig_v = du.get("orig_venue_id")

        if du["is_lab"]:
            b_size = int(du.get("batch_student_count") or 30)
            cand_venues = [l["id"] for l in active_labs if int(l.get("capacity") or 30) >= b_size]
            if orig_v and orig_v in lab_by_id and int(lab_by_id[orig_v].get("capacity") or 30) >= b_size and orig_v not in cand_venues:
                cand_venues.insert(0, orig_v)
        else:
            cand_venues = []
            if orig_v and (orig_v in room_by_id or orig_v.startswith("classroom_")):
                cand_venues.append(orig_v)
            for r in active_rooms:
                rid = r["id"]
                if rid == orig_v:
                    continue
                if r.get("department_id") == tt_dept or tt_dept in (r.get("shared_departments") or []) or not r.get("department_id"):
                    cand_venues.append(rid)
            if not cand_venues and orig_v:
                cand_venues = [orig_v]

        if not cand_venues:
            return {
                "status": "INFEASIBLE",
                "reason": (
                    f"No valid facility (capacity >= {du.get('batch_student_count')}) available to relocate "
                    f"'{du.get('subject_name') or du.get('subject_id')}' in timetable '{tt_id}'."
                ),
                "affected_sections": [tt_id],
                "affected_subjects": [du.get("subject_name") or du.get("subject_id")],
            }

        du["candidate_venues"] = cand_venues
        for d in days:
            for p in valid_periods:
                window = [p + step for step in range(dur)]
                if any(wp not in valid_periods or wp == lunch_period for wp in window):
                    continue
                # Displaced units cannot occupy the new target NSS window
                if d == target_day and any(wp in target_periods_set for wp in window):
                    continue
                y_var = cp.NewBoolVar(f"Y_{u_id}_{d}_{p}")
                Y[(u_id, d, p)] = y_var
                for vid in cand_venues:
                    X[(u_id, d, p, vid)] = cp.NewBoolVar(f"X_{u_id}_{d}_{p}_{vid}")
                cp.Add(y_var == sum(X[(u_id, d, p, vid)] for vid in cand_venues))

                # Priority 1 objective: exchange directly into released NSS window
                if d == old_day and all(wp in old_periods_set for wp in window):
                    objective_terms.append(200 * y_var)
                elif d == old_day and any(wp in old_periods_set for wp in window):
                    objective_terms.append(100 * y_var)

                # Priority 2: keep original room/lab when feasible
                if orig_v and (u_id, d, p, orig_v) in X:
                    objective_terms.append(25 * X[(u_id, d, p, orig_v)])

                # Late period preference for tutorials
                if du["is_tutorial"]:
                    objective_terms.append((3 * p) * y_var)

        u_y_vars = [Y[(u_id, d, p)] for (uu, d, p) in Y if uu == u_id]
        if not u_y_vars:
            return {
                "status": "INFEASIBLE",
                "reason": (
                    f"No valid target slot window exists to relocate '{du.get('subject_name') or du.get('subject_id')}' "
                    f"in timetable '{tt_id}'."
                ),
                "affected_sections": [tt_id],
                "affected_subjects": [du.get("subject_name") or du.get("subject_id")],
            }
        cp.Add(sum(u_y_vars) == 1)

    # Maintain parallel pairing for displaced lab batches
    for du in all_displaced:
        pid = du.get("paired_with")
        if pid:
            u_id = du["unit_id"]
            for d in days:
                for p in valid_periods:
                    if (u_id, d, p) in Y and (pid, d, p) in Y:
                        cp.Add(Y[(u_id, d, p)] == Y[(pid, d, p)])

    # Section-period occupancy, clashes, VTU daily spacing, and Middle Free Period prevention
    for tt in participating_timetables:
        tt_id = tt["id"]
        part = partitions[tt_id]
        anchors = part["fixed_anchors"]
        tt_disp = part["displaced_units"]

        anchor_lookup: Dict[Tuple[str, int], List[Dict[str, Any]]] = defaultdict(list)
        for an in anchors:
            anchor_lookup[(_normalize_day(an.get("day")), _slot_period(an))].append(an)

        # VTU at most 1 theory / tutorial of the same subject per day per section
        disp_sub_ids = {du["subject_id"] for du in tt_disp if not du["is_lab"]}
        for sub_id in disp_sub_ids:
            for d in days:
                anchor_th = sum(
                    1 for an in anchors
                    if _normalize_day(an.get("day")) == d
                    and an.get("subject_id") == sub_id
                    and not (an.get("is_lab") or an.get("is_practical"))
                    and not (an.get("is_tutorial") or str(an.get("session_type") or "").upper() == "TUTORIAL")
                )
                disp_th_vars = [
                    Y[(du["unit_id"], d, p)]
                    for du in tt_disp
                    if du["subject_id"] == sub_id and not du["is_lab"] and not du["is_tutorial"]
                    for p in valid_periods if (du["unit_id"], d, p) in Y
                ]
                if disp_th_vars:
                    if anchor_th >= 1:
                        cp.Add(sum(disp_th_vars) == 0)
                    else:
                        cp.Add(sum(disp_th_vars) <= 1)

                anchor_tut = sum(
                    1 for an in anchors
                    if _normalize_day(an.get("day")) == d
                    and an.get("subject_id") == sub_id
                    and (an.get("is_tutorial") or str(an.get("session_type") or "").upper() == "TUTORIAL")
                )
                disp_tut_vars = [
                    Y[(du["unit_id"], d, p)]
                    for du in tt_disp
                    if du["subject_id"] == sub_id and du["is_tutorial"]
                    for p in valid_periods if (du["unit_id"], d, p) in Y
                ]
                if disp_tut_vars:
                    if anchor_tut >= 1:
                        cp.Add(sum(disp_tut_vars) == 0)
                    else:
                        cp.Add(sum(disp_tut_vars) <= 1)

        # Section occupancy & No Middle Free Periods
        sec_occ: Dict[Tuple[str, int], Any] = {}
        for d in days:
            prefix_vars: List[Any] = []
            suffix_vars: List[Any] = [None] * len(valid_periods)
            for p in valid_periods:
                anch_here = anchor_lookup[(d, p)]
                is_pinned_nss = (d == target_day and p in target_periods_set)
                anch_whole = any(not a.get("batch") for a in anch_here) or is_pinned_nss
                anch_batches = {a.get("batch") for a in anch_here if a.get("batch")}

                wc_vars, b1_vars, b2_vars = [], [], []
                for du in tt_disp:
                    u_id, dur, batch = du["unit_id"], du["duration"], du.get("batch")
                    covering = [
                        Y[(u_id, d, p - st)]
                        for st in range(dur)
                        if (p - st) in valid_periods and (u_id, d, p - st) in Y
                    ]
                    if not covering:
                        continue
                    if batch is None:
                        wc_vars.extend(covering)
                    elif batch == "B1":
                        b1_vars.extend(covering)
                    elif batch == "B2":
                        b2_vars.extend(covering)

                if anch_whole:
                    for v in wc_vars + b1_vars + b2_vars:
                        cp.Add(v == 0)
                else:
                    if wc_vars:
                        if anch_batches:
                            for v in wc_vars:
                                cp.Add(v == 0)
                        else:
                            cp.Add(sum(wc_vars) <= 1)
                            for wc in wc_vars:
                                for b1 in b1_vars:
                                    cp.Add(wc + b1 <= 1)
                                for b2 in b2_vars:
                                    cp.Add(wc + b2 <= 1)
                    if b1_vars:
                        cp.Add(sum(b1_vars) == 0 if "B1" in anch_batches else sum(b1_vars) <= 1)
                    if b2_vars:
                        cp.Add(sum(b2_vars) == 0 if "B2" in anch_batches else sum(b2_vars) <= 1)

                occ = cp.NewBoolVar(f"rel_occ_{tt_id}_{d}_{p}")
                if anch_here or is_pinned_nss:
                    cp.Add(occ == 1)
                else:
                    all_cov = wc_vars + b1_vars + b2_vars
                    if not all_cov:
                        cp.Add(occ == 0)
                    else:
                        for cv in all_cov:
                            cp.Add(occ >= cv)
                        cp.Add(occ <= sum(all_cov))
                sec_occ[(d, p)] = occ

            n_p = len(valid_periods)
            for idx, p in enumerate(valid_periods):
                occ = sec_occ[(d, p)]
                pref = cp.NewBoolVar(f"rel_pref_{tt_id}_{d}_{p}")
                if idx == 0:
                    cp.Add(pref == occ)
                else:
                    cp.Add(pref >= occ)
                    cp.Add(pref >= prefix_vars[idx - 1])
                    cp.Add(pref <= occ + prefix_vars[idx - 1])
                prefix_vars.append(pref)

            for idx in range(n_p - 1, -1, -1):
                p = valid_periods[idx]
                occ = sec_occ[(d, p)]
                suf = cp.NewBoolVar(f"rel_suf_{tt_id}_{d}_{p}")
                if idx == n_p - 1:
                    cp.Add(suf == occ)
                else:
                    cp.Add(suf >= occ)
                    cp.Add(suf >= suffix_vars[idx + 1])
                    cp.Add(suf <= occ + suffix_vars[idx + 1])
                suffix_vars[idx] = suf

            for idx, p in enumerate(valid_periods):
                occ = sec_occ[(d, p)]
                is_int_gap = cp.NewBoolVar(f"rel_igap_{tt_id}_{d}_{p}")
                cp.Add(prefix_vars[idx] + suffix_vars[idx] - occ - 1 <= is_int_gap)
                objective_terms.append(-90 * is_int_gap)
                objective_terms.append(2 * (1 - suffix_vars[idx]))

    # Global Faculty Clash Prevention (across all anchors + displaced + external + new NSS)
    anchor_fac_busy: Set[Tuple[str, str, int]] = set()
    anchor_fac_is_lab: Dict[Tuple[str, str, int], bool] = {}
    anchor_venue_busy: Set[Tuple[str, str, int]] = set()
    for an in all_fixed_anchors:
        a_day = _normalize_day(an.get("day"))
        a_p = _slot_period(an)
        a_is_lab = bool(an.get("is_lab") or an.get("is_practical"))
        for fid in _slot_faculty_team(an):
            anchor_fac_busy.add((fid, a_day, a_p))
            anchor_fac_is_lab[(fid, a_day, a_p)] = a_is_lab
        vid = _slot_venue_id(an)
        if vid:
            anchor_venue_busy.add((vid, a_day, a_p))

    nss_fac_busy: Set[Tuple[str, str, int]] = {(fid, target_day, tp) for fid in evt_faculty_team for tp in target_pair}
    nss_venue_busy: Set[Tuple[str, str, int]] = {(evt_room_id, target_day, tp) for tp in target_pair} if evt_room_id else set()

    disp_faculty_ids: Set[str] = set()
    for du in all_displaced:
        if du.get("faculty_id"):
            disp_faculty_ids.add(du["faculty_id"])
        for cf in du.get("co_faculty_ids") or []:
            if cf:
                disp_faculty_ids.add(cf)

    for f_id in disp_faculty_ids:
        fac_dus = [
            du for du in all_displaced
            if f_id == du.get("faculty_id") or f_id in (du.get("co_faculty_ids") or [])
        ]
        for d in days:
            for p in valid_periods:
                act_vars = [
                    Y[(du["unit_id"], d, p - st)]
                    for du in fac_dus
                    for st in range(du["duration"])
                    if (p - st) in valid_periods and (du["unit_id"], d, p - st) in Y
                ]
                if not act_vars:
                    continue
                if (
                    (f_id, d, p) in ext_faculty_busy
                    or (f_id, d, p) in anchor_fac_busy
                    or (f_id, d, p) in nss_fac_busy
                ):
                    cp.Add(sum(act_vars) == 0)
                else:
                    cp.Add(sum(act_vars) <= 1)

            # Hard Theory/Lab adjacency between displaced units and anchors/displaced units
            for p in valid_periods:
                disp_labs = [
                    Y[(du["unit_id"], d, p)]
                    for du in fac_dus
                    if du["is_lab"] and (du["unit_id"], d, p) in Y
                ]
                if disp_labs:
                    for adj_p in (p - 1, p + 2):
                        if adj_p in valid_periods and adj_p != lunch_period:
                            if (f_id, d, adj_p) in anchor_fac_busy and not anchor_fac_is_lab.get((f_id, d, adj_p), False):
                                cp.Add(sum(disp_labs) == 0)
                            else:
                                adj_th = [
                                    Y[(du["unit_id"], d, adj_p)]
                                    for du in fac_dus
                                    if not du["is_lab"] and (du["unit_id"], d, adj_p) in Y
                                ]
                                if adj_th:
                                    cp.Add(sum(disp_labs) + sum(adj_th) <= 1)

                # Also check displaced theory adjacent to fixed anchor lab
                disp_th = [
                    Y[(du["unit_id"], d, p)]
                    for du in fac_dus
                    if not du["is_lab"] and (du["unit_id"], d, p) in Y
                ]
                if disp_th:
                    for adj_p in (p - 1, p + 1):
                        if adj_p in valid_periods and adj_p != lunch_period:
                            if (f_id, d, adj_p) in anchor_fac_busy and anchor_fac_is_lab.get((f_id, d, adj_p), False):
                                cp.Add(sum(disp_th) == 0)

    # Global Venue Clash Prevention (Rooms & Labs)
    all_disp_venues = {v for (_, _, _, v) in X.keys()}
    for v_id in all_disp_venues:
        for d in days:
            for p in valid_periods:
                v_vars = [
                    X[(du["unit_id"], d, p - st, v_id)]
                    for du in all_displaced
                    for st in range(du["duration"])
                    if (p - st) in valid_periods and (du["unit_id"], d, p - st, v_id) in X
                ]
                if not v_vars:
                    continue
                if (
                    (v_id, d, p) in ext_venue_busy
                    or (v_id, d, p) in anchor_venue_busy
                    or (v_id, d, p) in nss_venue_busy
                ):
                    cp.Add(sum(v_vars) == 0)
                else:
                    cp.Add(sum(v_vars) <= 1)

    if objective_terms:
        cp.Maximize(sum(objective_terms))

    solver = cp_model.CpSolver()
    solver.parameters.max_time_in_seconds = max_solve_time_seconds
    solver.parameters.num_workers = min(4, max(1, os.cpu_count() or 2))
    status = solver.Solve(cp)
    status_name = solver.StatusName(status)

    if status not in (cp_model.OPTIMAL, cp_model.FEASIBLE):
        affected_secs = sorted({du["timetable_id"] for du in all_displaced})
        affected_subs = sorted({str(du.get("subject_name") or du.get("subject_id")) for du in all_displaced})
        return {
            "status": status_name,
            "reason": (
                f"CP-SAT relocation solver returned {status_name}: unable to reschedule all displaced sessions "
                f"without violating faculty, venue, batch, or daily spacing constraints."
            ),
            "affected_sections": affected_secs,
            "affected_subjects": affected_subs,
        }

    # Build atomic changesets & validate complete resulting timetables
    event_id = str(event.get("id") or "cev_nss")
    deletes_by_tt: Dict[str, List[str]] = defaultdict(list)
    creates_by_tt: Dict[str, List[Dict[str, Any]]] = defaultdict(list)
    exchanges: List[Dict[str, Any]] = []
    proposed_slots_by_tt: Dict[str, List[Dict[str, Any]]] = {}

    for tt in participating_timetables:
        tt_id = tt["id"]
        part = partitions[tt_id]
        for old_sl in part["moved_nss_slots"]:
            if old_sl.get("id"):
                deletes_by_tt[tt_id].append(old_sl["id"])

        new_nss_sess_id = f"nss_{event_id}_{target_day.lower()}_{target_pair[0]}"
        new_nss_slots_for_tt: List[Dict[str, Any]] = []
        for idx_p, np in enumerate(target_pair):
            start_h = 8 + np
            end_h = 9 + np
            nss_doc = {
                "id": f"slot_{tt_id}_{target_day.lower()}_{np}_nss_{idx_p + 1}",
                "timetable_id": tt_id,
                "day": target_day,
                "slot_number": np,
                "period": np,
                "start_time": f"{start_h:02d}:00",
                "end_time": f"{end_h:02d}:00",
                "subject_id": event.get("subject_id") or "sub_nss",
                "subject_code": event.get("subject_code") or "NSS",
                "subject_name": event.get("subject_name") or "National Service Scheme",
                "faculty_id": event.get("faculty_id"),
                "faculty_name": event.get("faculty_name"),
                "co_faculty_ids": list(event.get("co_faculty_ids") or []),
                "room_id": evt_room_id,
                "lab_id": None,
                "department_id": tt.get("department_id"),
                "section": tt.get("section"),
                "is_lab": False,
                "is_practical": False,
                "is_tutorial": False,
                "session_type": "NSS",
                "is_common_event": True,
                "common_event_id": event_id,
                "practical_session_id": new_nss_sess_id,
                "duration_slots": 1,
                "session_duration_slots": 2,
                "allocation_status": "SCHEDULED",
                "allocation_notes": f"Institution-wide NSS relocated from {old_day} {sorted(old_periods_set)} to {target_day} {target_pair}",
            }
            creates_by_tt[tt_id].append(nss_doc)
            new_nss_slots_for_tt.append(nss_doc)

        relocated_for_tt: List[Dict[str, Any]] = []
        for du in part["displaced_units"]:
            u_id = du["unit_id"]
            chosen_d, chosen_p = None, None
            for (uu, d, p), y_var in Y.items():
                if uu == u_id and solver.Value(y_var) == 1:
                    chosen_d, chosen_p = d, p
                    break
            chosen_v = du.get("orig_venue_id")
            for vid in du.get("candidate_venues", []):
                if (u_id, chosen_d, chosen_p, vid) in X and solver.Value(X[(u_id, chosen_d, chosen_p, vid)]) == 1:
                    chosen_v = vid
                    break

            for osid in du.get("orig_slot_ids", []):
                if osid not in deletes_by_tt[tt_id]:
                    deletes_by_tt[tt_id].append(osid)

            orig_slots = du["orig_slots"]
            new_sess_id = f"reloc_{u_id}_{chosen_d.lower()}_{chosen_p}" if du["duration"] > 1 else None
            moved_periods: List[int] = []
            for offset in range(du["duration"]):
                sp = chosen_p + offset
                moved_periods.append(sp)
                template = dict(orig_slots[offset] if offset < len(orig_slots) else orig_slots[0])
                start_h = 8 + sp
                end_h = 9 + sp
                template["id"] = f"slot_{tt_id}_{chosen_d.lower()}_{sp}_{du['unit_id']}_{offset + 1}"
                template["timetable_id"] = tt_id
                template["day"] = chosen_d
                template["slot_number"] = sp
                template["period"] = sp
                template["start_time"] = f"{start_h:02d}:00"
                template["end_time"] = f"{end_h:02d}:00"
                if du["is_lab"]:
                    template["lab_id"] = chosen_v
                    template["room_id"] = None
                    if chosen_v in lab_by_id:
                        template["room_name"] = lab_by_id[chosen_v].get("name")
                        template["is_external_lab"] = bool(lab_by_id[chosen_v].get("is_external", False))
                else:
                    template["room_id"] = chosen_v
                    template["lab_id"] = None
                    if chosen_v in room_by_id:
                        template["room_name"] = room_by_id[chosen_v].get("name")
                if new_sess_id:
                    template["practical_session_id"] = new_sess_id
                template["allocation_notes"] = (
                    f"Auto-exchanged from {du['orig_day']} P{du['orig_start_period']} on NSS relocation"
                )
                creates_by_tt[tt_id].append(template)
                relocated_for_tt.append(template)

            exchanged_into_released = (
                chosen_d == old_day
                and all(mp in old_periods_set for mp in moved_periods)
            )
            exchanges.append({
                "timetable_id": tt_id,
                "department_id": tt.get("department_id"),
                "section": tt.get("section"),
                "subject_id": du.get("subject_id"),
                "subject_name": du.get("subject_name"),
                "faculty_id": du.get("faculty_id"),
                "co_faculty_ids": du.get("co_faculty_ids") or [],
                "batch": du.get("batch"),
                "from_day": du["orig_day"],
                "from_periods": [du["orig_start_period"] + i for i in range(du["duration"])],
                "to_day": chosen_d,
                "to_periods": moved_periods,
                "venue_id": chosen_v,
                "exchanged_into_released_nss_slot": exchanged_into_released,
            })

        proposed_slots_by_tt[tt_id] = list(part["fixed_anchors"]) + relocated_for_tt + new_nss_slots_for_tt

    # Strict post-relocation validation (weekly hour parity + ScheduleValidationEngine)
    subs_models = {sid: Subject(**sdoc) for sid, sdoc in subjects_map.items()}
    fac_models = {fid: FacultyProfile(**fdoc) for fid, fdoc in faculty_map.items()}
    room_models = {rid: Room(**rdoc) for rid, rdoc in room_by_id.items()}
    lab_models = {lid: Lab(**ldoc) for lid, ldoc in lab_by_id.items()}

    # External non-participating slots as TimetableSlot models (excluding shared NSS faculty self-check)
    ext_models: List[TimetableSlot] = []
    for s in non_participating_slots:
        try:
            ext_models.append(TimetableSlot(**s))
        except Exception:
            pass

    for tt in participating_timetables:
        tt_id = tt["id"]
        prop_slots = proposed_slots_by_tt[tt_id]
        after_hours: Dict[str, int] = defaultdict(int)
        nss_here: List[int] = []
        for sl in prop_slots:
            is_new_nss = (
                sl.get("common_event_id") == event_id
                or (str(sl.get("session_type") or "").upper() == "NSS" and _normalize_day(sl.get("day")) == target_day and _slot_period(sl) in target_periods_set)
            )
            if is_new_nss:
                nss_here.append(_slot_period(sl))
            else:
                key = f"{sl.get('subject_id')}::{sl.get('batch') or 'WHOLE'}"
                after_hours[key] += 1

        if dict(after_hours) != before_hours_by_tt[tt_id]:
            return {
                "status": "INFEASIBLE",
                "reason": (
                    f"Subject weekly-hour invariant mismatch detected in '{tt_id}': "
                    f"before={before_hours_by_tt[tt_id]}, after={dict(after_hours)}"
                ),
                "affected_sections": [tt_id],
                "affected_subjects": [],
            }
        if sorted(nss_here) != sorted(target_pair):
            return {
                "status": "INFEASIBLE",
                "reason": f"NSS block verification failed in '{tt_id}': expected {target_pair}, got {sorted(nss_here)}.",
                "affected_sections": [tt_id],
                "affected_subjects": [event.get("subject_name") or "NSS"],
            }

        slot_models_here = [TimetableSlot(**s) for s in prop_slots]
        val_res = schedule_validator.validate_slots(
            slots=slot_models_here,
            subjects_map=subs_models,
            faculty_map=fac_models,
            rooms_map=room_models,
            labs_map=lab_models,
            external_department_slots=ext_models,
            lunch_period=lunch_period,
        )
        if not val_res.is_valid:
            return {
                "status": "INFEASIBLE",
                "reason": f"Schedule validation rejected relocated timetable '{tt_id}': {val_res.messages}",
                "affected_sections": [tt_id],
                "affected_subjects": [c.get("type") for c in val_res.clashes],
                "clashes": val_res.clashes,
            }

    return {
        "status": status_name,
        "event_id": event_id,
        "from_window": {"day": old_day, "start_period": old_start, "duration_periods": 2},
        "to_window": {"day": target_day, "start_period": target_start_period, "duration_periods": 2},
        "participating_timetable_ids": [t["id"] for t in participating_timetables],
        "exchanges": exchanges,
        "deletes_by_tt": dict(deletes_by_tt),
        "creates_by_tt": dict(creates_by_tt),
        "proposed_slots_count": sum(len(v) for v in proposed_slots_by_tt.values()),
        "validation_passed": True,
    }
