"""
Google OR-Tools CP-SAT Centralized Timetable Scheduling Engine for AQS.

Architecture & Scheduling Priorities:
- Priority 1: Laboratory subjects (all required lab subjects, 2-period consecutive blocks,
              B1/B2 rotations, strict capacity verification, 1/2/3-faculty practical teams)
- Priority 2: Common institution-wide NSS (2 consecutive periods) and Placement sessions
- Priority 3: Theory lecture subjects in remaining feasible slots with compact daily scheduling
- Priority 4: Tutorials pushed toward end of day when feasible, avoiding internal idle gaps

Optimizations:
- Prunes model variables strictly to relevant eligible faculty (eliminating O(|F_inst|) bloat)
- Pre-solves Priority 1+2 (Labs & Common Events) for fast fail & CP-SAT AddHint warm-starting
- Computes true section/day prefix-suffix internal gap detection ("no middle free periods")
- Emits detailed factual faculty assignment explanations & rejected-candidate reasons
"""

import functools
import logging
import os
import re
import threading
import time
from typing import List, Dict, Any, Optional, Tuple, Set
from ortools.sat.python import cp_model
from app.core.facility_groups import get_physical_facility_key

from app.models.entities import (
    Subject,
    FacultyProfile,
    Room,
    Lab,
    TimetableSlot,
    DayOfWeek,
    FacultySubjectPreference,
)
from app.schemas.entities import TimetableGenerationRequest, TimetableGenerationResponse
from app.services.workload_service import (
    get_designation_max_hours,
    get_designation_min_target_hours,
    get_designation_soft_target_range,
    compute_effective_session_workload,
)
from app.services.validator import schedule_validator
from app.services.common_event_service import (
    classify_subject_priority_role,
    extract_common_events_for_scope,
)

logger = logging.getLogger("aqs.solver")

BASIC_SCIENCE_DEPT_IDS = {
    "dept_physics", "dept_chemistry", "dept_math", "dept_mathematics",
    "dept_humanities", "dept_basic_science", "dept_firstyear",
}


def _add_unique_at_most_one(
    model: cp_model.CpModel,
    variables: List[Any],
    seen_signatures: Set[Tuple[int, ...]],
) -> None:
    signature = tuple(sorted(variable.Index() for variable in variables))
    if signature in seen_signatures:
        return
    seen_signatures.add(signature)
    model.Add(sum(variables) <= 1)


_SLUG_RE = re.compile(r"[^a-zA-Z0-9]+")


@functools.lru_cache(maxsize=4096)
def slug_name(text: str) -> str:
    """Helper for URL/ID safe slugs."""
    return _SLUG_RE.sub("_", str(text).lower()).strip("_")


def resolve_working_days(
    working_days_count: Optional[int] = None,
    explicit_days: Optional[List[Any]] = None,
) -> List[DayOfWeek]:
    """
    Resolves active working days for timetable generation.
    Defaults to Monday-Friday (5 days) unless configured to 6 or 7 days.
    """
    if explicit_days:
        resolved = []
        for d in explicit_days:
            if isinstance(d, DayOfWeek):
                resolved.append(d)
            elif isinstance(d, str):
                try:
                    resolved.append(DayOfWeek(d.upper()))
                except ValueError:
                    try:
                        resolved.append(DayOfWeek[d.upper()])
                    except KeyError:
                        pass
        if resolved:
            return resolved

    if working_days_count == 6:
        return [
            DayOfWeek.MONDAY,
            DayOfWeek.TUESDAY,
            DayOfWeek.WEDNESDAY,
            DayOfWeek.THURSDAY,
            DayOfWeek.FRIDAY,
            DayOfWeek.SATURDAY,
        ]
    if working_days_count is not None and working_days_count >= 7:
        return [
            DayOfWeek.MONDAY,
            DayOfWeek.TUESDAY,
            DayOfWeek.WEDNESDAY,
            DayOfWeek.THURSDAY,
            DayOfWeek.FRIDAY,
            DayOfWeek.SATURDAY,
            DayOfWeek.SUNDAY,
        ]
    return [
        DayOfWeek.MONDAY,
        DayOfWeek.TUESDAY,
        DayOfWeek.WEDNESDAY,
        DayOfWeek.THURSDAY,
        DayOfWeek.FRIDAY,
    ]


class TimetableSolverEngine:
    """Centralized CP-SAT scheduling engine for VTU timetables."""

    def __init__(self):
        self.days_enum = [
            DayOfWeek.MONDAY,
            DayOfWeek.TUESDAY,
            DayOfWeek.WEDNESDAY,
            DayOfWeek.THURSDAY,
            DayOfWeek.FRIDAY,
        ]

    @staticmethod
    def _build_candidate_pool_and_eligibility(
        subject: Subject,
        allotted_fac_ids: List[str],
        effective_faculty_profiles: Dict[str, FacultyProfile],
        faculty_subject_rank: Dict[Tuple[str, str], int],
        faculty_available_capacity: Dict[str, int],
        request_department_id: Optional[str],
        subject_role: str,
        max_fallback_tail: Optional[int] = None,
    ) -> Tuple[List[str], List[Dict[str, Any]]]:
        """
        Evaluates eligible candidate faculty for a subject using strict eligibility rules:
        - Pre-allotted faculty & valid ranked preference faculty
        - Owning/receiving department or Basic Science / Humanities scope match
        - Excludes inactive, placeholder, or non-teaching accounts (admin, dean, student)
        - Never falls back to unrelated engineering departments
        Returns (ordered_candidate_ids, initial_rejected_records).
        """
        candidates: Set[str] = set()
        rejected: List[Dict[str, Any]] = []
        sub_dept = getattr(subject, "department_id", None)
        sub_code = str(getattr(subject, "code", None) or getattr(subject, "course_code", "") or "").strip().lower()
        sub_name = str(getattr(subject, "course_name", None) or getattr(subject, "title", "") or "").strip().lower()
        sub_event_cat = str(getattr(subject, "event_category", None) or "").strip().upper()
        sub_course_type = str(getattr(subject, "course_type", None) or "").strip().upper()

        is_cross_dept_special = (
            subject_role == "PLACEMENT"
            or bool(getattr(subject, "is_open_elective", False) or getattr(subject, "is_placement", False))
            or sub_event_cat in ("PLACEMENT", "OPEN_ELECTIVE")
            or sub_course_type in ("OEC", "POEC", "OE", "OPEN_ELECTIVE", "PLACEMENT")
            or (not sub_code and sub_name == "placement")
        )
        is_service_or_bs = (
            sub_dept in BASIC_SCIENCE_DEPT_IDS
            or request_department_id is None
            or subject_role == "NSS"
        )

        # Normalize specialization tokens for soft ranking boost
        def has_specialization_match(prof: FacultyProfile) -> bool:
            specs = getattr(prof, "specializations", None) or []
            for sp in specs:
                tok = str(sp).strip().lower()
                if tok and ((sub_code and tok in sub_code) or (sub_name and tok in sub_name)):
                    return True
            return False

        # Track explicitly allotted or ranked faculty first
        priority_known = set(allotted_fac_ids)
        for (f_id, s_id) in faculty_subject_rank.keys():
            if s_id == subject.id:
                priority_known.add(f_id)

        for missing_id in sorted(priority_known - effective_faculty_profiles.keys()):
            rejected.append({
                "faculty_id": missing_id,
                "reason": "Referenced faculty record is missing and cannot be assigned.",
            })

        for f_id, prof in effective_faculty_profiles.items():
            f_role = str(getattr(prof, "role", "") or "").lower()
            if f_role in ("admin", "dean", "student", "student_viewer"):
                if f_id in priority_known:
                    rejected.append({
                        "faculty_id": f_id,
                        "faculty_name": prof.name,
                        "reason": f"Ineligible institutional role '{f_role}'",
                    })
                continue

            if not getattr(prof, "is_active", True) or getattr(prof, "is_placeholder", False):
                if f_id in priority_known:
                    rejected.append({
                        "faculty_id": f_id,
                        "faculty_name": prof.name,
                        "reason": "Faculty profile is inactive or placeholder",
                    })
                continue

            p_dept = getattr(prof, "department_id", None)
            in_scope = False
            if f_id in allotted_fac_ids:
                in_scope = True
            elif is_cross_dept_special:
                in_scope = True
            elif (f_id, subject.id) in faculty_subject_rank:
                if (
                    is_service_or_bs
                    or (sub_dept and p_dept == sub_dept)
                    or (request_department_id and p_dept == request_department_id)
                ):
                    in_scope = True
                else:
                    rejected.append({
                        "faculty_id": f_id,
                        "faculty_name": prof.name,
                        "reason": f"Preference submitted from non-eligible department '{p_dept}'",
                    })
                    continue
            elif is_service_or_bs:
                if p_dept in BASIC_SCIENCE_DEPT_IDS or (request_department_id and p_dept == request_department_id):
                    in_scope = True
            else:
                if (sub_dept and p_dept == sub_dept) or (request_department_id and p_dept == request_department_id):
                    in_scope = True

            if not in_scope:
                continue

            # Exclude faculty with 0 available capacity from candidate variables cleanly (with reason)
            if faculty_available_capacity.get(f_id, 16) <= 0:
                rejected.append({
                    "faculty_id": f_id,
                    "faculty_name": prof.name,
                    "reason": "Maximum weekly workload capacity already exhausted (0h remaining)",
                })
                continue

            candidates.add(f_id)

        def sort_key(cid: str) -> Tuple[int, int, int, int, str]:
            pref_rank = faculty_subject_rank.get((cid, subject.id), 999)
            is_allotted = 0 if cid in allotted_fac_ids else 1
            spec_match = 0 if cid in effective_faculty_profiles and has_specialization_match(effective_faculty_profiles[cid]) else 1
            rem_cap = -int(faculty_available_capacity.get(cid, 16))
            return (pref_rank, is_allotted, spec_match, rem_cap, cid)

        ordered = sorted(candidates, key=sort_key)
        if max_fallback_tail is not None and len(ordered) > max_fallback_tail:
            # Always keep all allotted, ranked preference, and specialization-matched candidates
            retained: List[str] = []
            tail: List[str] = []
            for cid in ordered:
                is_priority = (
                    cid in allotted_fac_ids
                    or (cid, subject.id) in faculty_subject_rank
                    or (cid in effective_faculty_profiles and has_specialization_match(effective_faculty_profiles[cid]))
                )
                if is_priority:
                    retained.append(cid)
                else:
                    tail.append(cid)
            ordered = retained + tail[:max_fallback_tail]

        return ordered, rejected

    @staticmethod
    def _decompose_scheduling_units(
        request: TimetableGenerationRequest,
        subjects: List[Subject],
        allotments: List[Dict[str, Any]],
        available_labs: List[Lab],
        effective_faculty_profiles: Dict[str, FacultyProfile],
        faculty_subject_rank: Dict[Tuple[str, str], int],
        faculty_available_capacity: Dict[str, int],
        matched_common_events: List[Dict[str, Any]],
        timetable_id: str,
        max_fallback_tail: Optional[int] = None,
        fixed_theory_counts: Optional[Dict[str, int]] = None,
        fixed_tutorial_counts: Optional[Dict[str, int]] = None,
        fixed_lab_batches: Optional[Set[Tuple[str, Optional[str]]]] = None,
        has_nss_locked: bool = False,
    ) -> Tuple[List[Dict[str, Any]], Optional[TimetableGenerationResponse], Dict[str, List[Dict[str, Any]]], List[str]]:
        """
        Decomposes input subjects and matched common events into prioritized scheduling units:
        Priority 1: LAB (supports ALL >=1 lab subjects cleanly, including 3+ labs with 2 batches)
        Priority 2: NSS / PLACEMENT (shared fixed windows or 2-period consecutive NSS blocks)
        Priority 3: THEORY lectures
        Priority 4: TUTORIAL sessions
        Returns (units, infeasibility_response_or_None, eligibility_rejections_map, notes).
        """
        scheduling_units: List[Dict[str, Any]] = []
        eligibility_rejections: Dict[str, List[Dict[str, Any]]] = {}
        engine_notes: List[str] = []

        def get_allotted_info(sub_id: str) -> Tuple[List[str], List[str], Optional[int]]:
            lead_and_co: List[str] = []
            co_only: List[str] = []
            req_count: Optional[int] = None
            for alt in allotments:
                if alt.get("subject_id") != sub_id:
                    continue
                if alt.get("required_faculty_count"):
                    req_count = max(req_count or 1, int(alt["required_faculty_count"]))
                f1 = alt.get("faculty_id")
                if f1 and f1 not in lead_and_co:
                    lead_and_co.append(f1)
                for cf in alt.get("co_faculty_ids") or []:
                    if cf:
                        if cf not in lead_and_co:
                            lead_and_co.append(cf)
                        if cf not in co_only:
                            co_only.append(cf)
            return lead_and_co, co_only, req_count

        # Track subjects already covered by institution-wide synchronized Common Events
        covered_common_sub_ids: Set[str] = set()
        has_nss_common = False
        for ev in matched_common_events:
            if ev.get("subject_id"):
                covered_common_sub_ids.add(ev["subject_id"])
            if ev.get("event_type") == "NSS":
                has_nss_common = True

        lab_subjects: List[Subject] = []
        nss_placement_subjects: List[Subject] = []
        theory_subjects: List[Subject] = []
        tutorial_subjects: List[Subject] = []

        def _is_caed_subject(sub: Subject) -> bool:
            code_u = str(
                getattr(sub, "course_code", "")
                or getattr(sub, "code", "")
                or getattr(sub, "subject_code", "")
                or ""
            ).strip().upper()
            if code_u.startswith("25MECC13") or "MECC13" in code_u or bool(re.search(r"\bCAED\b", code_u)):
                return True
            name_u = str(getattr(sub, "course_name", "") or "").strip().upper()
            return "COMPUTER AIDED ENGINEERING DRAWING" in name_u or bool(re.search(r"\bCAED\b", name_u))

        for sub in subjects:
            role = classify_subject_priority_role(sub)
            if role == "NSS":
                if sub.id in covered_common_sub_ids or has_nss_common or has_nss_locked:
                    continue
                nss_placement_subjects.append(sub)
            elif role == "PLACEMENT":
                if sub.id in covered_common_sub_ids:
                    continue
                nss_placement_subjects.append(sub)
            else:
                if sub.is_lab or (sub.practical_hours and sub.practical_hours > 0) or str(sub.course_type or "").upper() == "PCCL":
                    lab_subjects.append(sub)
                if (sub.lecture_hours and sub.lecture_hours > 0) or (
                    not sub.is_lab and str(sub.course_type or "").upper() != "PCCL" and sub.weekly_hours and sub.weekly_hours > 0
                ):
                    theory_subjects.append(sub)
                if (getattr(sub, "tutorial_hours", 0) or 0) > 0:
                    tutorial_subjects.append(sub)

        student_count = request.student_count or 60
        min_lab_cap = min((l.capacity for l in available_labs), default=0) if available_labs else 0

        # Determine batching for lab subjects: split into batches when student_count > min_lab_cap
        # (or when subject explicitly sets requires_batch_split / lab_batch_count > 1).
        any_explicit_split = any(
            getattr(s, "requires_batch_split", False) or (getattr(s, "lab_batch_count", 1) or 1) > 1
            for s in lab_subjects
        )
        if request.batch_count <= 1:
            num_batches = 1
        elif available_labs and (student_count > min_lab_cap or any_explicit_split):
            num_batches = request.batch_count
        else:
            num_batches = 1
        batch_size = max(1, student_count // max(1, num_batches))

        def _derive_lab_team_size(unit_stud_count: int, explicit_req: Optional[int], sub_req: Optional[int], co_list: List[str]) -> int:
            co_min = 1 + len(co_list) if co_list else 1
            if explicit_req and explicit_req > 0:
                return max(int(explicit_req), co_min)
            if sub_req and sub_req > 0:
                return max(int(sub_req), co_min)
            if co_list:
                return co_min
            if unit_stud_count >= 60:
                return max(3, co_min)
            if unit_stud_count >= 30:
                return max(2, co_min)
            return co_min

        def _resolve_lab_duration(sub: Subject) -> int:
            return 2

        # -------------------------------------------------------------
        # Priority 1: Laboratory Units
        # -------------------------------------------------------------
        def make_lab_unit(
            uid: str,
            sub: Subject,
            cands: List[str],
            allotted_facs: List[str],
            co_facs: List[str],
            req_team: int,
            batch_label: Optional[str],
            sess_group: str,
            paired_with: Optional[str] = None,
        ) -> Optional[TimetableGenerationResponse]:
            if (sub.id, batch_label) in (fixed_lab_batches or set()) or (sub.id, None) in (fixed_lab_batches or set()):
                return None
            scheduling_units.append({
                "id": uid,
                "subject": sub,
                "candidate_faculty": cands,
                "allotted_faculty_ids": allotted_facs,
                "pre_co_faculty_ids": co_facs,
                "required_faculty_count": req_team,
                "is_lab": True,
                "is_tutorial": False,
                "priority_tier": 1,
                "unit_kind": "LAB",
                "batch": batch_label,
                "required_batch_count": num_batches,
                "duration": _resolve_lab_duration(sub),
                "student_count": batch_size if batch_label else student_count,
                "session_group": sess_group,
                "paired_with": paired_with,
            })
            return None

        two_period_labs = [s for s in lab_subjects if _resolve_lab_duration(s) == 2]
        other_duration_labs = [s for s in lab_subjects if _resolve_lab_duration(s) != 2]

        if num_batches == 2 and len(two_period_labs) >= 2:
            # Pair 2-period lab subjects in chunks of 2 for concurrent B1/B2 parallel rotation;
            # any odd trailing 2-period lab gets independent B1 and B2 blocks.
            pair_count = len(two_period_labs) // 2
            for p_idx in range(pair_count):
                lab_a = two_period_labs[2 * p_idx]
                lab_b = two_period_labs[2 * p_idx + 1]

                allotted_a, co_a, req_a = get_allotted_info(lab_a.id)
                allotted_b, co_b, req_b = get_allotted_info(lab_b.id)
                team_a = _derive_lab_team_size(batch_size, req_a, getattr(lab_a, "required_faculty_count", None), co_a)
                team_b = _derive_lab_team_size(batch_size, req_b, getattr(lab_b, "required_faculty_count", None), co_b)

                cands_a, rej_a = TimetableSolverEngine._build_candidate_pool_and_eligibility(
                    lab_a, allotted_a, effective_faculty_profiles, faculty_subject_rank,
                    faculty_available_capacity, request.department_id, "LAB",
                    max_fallback_tail=max_fallback_tail,
                )
                cands_b, rej_b = TimetableSolverEngine._build_candidate_pool_and_eligibility(
                    lab_b, allotted_b, effective_faculty_profiles, faculty_subject_rank,
                    faculty_available_capacity, request.department_id, "LAB",
                    max_fallback_tail=max_fallback_tail,
                )
                eligibility_rejections[lab_a.id] = rej_a
                eligibility_rejections[lab_b.id] = rej_b

                blk1 = f"parallel_lab_pair{p_idx + 1}_s1"
                blk2 = f"parallel_lab_pair{p_idx + 1}_s2"
                u_a_b1 = f"lab_{lab_a.id}_B1_p{p_idx + 1}_s1"
                u_b_b2 = f"lab_{lab_b.id}_B2_p{p_idx + 1}_s1"
                u_b_b1 = f"lab_{lab_b.id}_B1_p{p_idx + 1}_s2"
                u_a_b2 = f"lab_{lab_a.id}_B2_p{p_idx + 1}_s2"

                for args in [
                    (u_a_b1, lab_a, cands_a, allotted_a, co_a, team_a, "B1", blk1, u_b_b2),
                    (u_b_b2, lab_b, cands_b, allotted_b, co_b, team_b, "B2", blk1, u_a_b1),
                    (u_b_b1, lab_b, cands_b, allotted_b, co_b, team_b, "B1", blk2, u_a_b2),
                    (u_a_b2, lab_a, cands_a, allotted_a, co_a, team_a, "B2", blk2, u_b_b1),
                ]:
                    err = make_lab_unit(*args)
                    if err:
                        return [], err, eligibility_rejections, engine_notes

            # Odd trailing 2-period lab subject -> schedule both B1 and B2
            if len(two_period_labs) % 2 == 1:
                odd_lab = two_period_labs[-1]
                allotted_o, co_o, req_o = get_allotted_info(odd_lab.id)
                team_o = _derive_lab_team_size(batch_size, req_o, getattr(odd_lab, "required_faculty_count", None), co_o)
                cands_o, rej_o = TimetableSolverEngine._build_candidate_pool_and_eligibility(
                    odd_lab, allotted_o, effective_faculty_profiles, faculty_subject_rank,
                    faculty_available_capacity, request.department_id, "LAB",
                    max_fallback_tail=max_fallback_tail,
                )
                eligibility_rejections[odd_lab.id] = rej_o
                for b_idx in (1, 2):
                    err = make_lab_unit(
                        f"lab_{odd_lab.id}_B{b_idx}",
                        odd_lab,
                        cands_o,
                        allotted_o,
                        co_o,
                        team_o,
                        f"B{b_idx}",
                        f"lab_grp_{odd_lab.id}_B{b_idx}",
                        None,
                    )
                    if err:
                        return [], err, eligibility_rejections, engine_notes
        else:
            other_duration_labs = lab_subjects

        for sub in other_duration_labs:
            allotted_facs, co_facs, req_c = get_allotted_info(sub.id)
            unit_stud = batch_size if num_batches > 1 else student_count
            team_sz = _derive_lab_team_size(unit_stud, req_c, getattr(sub, "required_faculty_count", None), co_facs)
            cands, rej = TimetableSolverEngine._build_candidate_pool_and_eligibility(
                sub, allotted_facs, effective_faculty_profiles, faculty_subject_rank,
                faculty_available_capacity, request.department_id, "LAB",
                max_fallback_tail=max_fallback_tail,
            )
            eligibility_rejections[sub.id] = rej
            for b_idx in range(1, num_batches + 1):
                batch_label = f"B{b_idx}" if num_batches > 1 else None
                err = make_lab_unit(
                    f"lab_{sub.id}_{batch_label or 'ALL'}",
                    sub,
                    cands,
                    allotted_facs,
                    co_facs,
                    team_sz,
                    batch_label,
                    f"lab_grp_{sub.id}_{batch_label or 'ALL'}",
                    None,
                )
                if err:
                    return [], err, eligibility_rejections, engine_notes

        # -------------------------------------------------------------
        # Priority 2: Institution-Wide Common Events & Section NSS/Placement
        # -------------------------------------------------------------
        for ev in matched_common_events:
            ev_sub_id = ev.get("subject_id") or f"sub_common_{ev['id']}"
            ev_sub = Subject(
                id=ev_sub_id,
                code=ev.get("subject_code") or ev.get("event_type", "COMMON"),
                course_name=ev.get("subject_name") or ev.get("event_type", "Common Institutional Activity"),
                semester=request.semester,
                department_id=request.department_id,
                weekly_hours=ev["duration_periods"],
                lecture_hours=ev["duration_periods"],
                event_category=ev.get("event_type", "COMMON_ACTIVITY"),
            )
            ev_fac = ev.get("faculty_id")
            ev_co = [f for f in (ev.get("co_faculty_ids") or []) if f]
            cand_facs = [ev_fac] if ev_fac else []
            if not cand_facs and ev_co:
                cand_facs = [ev_co[0]]
                ev_co = ev_co[1:]
            scheduling_units.append({
                "id": f"common_{slug_name(ev['id'])}",
                "subject": ev_sub,
                "candidate_faculty": cand_facs,
                "allotted_faculty_ids": cand_facs,
                "pre_co_faculty_ids": ev_co,
                "required_faculty_count": 1 + len(ev_co) if cand_facs else 0,
                "is_lab": False,
                "is_tutorial": False,
                "is_common_event": True,
                "common_event_id": ev.get("id"),
                "common_event_type": ev.get("event_type", "NSS"),
                "fixed_day": ev["day"],
                "fixed_start_period": int(ev["start_period"]),
                "fixed_room_id": ev.get("room_id"),
                "fixed_room_name": ev.get("room_name"),
                "priority_tier": 2,
                "unit_kind": ev.get("event_type", "NSS"),
                "batch": None,
                "duration": int(ev["duration_periods"]),
                "student_count": student_count,
                "session_group": f"common_{ev['id']}",
            })

        for sub in nss_placement_subjects:
            role = classify_subject_priority_role(sub)
            allotted_facs, co_facs, req_c = get_allotted_info(sub.id)
            cands, rej = TimetableSolverEngine._build_candidate_pool_and_eligibility(
                sub, allotted_facs, effective_faculty_profiles, faculty_subject_rank,
                faculty_available_capacity, request.department_id, role,
                max_fallback_tail=max_fallback_tail,
            )
            eligibility_rejections[sub.id] = rej

            if role == "NSS":
                engine_notes.append(
                    f"NSS subject '{sub.course_name}' ({sub.id}) had no institution-wide shared event record; scheduled locally as a 2-period consecutive block."
                )
                scheduling_units.append({
                    "id": f"nss_{sub.id}_blk",
                    "subject": sub,
                    "candidate_faculty": cands,
                    "allotted_faculty_ids": allotted_facs,
                    "pre_co_faculty_ids": co_facs,
                    "required_faculty_count": max(req_c or 1, 1 + len(co_facs) if co_facs else 1),
                    "is_lab": False,
                    "is_tutorial": False,
                    "is_common_event": False,
                    "common_event_type": "NSS",
                    "priority_tier": 2,
                    "unit_kind": "NSS",
                    "batch": None,
                    "duration": 2,  # Strictly 2 consecutive periods
                    "student_count": student_count,
                    "session_group": f"nss_grp_{sub.id}",
                })
            else:
                pl_hours = sub.lecture_hours if sub.lecture_hours is not None else (sub.weekly_hours or 1)
                for idx in range(pl_hours):
                    scheduling_units.append({
                        "id": f"place_{sub.id}_{idx + 1}",
                        "subject": sub,
                        "candidate_faculty": cands,
                        "allotted_faculty_ids": allotted_facs,
                        "pre_co_faculty_ids": [],
                        "required_faculty_count": 1,
                        "is_lab": False,
                        "is_tutorial": False,
                        "is_common_event": False,
                        "common_event_type": "PLACEMENT",
                        "priority_tier": 2,
                        "unit_kind": "PLACEMENT",
                        "batch": None,
                        "duration": 1,
                        "student_count": student_count,
                        "session_group": f"place_grp_{sub.id}",
                    })

        # -------------------------------------------------------------
        # Priority 3: Theory Lecture Units
        # -------------------------------------------------------------
        for sub in theory_subjects:
            allotted_facs, _, _ = get_allotted_info(sub.id)
            cands, rej = TimetableSolverEngine._build_candidate_pool_and_eligibility(
                sub, allotted_facs, effective_faculty_profiles, faculty_subject_rank,
                faculty_available_capacity, request.department_id, "THEORY",
                max_fallback_tail=max_fallback_tail,
            )
            eligibility_rejections[sub.id] = rej

            raw_credits = int(getattr(sub, "credits", 0) or 0)
            if str(sub.course_type or "").upper() == "PCCL" or sub.is_lab:
                base_th_hours = int(sub.lecture_hours) if sub.lecture_hours is not None else 0
            elif sub.lecture_hours is not None and sub.lecture_hours > 0:
                base_th_hours = int(sub.lecture_hours)
            elif 1 <= raw_credits <= 4:
                base_th_hours = raw_credits
            else:
                base_th_hours = int(sub.weekly_hours or 0)
            th_hours = max(0, base_th_hours - int((fixed_theory_counts or {}).get(sub.id, 0)))
            for th_idx in range(th_hours):
                scheduling_units.append({
                    "id": f"th_{sub.id}_{th_idx + 1}",
                    "subject": sub,
                    "candidate_faculty": cands,
                    "allotted_faculty_ids": allotted_facs,
                    "pre_co_faculty_ids": [],
                    "required_faculty_count": 1,
                    "is_lab": False,
                    "is_tutorial": False,
                    "priority_tier": 3,
                    "unit_kind": "THEORY",
                    "batch": None,
                    "duration": 1,
                    "student_count": student_count,
                    "session_group": f"th_grp_{sub.id}",
                })

        # -------------------------------------------------------------
        # Priority 4: Tutorial Units (scheduled late in day when feasible)
        # -------------------------------------------------------------
        for sub in tutorial_subjects:
            allotted_facs, _, _ = get_allotted_info(sub.id)
            cands, rej = TimetableSolverEngine._build_candidate_pool_and_eligibility(
                sub, allotted_facs, effective_faculty_profiles, faculty_subject_rank,
                faculty_available_capacity, request.department_id, "TUTORIAL",
                max_fallback_tail=max_fallback_tail,
            )
            eligibility_rejections.setdefault(sub.id, rej)

            tut_hours = max(0, int(sub.tutorial_hours or 0) - int((fixed_tutorial_counts or {}).get(sub.id, 0)))
            for tut_idx in range(tut_hours):
                scheduling_units.append({
                    "id": f"tut_{sub.id}_{tut_idx + 1}",
                    "subject": sub,
                    "candidate_faculty": cands,
                    "allotted_faculty_ids": allotted_facs,
                    "pre_co_faculty_ids": [],
                    "required_faculty_count": 1,
                    "is_lab": False,
                    "is_tutorial": True,
                    "priority_tier": 4,
                    "unit_kind": "TUTORIAL",
                    "batch": None,
                    "duration": 1,
                    "student_count": student_count,
                    "session_group": f"tut_grp_{sub.id}",
                })

        return scheduling_units, None, eligibility_rejections, engine_notes

    @staticmethod
    def _build_team_and_placement_vars(
        cp: cp_model.CpModel,
        scheduling_units: List[Dict[str, Any]],
        days: List[str],
        periods: List[int],
        lunch_period: int,
        available_labs: List[Lab],
        effective_fixed_room: Room,
        allow_partial: bool = False,
    ) -> Tuple[Dict, Dict, Dict, Dict, Dict, Dict, Dict]:
        """Builds X, Y, Z (team member assignments), Z_any, W (faculty-time), W_team."""
        X: Dict[Tuple[str, str, int, str], Any] = {}
        Y: Dict[Tuple[str, str, int], Any] = {}
        scheduled: Dict[str, Any] = {}
        Z: Dict[Tuple[str, str], Any] = {}          # Lead faculty indicator (backward compat)
        Z_team: Dict[Tuple[str, int, str], Any] = {} # Team slot k in 0..req_count-1 -> faculty
        Z_any: Dict[Tuple[str, str], Any] = {}      # Any role (lead OR co-faculty) in unit u
        W: Dict[Tuple[str, str, str, int], Any] = {}  # Unit u, faculty f (any role), day d, period p

        for unit in scheduling_units:
            u_id = unit["id"]
            dur = unit["duration"]
            is_lab = unit["is_lab"]
            b_size = unit["student_count"]
            cand_facs = list(unit["candidate_faculty"])
            req_team = int(unit.get("required_faculty_count", 1) or 0)
            scheduled[u_id] = cp.NewBoolVar(f"S_{slug_name(u_id)}")
            if not allow_partial:
                cp.Add(scheduled[u_id] == 1)
            elif unit.get("is_common_event"):
                cp.Add(scheduled[u_id] == 1)

            # Determine candidate venues
            candidate_venues: List[str] = []
            if is_lab:
                candidate_venues = [l.id for l in available_labs if l.capacity >= b_size]
            elif unit.get("is_common_event") and unit.get("fixed_room_id"):
                candidate_venues = [unit["fixed_room_id"]]
            else:
                candidate_venues = [effective_fixed_room.id]

            # Build team faculty variables (supports 0 for unassigned common events, 1 for theory/std, 2 or 3 for multi-faculty labs)
            if req_team >= 1 and cand_facs:
                for f_id in cand_facs:
                    z_any = cp.NewBoolVar(f"Zany_{slug_name(u_id)}_{slug_name(f_id)}")
                    Z_any[(u_id, f_id)] = z_any
                    # Role slots k=0 (lead) and k=1..req_team-1 (co-faculty)
                    slot_vars = []
                    for k in range(req_team):
                        zt = cp.NewBoolVar(f"Zt_{slug_name(u_id)}_{k}_{slug_name(f_id)}")
                        Z_team[(u_id, k, f_id)] = zt
                        slot_vars.append(zt)
                    # Same faculty cannot fill two roles in the same unit
                    cp.Add(sum(slot_vars) <= 1)
                    cp.Add(z_any == sum(slot_vars))
                    Z[(u_id, f_id)] = Z_team[(u_id, 0, f_id)]

                # Each team slot k must be filled by exactly 1 eligible faculty
                for k in range(req_team):
                    cp.Add(sum(Z_team[(u_id, k, f_id)] for f_id in cand_facs) == scheduled[u_id])

                # If pre-allotted co-faculty IDs exist and are eligible candidates, strongly prefer assigning them
                pre_co = [cf for cf in unit.get("pre_co_faculty_ids", []) if cf in cand_facs]
                if len(cand_facs) >= req_team:
                    lead_id = unit["allotted_faculty_ids"][0] if unit.get("allotted_faculty_ids") else None
                    # Symmetric ordering only if no distinct lead/co pre-allotment needs fixed roles
                    if lead_id and lead_id in cand_facs and (u_id, 0, lead_id) in Z_team and len(pre_co) >= req_team - 1:
                        pass  # Let soft preference / allotment weights reward lead & co-faculty naturally

            # Placement variables Y[u, d, p] and venue variables X[u, d, p, v]
            for d in days:
                day_upper = str(d).upper()
                is_nss_unit = (
                    str(unit.get("unit_kind") or "").upper() == "NSS"
                    or str(unit.get("common_event_type") or "").upper() == "NSS"
                )
                for p in periods:
                    if day_upper == "SATURDAY" and not unit.get("is_common_event"):
                        # Saturday P1-P3: regular academic classes allowed; P4 is MMM-only; P5-P7 remain empty.
                        if p < 1 or (p + dur - 1) > 3:
                            continue
                    if is_nss_unit and not unit.get("is_common_event"):
                        if day_upper != "TUESDAY" or p != 6:
                            continue
                    if not is_nss_unit and day_upper == "TUESDAY" and any((p + step) in (6, 7) for step in range(dur)):
                        continue
                    if unit.get("is_common_event"):
                        if d != unit.get("fixed_day") or p != unit.get("fixed_start_period"):
                            continue
                    if dur > 1:
                        between_4_5_lunch = (len(periods) == 7 and lunch_period == 5)
                        if between_4_5_lunch:
                            crosses_tea = (p <= 2 and (p + dur - 1) >= 3)
                            crosses_lunch = (p <= 4 and (p + dur - 1) >= 5)
                            if any((p + step) not in periods for step in range(dur)) or crosses_tea or crosses_lunch:
                                continue
                        elif any((p + step) not in periods or (p + step) == lunch_period for step in range(dur)):
                            continue

                    y_var = cp.NewBoolVar(f"Y_{slug_name(u_id)}_{d}_{p}")
                    Y[(u_id, d, p)] = y_var

                    if unit.get("is_common_event"):
                        cp.Add(y_var == scheduled[u_id])

                    for v_id in candidate_venues:
                        X[(u_id, d, p, v_id)] = cp.NewBoolVar(f"X_{slug_name(u_id)}_{d}_{p}_{slug_name(v_id)}")

                    cp.Add(y_var == sum(X[(u_id, d, p, v_id)] for v_id in candidate_venues))

                    if req_team >= 1 and cand_facs:
                        for f_id in cand_facs:
                            w_var = cp.NewBoolVar(f"W_{slug_name(u_id)}_{slug_name(f_id)}_{d}_{p}")
                            W[(u_id, f_id, d, p)] = w_var
                            z_any = Z_any[(u_id, f_id)]
                            cp.Add(w_var <= z_any)
                            cp.Add(w_var <= y_var)
                            cp.Add(w_var >= z_any + y_var - 1)

            if req_team >= 1 and not cand_facs:
                cp.Add(scheduled[u_id] == 0)

            if req_team >= 1 and cand_facs:
                for f_id in cand_facs:
                    unit_w_vars = [
                        W[(u_id, f_id, d, p)]
                        for d in days
                        for p in periods
                        if (u_id, f_id, d, p) in W
                    ]
                    if unit_w_vars:
                        cp.Add(sum(unit_w_vars) == Z_any[(u_id, f_id)])

        return X, Y, Z, Z_team, Z_any, W, scheduled

    @staticmethod
    def _pre_solve_lab_priority_hints(
        lab_and_common_units: List[Dict[str, Any]],
        days: List[str],
        periods: List[int],
        lunch_period: int,
        available_labs: List[Lab],
        effective_fixed_room: Room,
        relevant_faculty_ids: Set[str],
        faculty_available_capacity: Dict[str, int],
        external_faculty_busy: Optional[Dict[Tuple[str, str, int], bool]],
        external_venues_busy: Dict[Tuple[str, str, int], bool],
        faculty_duty_blocked: Set[Tuple[str, str, int]],
        dean_locked_faculty_slots: Set[Tuple[str, str, int]],
        dean_locked_time_slots: Set[Tuple[str, int]],
        faculty_subject_rank: Dict[Tuple[str, str], int],
        afternoon_periods: List[int],
        max_time_seconds: float = 3.0,
    ) -> Tuple[Optional[Dict[str, Any]], Optional[str], str]:
        """
        Priority 1 + Priority 2 Pre-Solver:
        Solves ONLY Laboratory & Common (NSS/Placement) units first.
        - Validates Priority 1+2 feasibility early with clear diagnostics if infeasible.
        - Extracts optimal Y/X/Z values as warm-start hints for the full unified solve.
        """
        if not lab_and_common_units:
            return None, None, "NOT_RUN"

        sub_cp = cp_model.CpModel()
        X, Y, Z, Z_team, Z_any, W, _ = TimetableSolverEngine._build_team_and_placement_vars(
            sub_cp, lab_and_common_units, days, periods, lunch_period, available_labs, effective_fixed_room
        )
        y_by_unit: Dict[str, List[Any]] = {}
        for (u_id, _, _), y_var in Y.items():
            y_by_unit.setdefault(u_id, []).append(y_var)

        # Unit completeness
        for unit in lab_and_common_units:
            u_id = unit["id"]
            u_y = y_by_unit.get(u_id, [])
            if not u_y:
                return (
                    None,
                    f"Priority 1/2 unit '{unit['subject'].course_name}' has no feasible time window.",
                    "INFEASIBLE",
                )
            sub_cp.Add(sum(u_y) == 1)

        # Paired parallel lab sync
        for unit in lab_and_common_units:
            paired_id = unit.get("paired_with")
            if paired_id:
                u_id = unit["id"]
                for d in days:
                    for p in periods:
                        if (u_id, d, p) in Y and (paired_id, d, p) in Y:
                            sub_cp.Add(Y[(u_id, d, p)] == Y[(paired_id, d, p)])

        # A two-period block can expose the same active variables in adjacent periods.
        seen_clash_signatures: Set[Tuple[int, ...]] = set()
        for d in days:
            for p in periods:
                wc_vars, b1_vars, b2_vars = [], [], []
                for unit in lab_and_common_units:
                    u_id, dur, batch = unit["id"], unit["duration"], unit["batch"]
                    act = [Y[(u_id, d, p - st)] for st in range(dur) if (p - st) in periods and (u_id, d, p - st) in Y]
                    if not act:
                        continue
                    if batch is None:
                        wc_vars.extend(act)
                    elif batch == "B1":
                        b1_vars.extend(act)
                    elif batch == "B2":
                        b2_vars.extend(act)
                if wc_vars:
                    _add_unique_at_most_one(sub_cp, wc_vars, seen_clash_signatures)
                    for wc in wc_vars:
                        for b1 in b1_vars:
                            _add_unique_at_most_one(sub_cp, [wc, b1], seen_clash_signatures)
                        for b2 in b2_vars:
                            _add_unique_at_most_one(sub_cp, [wc, b2], seen_clash_signatures)
                if b1_vars:
                    _add_unique_at_most_one(sub_cp, b1_vars, seen_clash_signatures)
                if b2_vars:
                    _add_unique_at_most_one(sub_cp, b2_vars, seen_clash_signatures)

        # Faculty clashes & effective workloads in Stage 1 (in integer half-hours: 2-period lab = 2 half-hours = 1.0h)
        seen_faculty_clash_signatures: Set[Tuple[int, ...]] = set()
        for f_id in relevant_faculty_ids:
            fac_wl = []
            for unit in lab_and_common_units:
                u_id = unit["id"]
                if (u_id, f_id) in Z_any:
                    eff_hh = int(round(compute_effective_session_workload(unit["duration"], unit["is_lab"]) * 2))
                    fac_wl.append(eff_hh * Z_any[(u_id, f_id)])
            if fac_wl:
                sub_cp.Add(sum(fac_wl) <= int(round(faculty_available_capacity.get(f_id, 18) * 2)))

            for d in days:
                for p in periods:
                    terms = []
                    for unit in lab_and_common_units:
                        u_id, dur = unit["id"], unit["duration"]
                        for st in range(dur):
                            if (u_id, f_id, d, p - st) in W:
                                terms.append(W[(u_id, f_id, d, p - st)])
                    if not terms:
                        continue
                    if (
                        (external_faculty_busy and external_faculty_busy.get((f_id, d, p)))
                        or (f_id, d, p) in faculty_duty_blocked
                        or (f_id, d, p) in dean_locked_faculty_slots
                    ):
                        sub_cp.Add(sum(terms) == 0)
                    else:
                        _add_unique_at_most_one(sub_cp, terms, seen_faculty_clash_signatures)

        # Venue clashes & Dean locks (grouped by shared physical laboratory identity)
        labs_by_id = {l.id: l for l in available_labs}
        rooms_by_id = {effective_fixed_room.id: effective_fixed_room} if effective_fixed_room else {}
        all_venues = {v for (_, _, _, v) in X.keys()}
        venues_by_phys: Dict[str, List[str]] = {}
        for v_id in all_venues:
            phys_key = get_physical_facility_key(v_id, labs_by_id=labs_by_id, rooms_by_id=rooms_by_id)
            venues_by_phys.setdefault(phys_key, []).append(v_id)
        seen_venue_clash_signatures: Set[Tuple[int, ...]] = set()
        for phys_key, group_v_ids in venues_by_phys.items():
            for d in days:
                for p in periods:
                    v_terms = []
                    for v_id in group_v_ids:
                        for unit in lab_and_common_units:
                            u_id, dur = unit["id"], unit["duration"]
                            for st in range(dur):
                                if (u_id, d, p - st, v_id) in X:
                                    v_terms.append(X[(u_id, d, p - st, v_id)])
                    if not v_terms:
                        continue
                    is_ext_busy = bool(
                        external_venues_busy
                        and (
                            external_venues_busy.get((phys_key, d, p))
                            or any(external_venues_busy.get((v_id, d, p)) for v_id in group_v_ids)
                        )
                    )
                    if is_ext_busy:
                        sub_cp.Add(sum(v_terms) == 0)
                    else:
                        _add_unique_at_most_one(sub_cp, v_terms, seen_venue_clash_signatures)

        for (l_day, l_p) in dean_locked_time_slots:
            for unit in lab_and_common_units:
                u_id, dur = unit["id"], unit["duration"]
                for st in range(dur):
                    if (u_id, l_day, l_p - st) in Y:
                        sub_cp.Add(Y[(u_id, l_day, l_p - st)] == 0)

        # Stage 1 objective: honor preference/allotted faculty & afternoon lab placement
        obj = []
        for unit in lab_and_common_units:
            u_id, sub = unit["id"], unit["subject"]
            allotted = unit.get("allotted_faculty_ids", [])
            for f_id in unit["candidate_faculty"]:
                if (u_id, f_id) in Z_any:
                    pr = faculty_subject_rank.get((f_id, sub.id))
                    rw = 100 if pr == 1 else (70 if pr == 2 else (40 if pr == 3 else (25 if f_id in allotted else 5)))
                    obj.append(rw * Z_any[(u_id, f_id)])
            for d in days:
                for p in afternoon_periods:
                    if unit["is_lab"] and (u_id, d, p) in Y:
                        obj.append(5 * Y[(u_id, d, p)])
        if obj:
            sub_cp.Maximize(sum(obj))

        solver = cp_model.CpSolver()
        solver.parameters.max_time_in_seconds = max_time_seconds
        solver.parameters.num_workers = min(4, max(1, os.cpu_count() or 2))
        solver.parameters.relative_gap_limit = 0.05
        st = solver.Solve(sub_cp)
        if st not in (cp_model.OPTIMAL, cp_model.FEASIBLE):
            status_name = solver.StatusName(st)
            diagnostic = (
                f"Priority 1/2 pre-check did not find a complete restricted solution "
                f"({status_name}). The main full-model solve will still be attempted."
            )
            return None, diagnostic, status_name

        hints: Dict[str, Any] = {"Y": {}, "Z_team": {}, "X": {}}
        for k, var in Y.items():
            hints["Y"][k] = solver.Value(var)
        for k, var in Z_team.items():
            hints["Z_team"][k] = solver.Value(var)
        for k, var in X.items():
            hints["X"][k] = solver.Value(var)
        return hints, None, solver.StatusName(st)

    def solve(
        self,
        request: TimetableGenerationRequest,
        subjects: List[Subject],
        allotments: List[Dict[str, Any]],
        faculty_profiles: Dict[str, FacultyProfile],
        rooms: List[Room],
        labs: List[Lab],
        institutional_locked_slots: Optional[List[Dict[str, Any]]] = None,
        external_faculty_busy: Optional[Dict[Tuple[str, str, int], bool]] = None,
        external_rooms_busy: Optional[Dict[Tuple[str, str, int], bool]] = None,
        external_labs_busy: Optional[Dict[Tuple[str, str, int], bool]] = None,
        faculty_preferences: Optional[List[Any]] = None,
        fixed_classroom: Optional[Room] = None,
        soft_constraints: Optional[List[Dict[str, Any]]] = None,
        institutional_duties: Optional[List[Dict[str, Any]]] = None,
        common_events: Optional[List[Dict[str, Any]]] = None,
        external_four_credit_faculty: Optional[Dict[str, Set[str]]] = None,
        _allow_partial: bool = False,
        _deadline: Optional[float] = None,
        _use_full_pool: bool = False,
    ) -> TimetableGenerationResponse:
        """
        Executes centralized timetable scheduling using Google OR-Tools CP-SAT
        with Priority 1 Labs -> Priority 2 NSS/Placement -> Priority 3 Theory -> Priority 4 Tutorials,
        no avoidable middle free periods, and strict faculty eligibility/explanation tracking.
        """
        configured_total_time = float(request.max_solve_time_seconds or 15.0)
        t_model_build_start = time.perf_counter()
        solve_deadline = _deadline or (t_model_build_start + configured_total_time)
        cp = cp_model.CpModel()

        if request.days:
            resolved_days_enum = resolve_working_days(explicit_days=request.days)
        else:
            resolved_days_enum = resolve_working_days(
                working_days_count=getattr(request, "working_days_count", None),
                explicit_days=None,
            )
        # Saturday allows regular academic classes in Periods 1-3, MMM in Period 4, and empty Periods 5-7.
        days = [
            d.value if hasattr(d, "value") else str(d)
            for d in resolved_days_enum
        ]
        # In the 7-period institutional grid, Periods 1..7 are all teaching periods and Lunch Break sits between Period 4 and Period 5.
        has_between_4_5_lunch = (request.periods_per_day == 7 and request.lunch_period == 5)
        periods = sorted(
            [p for p in range(1, request.periods_per_day + 1) if (has_between_4_5_lunch or p != request.lunch_period)]
        )

        dept_tag = request.department_id.replace("dept_", "") if request.department_id else "firstyear"
        clean_ay = request.academic_year.replace("-", "_")
        clean_sec = request.section.replace("Section", "").strip().lower()
        timetable_id = f"tt_{clean_ay}_{dept_tag}_sem{request.semester}_sec{clean_sec}"

        # -------------------------------------------------------------
        # 0. Institution-Wide Common Events Synchronization (NSS / Placement)
        # -------------------------------------------------------------
        matched_common_events: List[Dict[str, Any]] = []
        merged_ext_faculty_busy: Dict[Tuple[str, str, int], Any] = {
            (str(fid).strip(), str(d).strip().upper(), int(p)): val
            for (fid, d, p), val in (external_faculty_busy or {}).items()
            if val and fid and str(fid).strip() not in ("", "fac_unassigned", "Unassigned")
        }
        merged_ext_rooms_busy: Dict[Tuple[str, str, int], bool] = {}
        for (rid, d, p), val in (external_rooms_busy or {}).items():
            if val and rid and str(rid).strip() not in ("", "room_default"):
                clean_rid = str(rid).strip()
                clean_d = str(d).strip().upper()
                clean_p = int(p)
                merged_ext_rooms_busy[(clean_rid, clean_d, clean_p)] = True
                phys_rid = get_physical_facility_key(
                    clean_rid,
                    rooms_by_id={r.id: r for r in rooms},
                    labs_by_id={l.id: l for l in labs},
                )
                if phys_rid and phys_rid != clean_rid:
                    merged_ext_rooms_busy[(phys_rid, clean_d, clean_p)] = True

        normalized_ext_labs_busy: Dict[Tuple[str, str, int], bool] = {}
        for (lid, d, p), val in (external_labs_busy or {}).items():
            if val and lid and str(lid).strip():
                clean_lid = str(lid).strip()
                clean_d = str(d).strip().upper()
                clean_p = int(p)
                normalized_ext_labs_busy[(clean_lid, clean_d, clean_p)] = True
                phys_lid = get_physical_facility_key(
                    clean_lid,
                    labs_by_id={l.id: l for l in labs},
                    rooms_by_id={r.id: r for r in rooms},
                )
                if phys_lid and phys_lid != clean_lid:
                    normalized_ext_labs_busy[(phys_lid, clean_d, clean_p)] = True
        if common_events:
            cev_info = extract_common_events_for_scope(
                common_events=common_events,
                academic_year=request.academic_year,
                semester=request.semester,
                department_id=request.department_id,
                section=request.section,
                days=days,
                periods=periods,
                lunch_period=request.lunch_period,
            )
            if cev_info["errors"]:
                return TimetableGenerationResponse(
                    status="INFEASIBLE",
                    timetable_id=timetable_id,
                    slots_generated=0,
                    slots=[],
                    diagnostics={
                        "status": "INFEASIBLE",
                        "priority_stage": "PRIORITY_2_COMMON_EVENTS",
                        "reason": "; ".join(cev_info["errors"]),
                        "common_event_errors": cev_info["errors"],
                    },
                    validation_messages=cev_info["errors"],
                )
            matched_common_events = cev_info["matched_events"]
            for (fid, d, p), val in cev_info["external_faculty_busy"].items():
                if val and fid and str(fid).strip() not in ("", "fac_unassigned", "Unassigned"):
                    merged_ext_faculty_busy[(str(fid).strip(), str(d).strip().upper(), int(p))] = val
            for (rid, d, p), val in cev_info["external_rooms_busy"].items():
                if val and rid and str(rid).strip() not in ("", "room_default"):
                    merged_ext_rooms_busy[(str(rid).strip(), str(d).strip().upper(), int(p))] = bool(val)

        external_venues_busy: Dict[Tuple[str, str, int], bool] = dict(merged_ext_rooms_busy)
        external_venues_busy.update(normalized_ext_labs_busy)

        # -------------------------------------------------------------
        # 1. Venues & Facilities Setup
        # -------------------------------------------------------------
        effective_fixed_room = fixed_classroom
        if not effective_fixed_room:
            year_str = "year1" if request.semester <= 2 else ("year2" if request.semester <= 4 else ("year3" if request.semester <= 6 else "year4"))
            effective_fixed_room = Room(
                id=f"classroom_{dept_tag}_{year_str}_section_{clean_sec}",
                name=f"Classroom ({dept_tag.upper()} Sem {request.semester} Sec {clean_sec.upper()})",
                capacity=request.student_count or 60,
                building_or_block="Main Academic Block",
                is_available=True,
                availability_status="AVAILABLE",
            )

        available_rooms = [r for r in rooms if r.is_available and r.availability_status == "AVAILABLE"]
        if not available_rooms:
            available_rooms = [effective_fixed_room]
        elif effective_fixed_room.id not in [r.id for r in available_rooms]:
            available_rooms.append(effective_fixed_room)

        available_labs = [
            l for l in labs
            if l.is_available and l.availability_status in ("AVAILABLE", "EXTERNAL")
        ]

        # -------------------------------------------------------------
        # 2. Faculty Profiles, Capacities, Duties & Preferences
        # -------------------------------------------------------------
        known_fac_ids: Set[str] = set(faculty_profiles.keys())
        for alt in allotments:
            if alt.get("faculty_id"):
                known_fac_ids.add(alt["faculty_id"])
            for cf in alt.get("co_faculty_ids", []):
                if cf:
                    known_fac_ids.add(cf)
        for ev in matched_common_events:
            if ev.get("faculty_id"):
                known_fac_ids.add(ev["faculty_id"])
            for cf in ev.get("co_faculty_ids", []):
                if cf:
                    known_fac_ids.add(cf)

        effective_faculty_profiles: Dict[str, FacultyProfile] = dict(faculty_profiles)

        from app.services.academic_resolution import get_effective_ranked_preferences

        faculty_subject_rank: Dict[Tuple[str, str], int] = {}
        if faculty_preferences:
            for pref in faculty_preferences:
                f_id = getattr(pref, "faculty_id", None) or (pref.get("faculty_id") if isinstance(pref, dict) else None)
                if not f_id or f_id not in effective_faculty_profiles:
                    continue
                pref_items = get_effective_ranked_preferences(pref)
                for r_pref in pref_items:
                    s_id = getattr(r_pref, "subject_id", None) or (r_pref.get("subject_id") if isinstance(r_pref, dict) else None)
                    if not s_id:
                        continue
                    p_rank = getattr(r_pref, "preference_rank", None) or (r_pref.get("preference_rank") if isinstance(r_pref, dict) else None) or 1
                    try:
                        p_rank_int = int(p_rank)
                    except (TypeError, ValueError):
                        p_rank_int = 1
                    if (f_id, s_id) not in faculty_subject_rank or p_rank_int < faculty_subject_rank[(f_id, s_id)]:
                        faculty_subject_rank[(f_id, s_id)] = p_rank_int

        faculty_max_hours: Dict[str, int] = {}
        for f_id, prof in effective_faculty_profiles.items():
            desig = getattr(prof, "designation", None)
            custom_max = getattr(prof, "max_weekly_hours", None) or getattr(prof, "max_teaching_hours_per_week", None)
            faculty_max_hours[f_id] = get_designation_max_hours(getattr(desig, "value", str(desig or "")), custom_max)

        faculty_duty_hours: Dict[str, float] = {f_id: 0.0 for f_id in known_fac_ids}
        coordinator_duty_reduction: Dict[str, float] = {f_id: 0.0 for f_id in known_fac_ids}
        faculty_duty_blocked: Set[Tuple[str, str, int]] = set()
        if institutional_duties:
            for duty in institutional_duties:
                if not duty.get("is_active", True):
                    continue
                d_fac = duty.get("faculty_id")
                if d_fac in known_fac_ids:
                    d_h = float(duty.get("duty_hours_per_week") or duty.get("hours", 0.0))
                    red_h = float(duty.get("teaching_reduction_hours") or duty.get("reduction", d_h))
                    faculty_duty_hours[d_fac] += d_h
                    if "coord" in str(duty.get("role_name", "")).lower():
                        coordinator_duty_reduction[d_fac] += red_h
                    for bp in duty.get("blocked_periods", []):
                        b_day = str(bp.get("day", "")).upper()
                        b_p = bp.get("period") or bp.get("slot_number")
                        if b_day and b_p:
                            faculty_duty_blocked.add((d_fac, b_day, int(b_p)))

        dean_locked_faculty_slots: Set[Tuple[str, str, int]] = set()
        dean_locked_time_slots: Set[Tuple[str, int]] = {("TUESDAY", 6), ("TUESDAY", 7)}
        locked_slots_generated: List[Dict[str, Any]] = []
        fixed_theory_counts: Dict[str, int] = {}
        fixed_tutorial_counts: Dict[str, int] = {}
        fixed_lab_batches: Set[Tuple[str, Optional[str]]] = set()
        fixed_faculty_hours: Dict[str, float] = {}
        fixed_daily_hh: Dict[Tuple[str, str], int] = {}
        fixed_slot_conflicts: List[str] = []
        seen_fixed_windows: Dict[Tuple[str, int], Set[str]] = {}
        if institutional_locked_slots:
            flattened_locks = []
            for lock in institutional_locked_slots:
                p_slots = lock.get("period_slots")
                if p_slots and isinstance(p_slots, list):
                    for ps in p_slots:
                        item = dict(lock)
                        item["day"] = str(ps.get("day", "")).upper()
                        item["period"] = ps.get("period") or ps.get("slot_number")
                        flattened_locks.append(item)
                else:
                    item = dict(lock)
                    if item.get("day"):
                        item["day"] = str(item["day"]).upper()
                    flattened_locks.append(item)

            for lock in flattened_locks:
                l_fac = lock.get("faculty_id")
                l_co_facs = [cf for cf in (lock.get("co_faculty_ids") or []) if cf]
                l_day = str(lock.get("day") or "").upper()
                l_p = lock.get("slot_number") or lock.get("startPeriod") or lock.get("period")
                l_dur = int(lock.get("duration_slots") or lock.get("duration") or 1)
                if l_p is not None:
                    try:
                        l_p = int(l_p)
                    except (ValueError, TypeError):
                        l_p = None
                allowed_lock_days = set(days) | {"SATURDAY"}
                l_is_mmm_lock = (
                    str(lock.get("subject_id") or "").strip().lower() in ("inst_mmm", "mmm")
                    or str(lock.get("subject_code") or lock.get("code") or "").strip().upper() == "MMM"
                    or "MENTOR MENTEE" in str(lock.get("subject_name") or lock.get("name") or "").strip().upper()
                    or str(lock.get("session_type") or "").strip().upper() == "INSTITUTIONAL"
                )
                is_sat_p4_mmm = (l_is_mmm_lock and l_day == "SATURDAY" and l_p == 4)
                if l_day not in allowed_lock_days or l_p is None or (l_p not in periods and not is_sat_p4_mmm):
                    l_sub_label = lock.get("subject_id") or lock.get("name", "Institutional Activity")
                    fixed_slot_conflicts.append(
                        f"Manually fixed slot for '{l_sub_label}' has unsupported day '{l_day}' or period '{l_p}' "
                        f"(allowed days={sorted(allowed_lock_days)}, periods={periods})."
                    )
                    continue

                l_batch = lock.get("batch")
                l_batch_key = str(l_batch or "WHOLE_SECTION").strip().upper()
                l_room = lock.get("room_id")
                l_lab = lock.get("lab_id")
                l_is_lab = bool(lock.get("is_lab") or l_lab)
                l_is_tut = bool(lock.get("is_tutorial"))
                l_sub_id = lock.get("subject_id") or lock.get("name", "Institutional Activity")

                real_lock_facs = [
                    tf_id for tf_id in ([l_fac] if l_fac else []) + l_co_facs
                    if tf_id and str(tf_id).strip() not in ("", "fac_unassigned", "Unassigned")
                ]
                for step in range(l_dur):
                    occ_p = l_p + step
                    if l_day == "SATURDAY":
                        if occ_p == 4 and not l_is_mmm_lock:
                            fixed_slot_conflicts.append(
                                f"Manually fixed slot for '{l_sub_id}' on SATURDAY Period 4 is disallowed (only MMM is allowed in Period 4)."
                            )
                        elif occ_p >= 5:
                            fixed_slot_conflicts.append(
                                f"Manually fixed slot for '{l_sub_id}' on SATURDAY Period {occ_p} is disallowed (Periods 5-7 must remain empty)."
                            )
                    if (not has_between_4_5_lunch and occ_p == request.lunch_period and not is_sat_p4_mmm) or (
                        has_between_4_5_lunch
                        and l_dur > 1
                        and ((l_p <= 2 and (l_p + l_dur - 1) >= 3) or (l_p <= 4 and (l_p + l_dur - 1) >= 5))
                    ):
                        fixed_slot_conflicts.append(
                            f"Manually fixed slot for '{l_sub_id}' on {l_day} Period {occ_p} overlaps institutional break."
                        )
                    existing_b = seen_fixed_windows.setdefault((l_day, occ_p), set())
                    if "WHOLE_SECTION" in existing_b or (l_batch_key == "WHOLE_SECTION" and existing_b) or l_batch_key in existing_b:
                        fixed_slot_conflicts.append(
                            f"Duplicate manually fixed slot on {l_day} Period {occ_p} ({l_batch_key})."
                        )
                    existing_b.add(l_batch_key)
                    dean_locked_time_slots.add((l_day, occ_p))
                    for tf_id in real_lock_facs:
                        dean_locked_faculty_slots.add((tf_id, l_day, occ_p))
                        if merged_ext_faculty_busy.get((tf_id, l_day, occ_p)):
                            fixed_slot_conflicts.append(
                                f"Manually fixed slot for '{l_sub_id}' on {l_day} Period {occ_p} clashes with external teaching for faculty '{tf_id}'."
                            )
                    if l_room and merged_ext_rooms_busy.get((l_room, l_day, occ_p)):
                        fixed_slot_conflicts.append(
                            f"Manually fixed slot for '{l_sub_id}' on {l_day} Period {occ_p} clashes with external booking for room '{l_room}'."
                        )
                    if l_lab and normalized_ext_labs_busy.get((l_lab, l_day, occ_p)):
                        fixed_slot_conflicts.append(
                            f"Manually fixed slot for '{l_sub_id}' on {l_day} Period {occ_p} clashes with external booking for lab '{l_lab}'."
                        )

                if lock.get("subject_id") and str(lock.get("subject_id")) not in ("inst_mmm", "inst_nss"):
                    if l_is_lab:
                        fixed_lab_batches.add((lock["subject_id"], l_batch))
                    elif l_is_tut:
                        fixed_tutorial_counts[lock["subject_id"]] = fixed_tutorial_counts.get(lock["subject_id"], 0) + 1
                    else:
                        fixed_theory_counts[lock["subject_id"]] = fixed_theory_counts.get(lock["subject_id"], 0) + 1

                eff_wl = compute_effective_session_workload(l_dur, l_is_lab)
                eff_hh = int(round(eff_wl * 2))
                for tf_id in real_lock_facs:
                    fixed_faculty_hours[tf_id] = fixed_faculty_hours.get(tf_id, 0.0) + eff_wl
                    fixed_daily_hh[(tf_id, l_day)] = fixed_daily_hh.get((tf_id, l_day), 0) + eff_hh

                locked_slots_generated.append({
                    "id": lock.get("id") or f"slot_{timetable_id}_{l_day.lower()}_{l_p}_locked",
                    "timetable_id": timetable_id,
                    "day": l_day,
                    "slot_number": l_p,
                    "period": l_p,
                    "start_time": lock.get("start_time") or f"{8 + l_p:02d}:00",
                    "end_time": lock.get("end_time") or f"{8 + l_p + l_dur:02d}:00",
                    "subject_id": l_sub_id,
                    "subject_code": lock.get("subject_code") or lock.get("code") or "INST",
                    "subject_name": lock.get("subject_name") or lock.get("name", "Institutional Activity"),
                    "faculty_id": l_fac,
                    "co_faculty_ids": l_co_facs,
                    "faculty_name": lock.get("faculty_name") or lock.get("assignedFaculty", "Institutional Staff"),
                    "room_id": l_room,
                    "room_name": lock.get("room_name") or lock.get("venue"),
                    "lab_id": l_lab,
                    "is_lab": l_is_lab,
                    "is_tutorial": l_is_tut,
                    "session_type": lock.get("session_type") or ("LAB" if l_is_lab else ("TUTORIAL" if l_is_tut else "THEORY")),
                    "duration_slots": l_dur,
                    "session_duration_slots": lock.get("session_duration_slots") or l_dur,
                    "is_locked": bool(lock.get("is_locked", False)),
                    "locked_by": lock.get("locked_by", "manual_fixed_slot"),
                    "lock_reason": lock.get("lock_reason") or "Manually Fixed Slot",
                    "batch": l_batch,
                    "allocation_status": "SCHEDULED",
                    "allocation_notes": lock.get("allocation_notes") or "Preserved Manually Fixed Placement",
                })

            if fixed_slot_conflicts:
                return TimetableGenerationResponse(
                    status="INFEASIBLE",
                    timetable_id=timetable_id,
                    slots_generated=0,
                    slots=[],
                    validation_messages=fixed_slot_conflicts,
                    diagnostics={
                        "status": "INFEASIBLE",
                        "fixed_slot_conflicts": fixed_slot_conflicts,
                    },
                )

        external_faculty_hours: Dict[str, float] = {f_id: fixed_faculty_hours.get(f_id, 0.0) for f_id in known_fac_ids}
        for (f_id, _, _), busy_val in merged_ext_faculty_busy.items():
            if f_id in external_faculty_hours and busy_val:
                external_faculty_hours[f_id] += 0.5 if busy_val == "LAB" else 1.0

        # Soft constraint rule map (treat empty [] identically to None defaults!)
        has_explicit_rules = bool(soft_constraints)
        rules_list = soft_constraints if has_explicit_rules else []
        active_soft_rules = [r for r in rules_list if r.get("is_enabled", True)]

        coord_rule = next((r for r in active_soft_rules if r.get("rule_type") == "COORDINATOR_WORKLOAD_REDUCTION"), None)
        target_coord_reduction = int(coord_rule.get("parameters", {}).get("reduction_hours", 3)) if coord_rule else 0

        faculty_available_capacity: Dict[str, float] = {}
        for f_id in known_fac_ids:
            fac_max = float(faculty_max_hours.get(f_id, 18))
            duty_h = float(faculty_duty_hours.get(f_id, 0.0))
            ext_h = float(external_faculty_hours.get(f_id, 0.0))
            coord_extra_red = 0.0
            if target_coord_reduction > 0:
                fac_prof = effective_faculty_profiles.get(f_id)
                fac_role = getattr(fac_prof, "role", None) or getattr(fac_prof, "designation", None)
                if coordinator_duty_reduction.get(f_id, 0.0) > 0 or "coord" in str(fac_role or "").lower():
                    coord_extra_red = max(0.0, float(target_coord_reduction) - float(coordinator_duty_reduction.get(f_id, 0.0)))
            faculty_available_capacity[f_id] = max(0.0, fac_max - duty_h - ext_h - coord_extra_red)

        # -------------------------------------------------------------
        # 3. Prioritized Decomposition (Priority 1 Labs -> 2 NSS/Place -> 3 Theory -> 4 Tutorials)
        # -------------------------------------------------------------
        has_nss_locked = any(
            str(lk.get("session_type") or "").strip().upper() == "NSS"
            or str(lk.get("subject_id") or "").strip().lower() in ("inst_nss", "nss")
            or str(lk.get("subject_code") or "").strip().upper() == "NSS"
            for lk in (institutional_locked_slots or [])
        )
        scheduling_units, decomp_err, eligibility_rejections, engine_notes = self._decompose_scheduling_units(
            request=request,
            subjects=subjects,
            allotments=allotments,
            available_labs=available_labs,
            effective_faculty_profiles=effective_faculty_profiles,
            faculty_subject_rank=faculty_subject_rank,
            faculty_available_capacity=faculty_available_capacity,
            matched_common_events=matched_common_events,
            timetable_id=timetable_id,
            max_fallback_tail=None if _use_full_pool else 6,
            fixed_theory_counts=fixed_theory_counts,
            fixed_tutorial_counts=fixed_tutorial_counts,
            fixed_lab_batches=fixed_lab_batches,
            has_nss_locked=has_nss_locked,
        )
        if decomp_err:
            return decomp_err

        # Prune CP-SAT variables strictly to faculty candidates participating in at least one unit!
        relevant_faculty_ids: Set[str] = set()
        for unit in scheduling_units:
            relevant_faculty_ids.update(unit["candidate_faculty"])
        all_faculty_ids = relevant_faculty_ids  # Eliminates O(|F_inst|) variable explosion

        # -------------------------------------------------------------
        # 4. Priority 1 + Priority 2 Pre-Solve & Warm-Start Hints
        # -------------------------------------------------------------
        aft_rule = next((r for r in rules_list if r.get("rule_type") == "PREFER_AFTERNOON_PRACTICAL"), None)
        afternoon_periods = (aft_rule.get("parameters", {}).get("afternoon_periods") if aft_rule else None) or [4, 5, 6, 7]

        lab_and_common_units = [u for u in scheduling_units if u["is_lab"] or u.get("priority_tier") == 2]
        remaining_before_precheck = max(0.0, solve_deadline - time.perf_counter())
        stage1_budget = (
            min(2.0, remaining_before_precheck * 0.15)
            if lab_and_common_units and not _allow_partial
            else 0.0
        )
        shared_budget_start = time.perf_counter()
        precheck_start = time.perf_counter()
        if stage1_budget > 0:
            stage1_hints, stage1_err, stage1_status = self._pre_solve_lab_priority_hints(
                lab_and_common_units=lab_and_common_units,
                days=days,
                periods=periods,
                lunch_period=request.lunch_period,
                available_labs=available_labs,
                effective_fixed_room=effective_fixed_room,
                relevant_faculty_ids=all_faculty_ids,
                faculty_available_capacity=faculty_available_capacity,
                external_faculty_busy=merged_ext_faculty_busy,
                external_venues_busy=external_venues_busy,
                faculty_duty_blocked=faculty_duty_blocked,
                dean_locked_faculty_slots=dean_locked_faculty_slots,
                dean_locked_time_slots=dean_locked_time_slots,
                faculty_subject_rank=faculty_subject_rank,
                afternoon_periods=afternoon_periods,
                max_time_seconds=stage1_budget,
            )
        else:
            stage1_hints, stage1_err, stage1_status = None, None, "NOT_RUN"
        precheck_elapsed = time.perf_counter() - precheck_start

        # -------------------------------------------------------------
        # 5. Full Unified CP-SAT Model Variables & Hints
        # -------------------------------------------------------------
        X, Y, Z, Z_team, Z_any, W, unit_scheduled = self._build_team_and_placement_vars(
            cp,
            scheduling_units,
            days,
            periods,
            request.lunch_period,
            available_labs,
            effective_fixed_room,
            allow_partial=_allow_partial,
        )
        y_by_unit: Dict[str, List[Tuple[str, int, Any]]] = {}
        for (u_id, day, period), y_var in Y.items():
            y_by_unit.setdefault(u_id, []).append((day, period, y_var))

        if stage1_hints:
            for k, val in stage1_hints["Y"].items():
                if k in Y:
                    cp.AddHint(Y[k], val)
            for k, val in stage1_hints["Z_team"].items():
                if k in Z_team:
                    cp.AddHint(Z_team[k], val)
            for k, val in stage1_hints["X"].items():
                if k in X:
                    cp.AddHint(X[k], val)

        objective_groups: Dict[int, List[Any]] = {5: [], 6: [], 7: [], 8: []}

        # 5.1 Each full unit is mandatory; partial fallback may omit only an entire unit.
        for unit in scheduling_units:
            u_id = unit["id"]
            unit_slots = [y_var for _, _, y_var in y_by_unit.get(u_id, [])]
            cp.Add(sum(unit_slots) == unit_scheduled[u_id])

        lab_rotation_units: Dict[str, List[Dict[str, Any]]] = {}
        for unit in scheduling_units:
            if unit["is_lab"] and int(unit.get("required_batch_count", 1)) > 1:
                lab_rotation_units.setdefault(unit["subject"].id, []).append(unit)
        for rotation_units in lab_rotation_units.values():
            if len(rotation_units) > 1:
                first_scheduled = unit_scheduled[rotation_units[0]["id"]]
                for unit in rotation_units[1:]:
                    cp.Add(unit_scheduled[unit["id"]] == first_scheduled)

        # 5.1b Theory & Tutorial Subject Instructor Continuity
        non_lab_sub_ids = {u["subject"].id for u in scheduling_units if not u["is_lab"] and not u.get("is_common_event")}
        for s_id in non_lab_sub_ids:
            same_sub_units = [u for u in scheduling_units if u["subject"].id == s_id and not u["is_lab"] and not u.get("is_common_event")]
            if len(same_sub_units) >= 2:
                u_base = same_sub_units[0]["id"]
                for u_other in same_sub_units[1:]:
                    u_other_id = u_other["id"]
                    for f_id in same_sub_units[0]["candidate_faculty"]:
                        if (u_base, f_id) in Z_any and (u_other_id, f_id) in Z_any:
                            cp.Add(Z_any[(u_base, f_id)] == Z_any[(u_other_id, f_id)])

            # Integrated lab-theory subjects: include the assigned subject faculty among lab instructors
            lab_units_for_sub = [u for u in scheduling_units if u["subject"].id == s_id and u["is_lab"]]
            if same_sub_units and lab_units_for_sub:
                u_theory_id = same_sub_units[0]["id"]
                for lab_u in lab_units_for_sub:
                    for f_id in same_sub_units[0]["candidate_faculty"]:
                        if (u_theory_id, f_id) in Z_any and (lab_u["id"], f_id) in Z_any:
                            cp.Add(Z_any[(lab_u["id"], f_id)] >= Z_any[(u_theory_id, f_id)])

        # 5.2 Paired parallel lab synchronization
        for unit in scheduling_units:
            paired_id = unit.get("paired_with")
            if paired_id:
                u_id = unit["id"]
                for d in days:
                    for p in periods:
                        if (u_id, d, p) in Y and (paired_id, d, p) in Y:
                            cp.Add(Y[(u_id, d, p)] == Y[(paired_id, d, p)])

        # 5.3 Subject-day spacing: at most one theory lecture/day, at most one tutorial/day
        for s_id in non_lab_sub_ids:
            for d in days:
                lecture_day_vars = [
                    Y[(u["id"], d, p)]
                    for u in scheduling_units
                    if u["subject"].id == s_id and not u["is_lab"] and not u.get("is_tutorial") and not u.get("is_common_event")
                    for p in periods if (u["id"], d, p) in Y
                ]
                if lecture_day_vars:
                    cp.Add(sum(lecture_day_vars) <= 1)

                tutorial_day_vars = [
                    Y[(u["id"], d, p)]
                    for u in scheduling_units
                    if u["subject"].id == s_id and u.get("is_tutorial")
                    for p in periods if (u["id"], d, p) in Y
                ]
                if tutorial_day_vars:
                    cp.Add(sum(tutorial_day_vars) <= 1)

                if lecture_day_vars and tutorial_day_vars:
                    same_day_tut = cp.NewBoolVar(f"same_day_tut_{slug_name(s_id)}_{d}")
                    cp.Add(sum(lecture_day_vars) + sum(tutorial_day_vars) - 1 <= same_day_tut)
                    objective_groups[7].append(-10 * same_day_tut)

        # 5.4 Section & Batch Clash Prevention (+ period occupancy indicators for compactness!)
        section_period_occupied: Dict[Tuple[str, int], Any] = {}
        seen_section_clash_signatures: Set[Tuple[int, ...]] = set()
        for d in days:
            for p in periods:
                whole_class_vars, b1_vars, b2_vars = [], [], []
                for unit in scheduling_units:
                    u_id, dur, batch = unit["id"], unit["duration"], unit["batch"]
                    active_vars = [
                        Y[(u_id, d, p - st)]
                        for st in range(dur)
                        if (p - st) in periods and (u_id, d, p - st) in Y
                    ]
                    if not active_vars:
                        continue
                    if batch is None:
                        whole_class_vars.extend(active_vars)
                    elif batch == "B1":
                        b1_vars.extend(active_vars)
                    elif batch == "B2":
                        b2_vars.extend(active_vars)

                if whole_class_vars:
                    _add_unique_at_most_one(cp, whole_class_vars, seen_section_clash_signatures)
                    for wc in whole_class_vars:
                        for b1 in b1_vars:
                            _add_unique_at_most_one(cp, [wc, b1], seen_section_clash_signatures)
                        for b2 in b2_vars:
                            _add_unique_at_most_one(cp, [wc, b2], seen_section_clash_signatures)
                if b1_vars:
                    _add_unique_at_most_one(cp, b1_vars, seen_section_clash_signatures)
                if b2_vars:
                    _add_unique_at_most_one(cp, b2_vars, seen_section_clash_signatures)

                all_covering = whole_class_vars + b1_vars + b2_vars
                occ_var = cp.NewBoolVar(f"sec_occ_{d}_{p}")
                if not all_covering:
                    cp.Add(occ_var == 0)
                else:
                    for cv in all_covering:
                        cp.Add(occ_var >= cv)
                    cp.Add(occ_var <= sum(all_covering))
                section_period_occupied[(d, p)] = occ_var

        # 5.4b Hard Constraint: Every applicable working day (Monday-Friday) must have at least one class
        mandatory_non_empty_days = [
            d for d in days if d in ("MONDAY", "TUESDAY", "WEDNESDAY", "THURSDAY", "FRIDAY")
        ]
        for d in mandatory_non_empty_days:
            day_occ_vars = [section_period_occupied[(d, p)] for p in periods if (d, p) in section_period_occupied]
            if day_occ_vars:
                cp.Add(sum(day_occ_vars) >= 1)

        # 5.5 Faculty Double-Booking & Clash Prevention (Lead + Co-Faculty via W)
        faculty_period_active_vars: Dict[Tuple[str, str, int], Any] = {}
        for f_id in all_faculty_ids:
            for d in days:
                for p in periods:
                    active_terms = []
                    for unit in scheduling_units:
                        u_id, dur = unit["id"], unit["duration"]
                        for st in range(dur):
                            if (u_id, f_id, d, p - st) in W:
                                active_terms.append(W[(u_id, f_id, d, p - st)])
                    if not active_terms:
                        continue

                    act_indicator = cp.NewBoolVar(f"act_{slug_name(f_id)}_{d}_{p}")
                    cp.Add(act_indicator == sum(active_terms))
                    faculty_period_active_vars[(f_id, d, p)] = act_indicator

                    if (
                        merged_ext_faculty_busy.get((f_id, d, p))
                        or (f_id, d, p) in faculty_duty_blocked
                        or (f_id, d, p) in dean_locked_faculty_slots
                    ):
                        cp.Add(act_indicator == 0)
                    else:
                        cp.Add(act_indicator <= 1)

        # 5.6 Room & Laboratory Clash Prevention (including shared physical labs F103/F104 and F107/F108)
        all_venue_ids = {v_id for (_, _, _, v_id) in X.keys()}
        solver_labs_by_id = {l.id: l for l in available_labs}
        solver_rooms_by_id = {r.id: r for r in available_rooms}
        venue_ids_by_phys: Dict[str, List[str]] = {}
        for v_id in all_venue_ids:
            phys_key = get_physical_facility_key(
                v_id, labs_by_id=solver_labs_by_id, rooms_by_id=solver_rooms_by_id
            )
            venue_ids_by_phys.setdefault(phys_key, []).append(v_id)
        seen_venue_clash_signatures: Set[Tuple[int, ...]] = set()
        for phys_key, group_v_ids in venue_ids_by_phys.items():
            for d in days:
                for p in periods:
                    venue_active = []
                    for v_id in group_v_ids:
                        for unit in scheduling_units:
                            u_id, dur = unit["id"], unit["duration"]
                            for st in range(dur):
                                if (u_id, d, p - st, v_id) in X:
                                    venue_active.append(X[(u_id, d, p - st, v_id)])
                    if not venue_active:
                        continue
                    if external_venues_busy.get((phys_key, d, p)) or any(
                        external_venues_busy.get((v_id, d, p)) for v_id in group_v_ids
                    ):
                        cp.Add(sum(venue_active) == 0)
                    else:
                        _add_unique_at_most_one(cp, venue_active, seen_venue_clash_signatures)

        # 5.7 Faculty Workload Maximum Limit Enforcement (Lead + Co-Faculty combined via Z_any; effective half-hours)
        for f_id in all_faculty_ids:
            avail_cap_hh = int(round(faculty_available_capacity.get(f_id, 18.0) * 2))
            fac_teaching_workload = []
            for unit in scheduling_units:
                u_id = unit["id"]
                if (u_id, f_id) in Z_any:
                    eff_hh = int(round(compute_effective_session_workload(unit["duration"], unit["is_lab"]) * 2))
                    fac_teaching_workload.append(eff_hh * Z_any[(u_id, f_id)])
            if fac_teaching_workload:
                cp.Add(sum(fac_teaching_workload) <= avail_cap_hh)

        # 5.8 Hard Theory-Lab Adjacency Restriction (aggregated per faculty/day/period/lab_duration)
        lab_units = [u for u in scheduling_units if u["is_lab"]]
        non_lab_units = [u for u in scheduling_units if not u["is_lab"]]
        lab_units_by_dur: Dict[int, List[Dict[str, Any]]] = {}
        for u in lab_units:
            lab_units_by_dur.setdefault(int(u["duration"]), []).append(u)
        for f_id in all_faculty_ids:
            for d in days:
                for p in periods:
                    for lab_dur, dur_lab_units in lab_units_by_dur.items():
                        lab_vars = [
                            W[(u["id"], f_id, d, p)]
                            for u in dur_lab_units
                            if (u["id"], f_id, d, p) in W
                        ]
                        if not lab_vars:
                            continue
                        end_p = p + lab_dur - 1
                        for adj_p in (p - 1, p + lab_dur):
                            if adj_p in periods and (has_between_4_5_lunch or adj_p != request.lunch_period):
                                if has_between_4_5_lunch and ((end_p <= 4 and adj_p >= 5) or (adj_p <= 4 and p >= 5)):
                                    continue
                                th_adj = [
                                    W[(u["id"], f_id, d, adj_p - st)]
                                    for u in non_lab_units
                                    for st in range(int(u["duration"]))
                                    if (u["id"], f_id, d, adj_p - st) in W
                                ]
                                if th_adj:
                                    cp.Add(sum(lab_vars) + sum(th_adj) <= 1)

        # 5.9 Dean-Locked Institutional Slots Blocking
        for (l_day, l_p) in dean_locked_time_slots:
            for unit in scheduling_units:
                u_id, dur = unit["id"], unit["duration"]
                for st in range(dur):
                    if (u_id, l_day, l_p - st) in Y:
                        cp.Add(Y[(u_id, l_day, l_p - st)] == 0)

        # 5.10 Hard Daily Effective Workload Limit: Max 3 effective hours (6 half-hours) per faculty per day
        # Theory/tutorial/common = 2 half-hours (1.0h) per period; 2-period lab block = 2 half-hours (1.0h) counted once at start period.
        for f_id in all_faculty_ids:
            for d in days:
                ext_hh = fixed_daily_hh.get((f_id, d), 0)
                for p in periods:
                    b_val = merged_ext_faculty_busy.get((f_id, d, p))
                    if b_val == "LAB":
                        ext_hh += 1
                    elif b_val:
                        ext_hh += 2
                day_hh_terms = []
                for u in scheduling_units:
                    if not (u.get("required_faculty_count", 1) >= 1 and (u["id"], f_id) in Z_any):
                        continue
                    u_hh = int(round(compute_effective_session_workload(u["duration"], u["is_lab"]) * 2)) if u["is_lab"] else 2
                    for p in periods:
                        if (u["id"], f_id, d, p) in W:
                            day_hh_terms.append(u_hh * W[(u["id"], f_id, d, p)])
                if day_hh_terms:
                    cp.Add(sum(day_hh_terms) <= max(0, 6 - ext_hh))

        # -------------------------------------------------------------
        # 6. Priority-Aware Objectives & Configurable Soft Constraints
        # -------------------------------------------------------------
        # 6.1 Faculty Preference Optimization (default active even when soft_constraints=[])
        pref_rule = next((r for r in rules_list if r.get("rule_type") == "FACULTY_SUBJECT_PREFERENCES"), None)
        if not has_explicit_rules or pref_rule is None:
            pref_multiplier = 1.0
        elif pref_rule.get("is_enabled", True):
            w_val = float(pref_rule.get("weight", 15.0))
            pref_multiplier = max(0.0, w_val / 15.0) if w_val > 0.0 else 0.0
        else:
            pref_multiplier = 0.0

        if pref_multiplier > 0.0:
            for unit in scheduling_units:
                u_id = unit["id"]
                sub = unit["subject"]
                allotted_facs = unit.get("allotted_faculty_ids", [])
                for f_id in unit["candidate_faculty"]:
                    if (u_id, f_id) not in Z_any:
                        continue
                    z_var = Z_any[(u_id, f_id)]
                    pref_rank = faculty_subject_rank.get((f_id, sub.id))
                    is_allotted = f_id in allotted_facs
                    if is_allotted:
                        pref_bonus = 30 if pref_rank == 1 else (20 if pref_rank == 2 else (10 if pref_rank == 3 else (5 if pref_rank is not None else 0)))
                        reward = int((150 + pref_bonus) * pref_multiplier)
                    elif pref_rank == 1:
                        reward = int(100 * pref_multiplier)
                    elif pref_rank == 2:
                        reward = int(70 * pref_multiplier)
                    elif pref_rank == 3:
                        reward = int(40 * pref_multiplier)
                    elif pref_rank is not None and pref_rank > 3:
                        reward = int(30 * pref_multiplier)
                    else:
                        reward = int(5 * pref_multiplier)
                    if reward > 0:
                        objective_groups[5].append(reward * z_var)

        # 6.1b Credit-Based 4-Credit Subject Rule (enforce max 1 four-credit subject when alternatives exist, including external terms)
        four_credit_subs = [
            s for s in subjects
            if int(getattr(s, "credits", 0) or 0) >= 4 and not s.is_lab
        ]
        four_credit_exception_vars: Dict[str, Tuple[Any, int]] = {}
        local_4cr_ids = {s.id for s in four_credit_subs}
        if four_credit_subs:
            max_units_4cr = max(
                (
                    len([u for u in scheduling_units if u["subject"].id == s.id and not u["is_lab"]])
                    for s in four_credit_subs
                ),
                default=4,
            )
            four_credit_penalty = max(2500, (max_units_4cr * 250) + 500)
            for f_id in all_faculty_ids:
                f_slug = slug_name(f_id)
                ext_4cr_subs = (external_four_credit_faculty or {}).get(f_id, set()) - local_4cr_ids
                ext_4cr_count = len(ext_4cr_subs)
                teaches_4cr_vars = []
                for s in four_credit_subs:
                    s_units = [
                        u for u in scheduling_units
                        if u["subject"].id == s.id and not u["is_lab"] and (u["id"], f_id) in Z_any
                    ]
                    if not s_units:
                        continue
                    t_var = cp.NewBoolVar(f"t4cr_{f_slug}_{slug_name(s.id)}")
                    for u in s_units:
                        cp.Add(t_var >= Z_any[(u["id"], f_id)])
                    cp.Add(t_var <= sum(Z_any[(u["id"], f_id)] for u in s_units))
                    teaches_4cr_vars.append(t_var)
                if teaches_4cr_vars and (len(teaches_4cr_vars) + ext_4cr_count >= 2):
                    extra_4cr = cp.NewIntVar(0, len(teaches_4cr_vars) + ext_4cr_count, f"extra4cr_{f_slug}")
                    cp.Add(extra_4cr >= sum(teaches_4cr_vars) + ext_4cr_count - 1)
                    objective_groups[5].append(-four_credit_penalty * extra_4cr)
                    four_credit_exception_vars[f_id] = (extra_4cr, ext_4cr_count)

        # 6.1c Soft Designation Target Alignment (non-compulsory goal up to designation soft min)
        for f_id in all_faculty_ids:
            prof = effective_faculty_profiles.get(f_id)
            desig = getattr(prof, "designation", None) if prof else None
            soft_min, _ = get_designation_soft_target_range(getattr(desig, "value", str(desig or "")))
            fac_wl_terms = []
            for unit in scheduling_units:
                u_id = unit["id"]
                if (u_id, f_id) in Z_any:
                    eff_hh = int(round(compute_effective_session_workload(unit["duration"], unit["is_lab"]) * 2))
                    fac_wl_terms.append(eff_hh * Z_any[(u_id, f_id)])
            if fac_wl_terms and soft_min > 0:
                target_hh = soft_min * 2
                achieved_hh = cp.NewIntVar(0, target_hh, f"tgt_{slug_name(f_id)}")
                cp.Add(achieved_hh <= sum(fac_wl_terms))
                objective_groups[8].append(achieved_hh)

        # 6.2 Avoid Continuous Classes (3+ consecutive) & Faculty Break Preference
        cont_rule = next((r for r in active_soft_rules if r.get("rule_type") == "AVOID_CONTINUOUS_CLASSES"), None)
        break_rule = next((r for r in active_soft_rules if r.get("rule_type") == "FACULTY_BREAK_PREFERENCE"), None)

        if cont_rule and int(cont_rule.get("weight", 10.0)) > 0:
            cont_weight = int(cont_rule.get("weight", 10.0))
            for f_id in all_faculty_ids:
                f_slug = slug_name(f_id)
                for d in days:
                    for p in periods:
                        p1, p2 = p + 1, p + 2
                        if (
                            p1 in periods and p2 in periods
                            and (f_id, d, p) in faculty_period_active_vars
                            and (f_id, d, p1) in faculty_period_active_vars
                            and (f_id, d, p2) in faculty_period_active_vars
                        ):
                            is_3 = cp.NewBoolVar(f"cont3_{f_slug}_{d}_{p}")
                            cp.Add(
                                faculty_period_active_vars[(f_id, d, p)]
                                + faculty_period_active_vars[(f_id, d, p1)]
                                + faculty_period_active_vars[(f_id, d, p2)]
                                - 2 <= is_3
                            )
                            objective_groups[7].append(-cont_weight * is_3)

        break_weight = 0
        if break_rule and int(break_rule.get("weight", 6.0)) > 0:
            break_weight = int(break_rule.get("weight", 6.0))
        elif cont_rule and int(cont_rule.get("weight", 0.0)) > 0:
            break_weight = max(1, int(int(cont_rule.get("weight", 8.0)) * 0.25))

        if break_weight > 0:
            for f_id in all_faculty_ids:
                f_slug = slug_name(f_id)
                for d in days:
                    for p in periods:
                        p1 = p + 1
                        if (
                            p1 in periods
                            and (f_id, d, p) in faculty_period_active_vars
                            and (f_id, d, p1) in faculty_period_active_vars
                        ):
                            same_lab_cont = [
                                W[(u["id"], f_id, d, p)]
                                for u in scheduling_units
                                if u["is_lab"] and u["duration"] == 2 and (u["id"], f_id, d, p) in W
                            ]
                            is_pair = cp.NewBoolVar(f"pair_{f_slug}_{d}_{p}")
                            cp.Add(
                                faculty_period_active_vars[(f_id, d, p)]
                                + faculty_period_active_vars[(f_id, d, p1)]
                                - sum(same_lab_cont) - 1 <= is_pair
                            )
                            objective_groups[7].append(-break_weight * is_pair)

        # 6.3 Prefer End of Day Free Periods (Periods 6 & 7)
        end_rule = next((r for r in active_soft_rules if r.get("rule_type") == "PREFER_END_OF_DAY_FREE"), None)
        if end_rule and int(end_rule.get("weight", 6.0)) > 0:
            end_weight = int(end_rule.get("weight", 6.0))
            free_targets = end_rule.get("parameters", {}).get("free_periods") or [6, 7]
            for f_id in all_faculty_ids:
                for d in days:
                    for late_p in free_targets:
                        if late_p in periods and (f_id, d, late_p) in faculty_period_active_vars:
                            act_var = faculty_period_active_vars[(f_id, d, late_p)]
                            is_free = cp.NewBoolVar(f"free_{slug_name(f_id)}_{d}_{late_p}")
                            cp.Add(act_var == 0).OnlyEnforceIf(is_free)
                            cp.Add(act_var >= 1).OnlyEnforceIf(is_free.Not())
                            objective_groups[8].append(end_weight * is_free)

        # 6.4 Prefer Morning Theory Sessions (Periods 1, 2, 3)
        morning_rule = next((r for r in active_soft_rules if r.get("rule_type") == "PREFER_MORNING_THEORY"), None)
        if morning_rule and int(morning_rule.get("weight", 4.0)) > 0:
            morning_weight = int(morning_rule.get("weight", 4.0))
            morning_periods = morning_rule.get("parameters", {}).get("morning_periods") or [1, 2, 3]
            for unit in scheduling_units:
                if unit.get("unit_kind") == "THEORY":
                    u_id = unit["id"]
                    for d in days:
                        for p in morning_periods:
                            if (u_id, d, p) in Y:
                                objective_groups[6].append(morning_weight * Y[(u_id, d, p)])

        # 6.5 Prefer Afternoon Practical Sessions
        if aft_rule and aft_rule.get("is_enabled", True) and int(aft_rule.get("weight", 5.0)) > 0:
            afternoon_weight = int(aft_rule.get("weight", 5.0))
            for unit in scheduling_units:
                if unit["is_lab"]:
                    u_id = unit["id"]
                    for d in days:
                        for p in afternoon_periods:
                            if (u_id, d, p) in Y:
                                objective_groups[6].append(afternoon_weight * Y[(u_id, d, p)])

        # 6.6 Avoid Repeated Subject on Same Day
        repeat_rule = next((r for r in active_soft_rules if r.get("rule_type") == "AVOID_REPEATED_SUBJECT_SAME_DAY"), None)
        if repeat_rule and int(repeat_rule.get("weight", 8.0)) > 0:
            repeat_penalty = int(repeat_rule.get("weight", 8.0))
            for s in subjects:
                th_units = [u for u in scheduling_units if u["subject"].id == s.id and not u["is_lab"] and not u.get("is_common_event")]
                lab_units = [u for u in scheduling_units if u["subject"].id == s.id and u["is_lab"]]
                if th_units and lab_units:
                    for d in days:
                        th_vars = [Y[(u["id"], d, p)] for u in th_units for p in periods if (u["id"], d, p) in Y]
                        lab_vars = [Y[(u["id"], d, p)] for u in lab_units for p in periods if (u["id"], d, p) in Y]
                        if th_vars and lab_vars:
                            has_rep = cp.NewBoolVar(f"rep_{slug_name(s.id)}_{d}")
                            cp.Add(sum(th_vars) + sum(lab_vars) - 1 <= has_rep)
                            objective_groups[7].append(-repeat_penalty * has_rep)

        # 6.7 Even Weekly Subject Distribution
        dist_rule = next((r for r in active_soft_rules if r.get("rule_type") == "EVEN_WEEKLY_DISTRIBUTION"), None)
        if dist_rule and int(dist_rule.get("weight", 8.0)) > 0:
            dist_weight = int(dist_rule.get("weight", 8.0))
            for s in subjects:
                sub_th_units = [u for u in scheduling_units if u["subject"].id == s.id and u.get("unit_kind") == "THEORY"]
                if len(sub_th_units) >= 2:
                    for d in days:
                        th_day_vars = [Y[(u["id"], d, p)] for u in sub_th_units for p in periods if (u["id"], d, p) in Y]
                        if th_day_vars:
                            day_used = cp.NewBoolVar(f"dist_{slug_name(s.id)}_{d}")
                            cp.Add(sum(th_day_vars) == day_used)
                            objective_groups[7].append(dist_weight * day_used)

        # 6.8 Theory-Lab Separation Preference (aggregated indicator per faculty/day/period/lab_duration)
        sep_rule = next((r for r in active_soft_rules if r.get("rule_type") == "THEORY_LAB_SEPARATION"), None)
        if sep_rule and int(sep_rule.get("weight", 6.0)) > 0:
            sep_penalty = int(sep_rule.get("weight", 6.0))
            for f_id in all_faculty_ids:
                for d in days:
                    for p in periods:
                        for lab_dur, dur_lab_units in lab_units_by_dur.items():
                            lab_vars = [
                                W[(u["id"], f_id, d, p)]
                                for u in dur_lab_units
                                if (u["id"], f_id, d, p) in W
                            ]
                            if not lab_vars:
                                continue
                            end_p = p + lab_dur - 1
                            for buffer_p in (p - 2, p + lab_dur + 1):
                                if buffer_p in periods and (has_between_4_5_lunch or buffer_p != request.lunch_period):
                                    if has_between_4_5_lunch and ((end_p <= 4 and buffer_p >= 5) or (buffer_p <= 4 and p >= 5)):
                                        continue
                                    th_buf = [
                                        W[(u["id"], f_id, d, buffer_p - st)]
                                        for u in non_lab_units
                                        for st in range(int(u["duration"]))
                                        if (u["id"], f_id, d, buffer_p - st) in W
                                    ]
                                    if th_buf:
                                        is_buf = cp.NewBoolVar(f"buf_{slug_name(f_id)}_{d}_{p}_{lab_dur}_{buffer_p}")
                                        cp.Add(sum(lab_vars) + sum(th_buf) - 1 <= is_buf)
                                        objective_groups[7].append(-sep_penalty * is_buf)

        # 6.9 Subject Suitability
        suit_rule = next((r for r in active_soft_rules if r.get("rule_type") == "SUBJECT_SUITABILITY"), None)
        if suit_rule and int(suit_rule.get("weight", 4.0)) > 0:
            suit_weight = int(suit_rule.get("weight", 4.0))
            for unit in scheduling_units:
                u_id = unit["id"]
                sub_dept = getattr(unit["subject"], "department_id", None)
                for f_id in unit["candidate_faculty"]:
                    if (u_id, f_id) in Z_any:
                        prof = effective_faculty_profiles.get(f_id)
                        p_dept = getattr(prof, "department_id", None) if prof else None
                        if sub_dept and p_dept == sub_dept:
                            objective_groups[5].append(suit_weight * Z_any[(u_id, f_id)])

        # 6.10 PART B — True Internal Gap Prevention ("No Middle Free Periods")
        # Distinguishes internal gaps (between first and last class of a day) vs trailing unused periods.
        gap_rule = next((r for r in rules_list if r.get("rule_type") == "AVOID_GAPS_SPREAD"), None)
        if gap_rule is None:
            # Built-in default active unless explicitly disabled
            gap_enabled = True
            gap_weight = 6.0
        else:
            gap_enabled = bool(gap_rule.get("is_enabled", True) and float(gap_rule.get("weight", 0.0)) > 0.0)
            gap_weight = float(gap_rule.get("weight", 6.0)) if gap_enabled else 0.0

        if gap_enabled and periods:
            internal_gap_penalty = max(45, int(gap_weight * 8))
            trailing_free_bonus = 4
            # Preserve compactness preference toward early half when rule enabled
            early_bonus = max(1, int(gap_weight * 0.5))
            non_tutorial_unit_ids = {
                unit["id"] for unit in scheduling_units if not unit.get("is_tutorial")
            }
            for (u, d, p), var in Y.items():
                if p <= 4 and u in non_tutorial_unit_ids:
                    objective_groups[7].append(early_bonus * var)

            for d in days:
                n_p = len(periods)
                prefix_vars: List[Any] = []
                suffix_vars: List[Any] = [None] * n_p

                # Build prefix_has_class[idx]
                for idx, p in enumerate(periods):
                    occ = section_period_occupied[(d, p)]
                    pref = cp.NewBoolVar(f"pref_{d}_{p}")
                    if idx == 0:
                        cp.Add(pref == occ)
                    else:
                        prev_pref = prefix_vars[idx - 1]
                        cp.Add(pref >= occ)
                        cp.Add(pref >= prev_pref)
                        cp.Add(pref <= occ + prev_pref)
                    prefix_vars.append(pref)

                # Build suffix_has_class[idx]
                for idx in range(n_p - 1, -1, -1):
                    p = periods[idx]
                    occ = section_period_occupied[(d, p)]
                    suf = cp.NewBoolVar(f"suf_{d}_{p}")
                    if idx == n_p - 1:
                        cp.Add(suf == occ)
                    else:
                        next_suf = suffix_vars[idx + 1]
                        cp.Add(suf >= occ)
                        cp.Add(suf >= next_suf)
                        cp.Add(suf <= occ + next_suf)
                    suffix_vars[idx] = suf

                # Penalize leading & internal gaps; reward shifting unused periods to end of day
                day_used = suffix_vars[0]
                for idx, p in enumerate(periods):
                    occ = section_period_occupied[(d, p)]
                    pref = prefix_vars[idx]
                    suf = suffix_vars[idx]

                    # Internal middle free period: prefix=1 AND suffix=1 AND occ=0 -> heavy penalty
                    is_int_gap = cp.NewBoolVar(f"igap_{d}_{p}")
                    cp.Add(pref + suf - occ - 1 <= is_int_gap)
                    objective_groups[7].append(-internal_gap_penalty * is_int_gap)

                    # Leading free period before first class of non-empty day: (day_used - pref) == 1
                    objective_groups[7].append(-internal_gap_penalty * (day_used - pref))

                    # Trailing unused period at end of day (suffix == 0) gets linear bonus (never forced)
                    objective_groups[7].append(trailing_free_bonus * (1 - suf))

        # 6.11 Priority 4 — Tutorials & Unpinned NSS Late-Period Preference (lower priority than gap compactness)
        for unit in scheduling_units:
            u_id = unit["id"]
            tier = unit.get("priority_tier", 3)
            if unit.get("is_tutorial") or (tier == 2 and not unit.get("is_common_event") and unit.get("unit_kind") == "NSS"):
                for _, p, var in y_by_unit.get(u_id, []):
                    objective_groups[8].append((3 * p) * var)

        # 6.12 Baseline Priority Placement Tie-Breakers (Priority 1 > 2 > 3 > 4)
        for unit in scheduling_units:
            u_id = unit["id"]
            tier = unit.get("priority_tier", 3)
            tier_bonus = 6 if tier == 1 else (4 if tier == 2 else (2 if tier == 3 else 1))
            for _, _, var in y_by_unit.get(u_id, []):
                objective_groups[6].append(tier_bonus * var)

        objective_layers: Dict[str, List[Any]] = {
            "coverage_hours": [
                unit["duration"] * unit_scheduled[unit["id"]]
                for unit in scheduling_units
            ] if _allow_partial else [],
            "complete_lab_and_common_units": [
                unit_scheduled[unit["id"]]
                for unit in scheduling_units
                if unit["is_lab"] or unit.get("is_common_event")
            ] if _allow_partial else [],
            "scheduled_session_count": list(unit_scheduled.values()) if _allow_partial else [],
            "faculty_preferences_and_suitability": objective_groups[5],
            "preferred_venues_and_times": objective_groups[6],
            "gaps_and_consecutive_teaching": objective_groups[7],
            "end_of_day_free_periods": objective_groups[8],
        }
        objective_weights: Dict[str, int] = {}
        lower_priority_range = 0
        combined_objective: Any = 0
        max_objective_range = (1 << 62) - 1

        for layer_name in reversed(objective_layers):
            terms = objective_layers[layer_name]
            if not terms:
                continue
            layer_expression = sum(terms)
            cp.Maximize(layer_expression)
            objective_proto = cp.Proto().objective
            layer_range = 0
            for variable_index, coefficient in zip(objective_proto.vars, objective_proto.coeffs):
                domain = cp.Proto().variables[variable_index].domain
                variable_range = int(domain[-1]) - int(domain[0])
                layer_range += abs(int(coefficient)) * variable_range

            layer_weight = lower_priority_range + 1
            weighted_range = layer_weight * layer_range
            if lower_priority_range + weighted_range > max_objective_range:
                raise ValueError(
                    "The timetable objective exceeds CP-SAT's safe integer range; "
                    "generation was stopped without relaxing constraints."
                )
            objective_weights[layer_name] = layer_weight
            combined_objective += layer_weight * layer_expression
            lower_priority_range += weighted_range

        if objective_weights:
            cp.Maximize(combined_objective)

        # -------------------------------------------------------------
        # 7. Solve Unified CP-SAT Model
        # -------------------------------------------------------------
        solver = cp_model.CpSolver()
        shared_budget_elapsed = time.perf_counter() - shared_budget_start
        remaining_solver_time = max(0.0, solve_deadline - time.perf_counter())
        full_model_time = remaining_solver_time
        if remaining_solver_time > 0.01:
            solver.parameters.max_time_in_seconds = full_model_time
        available_workers = min(8, max(1, os.cpu_count() or 2))
        solver.parameters.num_workers = (
            available_workers if len(cp.Proto().variables) >= 600 else 1
        )
        solver.parameters.relative_gap_limit = 0.02

        class _BoundedRefinementCallback(cp_model.CpSolverSolutionCallback):
            def __init__(
                self,
                cp_solver: cp_model.CpSolver,
                stall_window_s: float,
                max_refine_s: float,
            ) -> None:
                super().__init__()
                self._cp_solver = cp_solver
                self._stall_window_s = stall_window_s
                self._max_refine_s = max_refine_s
                self._lock = threading.Lock()
                self._best_obj: Optional[float] = None
                self._stall_timer: Optional[threading.Timer] = None
                self._max_timer: Optional[threading.Timer] = None
                self._stopped = False

            def _trigger_stop(self) -> None:
                with self._lock:
                    if self._stopped:
                        return
                    self._stopped = True
                self._cp_solver.stop_search()

            def _arm_stall_timer(self) -> None:
                if self._stall_timer is not None:
                    self._stall_timer.cancel()
                t = threading.Timer(self._stall_window_s, self._trigger_stop)
                t.daemon = True
                t.start()
                self._stall_timer = t

            def cancel_timers(self) -> None:
                with self._lock:
                    self._stopped = True
                    if self._stall_timer is not None:
                        self._stall_timer.cancel()
                        self._stall_timer = None
                    if self._max_timer is not None:
                        self._max_timer.cancel()
                        self._max_timer = None

            def on_solution_callback(self) -> None:
                obj = self.ObjectiveValue()
                with self._lock:
                    if self._stopped:
                        return
                    if self._best_obj is None:
                        self._best_obj = obj
                        max_t = threading.Timer(self._max_refine_s, self._trigger_stop)
                        max_t.daemon = True
                        max_t.start()
                        self._max_timer = max_t
                        self._arm_stall_timer()
                        return
                    if obj > self._best_obj + 1e-6:
                        self._best_obj = obj
                        self._arm_stall_timer()

        model_build_ms = round((time.perf_counter() - t_model_build_start) * 1000.0, 2)
        t_cpsat_start = time.perf_counter()
        if remaining_solver_time > 0.01:
            stall_s = min(2.0, remaining_solver_time * 0.30)
            refine_s = min(4.0, remaining_solver_time * 0.55)
            cb = _BoundedRefinementCallback(
                cp_solver=solver,
                stall_window_s=stall_s,
                max_refine_s=refine_s,
            )
            try:
                status = solver.Solve(cp, cb)
            finally:
                cb.cancel_timers()
            status_name = solver.StatusName(status)
        else:
            status = cp_model.UNKNOWN
            status_name = "UNKNOWN"
        cpsat_solve_ms = round((time.perf_counter() - t_cpsat_start) * 1000.0, 2)
        logger.info(
            "CP-SAT Solve finished: timetable_id=%s status=%s vars=%d model_build_ms=%.2f cpsat_solve_ms=%.2f",
            timetable_id, status_name, len(cp.Proto().variables), model_build_ms, cpsat_solve_ms,
        )

        if status not in (cp_model.OPTIMAL, cp_model.FEASIBLE):
            if status == cp_model.INFEASIBLE and not _use_full_pool and not _allow_partial:
                retry_budget = max(0.0, solve_deadline - time.perf_counter())
                if retry_budget > 0.1:
                    return self.solve(
                        request=request,
                        subjects=subjects,
                        allotments=allotments,
                        faculty_profiles=faculty_profiles,
                        rooms=rooms,
                        labs=labs,
                        institutional_locked_slots=institutional_locked_slots,
                        external_faculty_busy=external_faculty_busy,
                        external_rooms_busy=external_rooms_busy,
                        external_labs_busy=external_labs_busy,
                        faculty_preferences=faculty_preferences,
                        fixed_classroom=fixed_classroom,
                        soft_constraints=soft_constraints,
                        institutional_duties=institutional_duties,
                        common_events=common_events,
                        external_four_credit_faculty=external_four_credit_faculty,
                        _allow_partial=False,
                        _deadline=solve_deadline,
                        _use_full_pool=True,
                    )
            if status == cp_model.INFEASIBLE and not _allow_partial:
                partial_budget = max(0.0, solve_deadline - time.perf_counter())
                if partial_budget > 0.05:
                    partial_response = self.solve(
                        request=request,
                        subjects=subjects,
                        allotments=allotments,
                        faculty_profiles=faculty_profiles,
                        rooms=rooms,
                        labs=labs,
                        institutional_locked_slots=institutional_locked_slots,
                        external_faculty_busy=external_faculty_busy,
                        external_rooms_busy=external_rooms_busy,
                        external_labs_busy=external_labs_busy,
                        faculty_preferences=faculty_preferences,
                        fixed_classroom=fixed_classroom,
                        soft_constraints=soft_constraints,
                        institutional_duties=institutional_duties,
                        common_events=common_events,
                        _allow_partial=True,
                        _deadline=solve_deadline,
                    )
                    partial_response.diagnostics = partial_response.diagnostics or {}
                    partial_response.diagnostics["fallback_from_complete_solver_status"] = status_name
                    partial_response.diagnostics["partial_fallback_attempted"] = True
                    if partial_response.status in ("OPTIMAL", "FEASIBLE"):
                        return partial_response

            solver_message = {
                "UNKNOWN": (
                    "CP-SAT found no solution before the available time expired; "
                    "feasibility remains unknown."
                ),
                "INFEASIBLE": (
                    "CP-SAT proved that the full model has no solution under the "
                    "current mandatory constraints."
                ),
                "MODEL_INVALID": (
                    "CP-SAT rejected the generated model as invalid; this is a "
                    "model/input error, not a proof of infeasibility."
                ),
            }.get(status_name, f"CP-SAT returned {status_name} without a solution.")
            diagnostics = {
                "status": status_name,
                "solver_message": solver_message,
                "max_time_seconds": configured_total_time,
                "main_model_time_seconds": full_model_time,
                "shared_budget_elapsed_before_main_solve_seconds": shared_budget_elapsed,
                "precheck_status": stage1_status,
                "precheck_time_limit_seconds": stage1_budget,
                "precheck_time_seconds": precheck_elapsed,
                "precheck_diagnostic": stage1_err,
                "fallback_attempt": "FULL_MODEL",
                "attempted_full_model": True,
                "partial_fallback_attempted": bool(status == cp_model.INFEASIBLE and not _allow_partial),
                "num_workers": solver.parameters.num_workers,
                "objective_priority_weights": objective_weights,
                "scheduling_units_count": len(scheduling_units),
                "available_rooms_count": len(available_rooms),
                "available_labs_count": len(available_labs),
                "relevant_faculty_count": len(all_faculty_ids),
                "unsatisfied_reasons": (
                    [
                        "A conflict exists among mandatory faculty, venue, batch, workload, or time constraints.",
                        *(
                            ["Every applicable working day (Monday–Friday) must contain at least one scheduled teaching placement."]
                            if mandatory_non_empty_days
                            else []
                        ),
                        "CP-SAT did not compute an unsatisfiable core identifying a single responsible requirement.",
                    ]
                    if status_name == "INFEASIBLE"
                    else []
                ),
                "notes": engine_notes,
            }
            return TimetableGenerationResponse(
                status=status_name,
                timetable_id=timetable_id,
                slots_generated=0,
                slots=[],
                diagnostics=diagnostics,
                validation_messages=[solver_message],
            )

        # -------------------------------------------------------------
        # 8. Extract Slots, Team Assignments & Factual Explanations
        # -------------------------------------------------------------
        generated_slots: List[Dict[str, Any]] = list(locked_slots_generated)
        assignment_explanations: List[Dict[str, Any]] = []
        subject_assigned_hours: Dict[str, int] = {}

        # Track per-faculty hours assigned in this solve for accurate before/after workloads
        faculty_added_hours: Dict[str, float] = {f_id: 0.0 for f_id in all_faculty_ids}
        unit_chosen_team: Dict[str, List[str]] = {}
        unit_chosen_slot: Dict[str, Tuple[str, int]] = {}

        for unit in scheduling_units:
            u_id = unit["id"]
            cand_facs = unit["candidate_faculty"]
            req_team = int(unit.get("required_faculty_count", 1) or 0)
            chosen_team: List[str] = []

            if req_team >= 1 and cand_facs:
                for k in range(req_team):
                    picked = None
                    for f_id in cand_facs:
                        if (u_id, k, f_id) in Z_team and solver.Value(Z_team[(u_id, k, f_id)]) == 1:
                            picked = f_id
                            break
                    if picked:
                        chosen_team.append(picked)
                        faculty_added_hours[picked] = faculty_added_hours.get(picked, 0.0) + compute_effective_session_workload(unit["duration"], unit["is_lab"])

            unit_chosen_team[u_id] = chosen_team
            for day, period, var in y_by_unit.get(u_id, []):
                if solver.Value(var) == 1:
                    unit_chosen_slot[u_id] = (day, period)
                    break

        unscheduled_sessions: List[Dict[str, Any]] = []
        unscheduled_reasons: List[str] = []
        for unit in scheduling_units:
            u_id = unit["id"]
            if u_id in unit_chosen_slot:
                continue

            sub = unit["subject"]
            candidates = unit["candidate_faculty"]
            required_team = int(unit.get("required_faculty_count", 1) or 0)
            suitable_labs = [
                lab for lab in available_labs
                if lab.capacity >= int(unit.get("student_count", request.student_count or 60))
            ] if unit["is_lab"] else []
            if required_team and not candidates:
                reason = "No eligible faculty candidate is available for this required session."
            elif required_team and len(candidates) < required_team:
                reason = (
                    f"{len(candidates)} eligible faculty candidate(s) are available, "
                    f"but the session requires a team of {required_team}."
                )
            elif unit["is_lab"] and not suitable_labs:
                reason = "No available laboratory has sufficient capacity for this session."
            elif not y_by_unit.get(u_id):
                reason = (
                    "No feasible period window is available under the configured working days, "
                    "periods, and lunch break."
                )
            else:
                reason = (
                    "Unresolved solver conflict: no placement was selected while preserving "
                    "all mandatory scheduling constraints."
                )

            unscheduled_reasons.append(f"{sub.course_name}: {reason}")
            unscheduled_sessions.append({
                "unit_id": u_id,
                "subject_id": sub.id,
                "subject_code": getattr(sub, "code", None) or getattr(sub, "course_code", None),
                "subject_name": getattr(sub, "course_name", None) or getattr(sub, "title", None),
                "section": request.section,
                "required_duration": int(unit["duration"]),
                "batch": unit.get("batch"),
                "event_id": unit.get("common_event_id"),
                "event_type": unit.get("common_event_type"),
                "session_group": unit.get("session_group"),
                "required_faculty_count": required_team,
                "reason": reason,
            })

        # Compute factual per-unit / subject explanations including rejected alternatives
        for unit in scheduling_units:
            u_id = unit["id"]
            if u_id not in unit_chosen_slot:
                continue
            sub = unit["subject"]
            chosen_team = unit_chosen_team.get(u_id, [])
            selected_fac_id = chosen_team[0] if chosen_team else None
            co_facs = chosen_team[1:] if len(chosen_team) > 1 else unit.get("pre_co_faculty_ids", [])
            allotted_facs = unit.get("allotted_faculty_ids", [])

            fac_prof = effective_faculty_profiles.get(selected_fac_id) if selected_fac_id else None
            fac_name = fac_prof.name if fac_prof else (selected_fac_id or "Institutional Coordinator")

            pref_rank = faculty_subject_rank.get((selected_fac_id, sub.id)) if selected_fac_id else None
            is_allotted = selected_fac_id in allotted_facs if selected_fac_id else False

            if unit.get("is_common_event"):
                asgn_type = "COMMON_EVENT"
                is_fallback = False
                reason = f"Assigned per synchronized institutional common event '{unit.get('common_event_id')}'"
            elif is_allotted and pref_rank is not None:
                asgn_type = "ORIGINAL_ALLOTMENT_AND_PREFERENCE"
                is_fallback = False
                reason = f"Assigned to allotted faculty '{fac_name}' matching Rank {pref_rank} preference"
            elif pref_rank is not None:
                asgn_type = "PREFERENCE"
                is_fallback = False
                reason = f"Assigned based on Rank {pref_rank} faculty preference"
            elif is_allotted:
                asgn_type = "ORIGINAL_ALLOTMENT"
                is_fallback = False
                reason = f"Assigned to pre-allotted faculty '{fac_name}'"
            else:
                asgn_type = "FALLBACK"
                is_fallback = True
                reason = f"Assigned eligible fallback faculty '{fac_name}' (pre-allotted/higher-ranked candidates unavailable or constrained)"

            # Build real rejected candidates list from solver facts & eligibility checks
            placed_day, placed_p = unit_chosen_slot.get(u_id, ("MONDAY", 1))
            rejected_list = list(eligibility_rejections.get(sub.id, []))
            for cand_id in unit["candidate_faculty"]:
                if cand_id in chosen_team:
                    continue
                c_prof = effective_faculty_profiles.get(cand_id)
                c_name = c_prof.name if c_prof else cand_id
                # Determine concrete reason why cand_id was not selected over chosen_team
                busy_at_slot = any(
                    merged_ext_faculty_busy.get((cand_id, placed_day, placed_p + st))
                    or (cand_id, placed_day, placed_p + st) in faculty_duty_blocked
                    for st in range(unit["duration"])
                )
                rem_cap = faculty_available_capacity.get(cand_id, 18)
                used_in_solve = faculty_added_hours.get(cand_id, 0)
                if rem_cap < used_in_solve + unit["duration"]:
                    rej_reason = f"Weekly workload capacity limit ({faculty_max_hours.get(cand_id, 18)}h) would be exceeded"
                elif busy_at_slot:
                    rej_reason = f"External teaching or institutional duty commitment on {placed_day} Period {placed_p}"
                elif faculty_subject_rank.get((cand_id, sub.id), 999) > faculty_subject_rank.get((selected_fac_id or "", sub.id), 999):
                    rej_reason = f"Outranked by faculty with higher preference priority ({faculty_subject_rank.get((selected_fac_id or '', sub.id))})"
                elif cand_id not in allotted_facs and is_allotted:
                    rej_reason = "Not pre-allotted; section retained allotted faculty"
                else:
                    rej_reason = "Lower composite CP-SAT optimization utility across preferences, clashes, and adjacency"
                rejected_list.append({
                    "faculty_id": cand_id,
                    "faculty_name": c_name,
                    "reason": rej_reason,
                })

            wl_before = (
                (external_faculty_hours.get(selected_fac_id, 0) + int(faculty_duty_hours.get(selected_fac_id, 0.0)))
                if selected_fac_id else 0
            )
            wl_after = wl_before + faculty_added_hours.get(selected_fac_id or "", 0)
            fac_max_h = faculty_max_hours.get(selected_fac_id or "", 18) if selected_fac_id else 0

            team_roles = []
            for idx_m, fid_m in enumerate(chosen_team):
                m_prof = effective_faculty_profiles.get(fid_m)
                team_roles.append({
                    "faculty_id": fid_m,
                    "faculty_name": m_prof.name if m_prof else fid_m,
                    "role": "LEAD" if idx_m == 0 else f"CO_FACULTY_{idx_m}",
                })

            assignment_explanations.append({
                "unit_id": u_id,
                "unit_kind": unit.get("unit_kind"),
                "priority_tier": unit.get("priority_tier"),
                "subject_id": sub.id,
                "subject_code": getattr(sub, "code", None) or getattr(sub, "course_code", None),
                "subject_name": getattr(sub, "course_name", None) or getattr(sub, "title", None),
                "selected_faculty_id": selected_fac_id,
                "selected_faculty_name": fac_name,
                "role": "LEAD" if len(chosen_team) <= 1 else "LEAD_AND_CO_FACULTY",
                "team": team_roles,
                "is_originally_allotted": is_allotted,
                "preference_rank": pref_rank,
                "assignment_type": asgn_type,
                "eligibility_status": "ELIGIBLE" if selected_fac_id else "INSTITUTIONAL_UNASSIGNED",
                "availability_status": "AVAILABLE",
                "workload_before_hours": wl_before,
                "workload_after_hours": wl_after,
                "max_weekly_hours": fac_max_h,
                "is_fallback": is_fallback,
                "reason": reason,
                "rejected_candidates": rejected_list,
            })

            # Extract slot placements
            is_lab = unit["is_lab"]
            dur = unit["duration"]
            batch = unit["batch"]
            b_size = unit["student_count"]
            if u_id in unit_chosen_slot:
                d, p = unit_chosen_slot[u_id]
                assigned_room = None
                assigned_lab = None
                is_external = False
                for (x_u, x_d, x_p, v_id), x_var in X.items():
                    if x_u == u_id and x_d == d and x_p == p and solver.Value(x_var) == 1:
                        if is_lab:
                            assigned_lab = v_id
                            matching_lab = next((l for l in available_labs if l.id == v_id), None)
                            if matching_lab and matching_lab.is_external:
                                is_external = True
                        else:
                            assigned_room = v_id or effective_fixed_room.id
                        break

                sess_id = unit.get("common_event_id") or f"sess_{u_id}_{d}_{p}"
                for offset in range(dur):
                    slot_p = p + offset
                    start_h = 8 + slot_p
                    end_h = 9 + slot_p
                    is_tut = bool(unit.get("is_tutorial", False))
                    if is_lab:
                        sess_type = "LAB"
                    elif unit.get("common_event_type"):
                        sess_type = unit["common_event_type"]
                    elif is_tut:
                        sess_type = "TUTORIAL"
                    else:
                        sess_type = "THEORY"

                    slot_dict = {
                        "id": f"slot_{timetable_id}_{d.lower()}_{slot_p}_{slug_name(u_id)}",
                        "timetable_id": timetable_id,
                        "day": d,
                        "slot_number": slot_p,
                        "period": slot_p,
                        "start_time": f"{start_h:02d}:00",
                        "end_time": f"{end_h:02d}:00",
                        "subject_id": sub.id,
                        "scheduling_unit_id": u_id,
                        "subject_code": getattr(sub, "code", None) or getattr(sub, "course_code", None),
                        "subject_name": getattr(sub, "course_name", None) or getattr(sub, "title", None),
                        "faculty_id": selected_fac_id,
                        "faculty_name": fac_name,
                        "co_faculty_ids": co_facs,
                        "required_faculty_count": req_team,
                        "room_id": assigned_room if not is_lab else None,
                        "lab_id": assigned_lab if is_lab else None,
                        "is_lab": is_lab,
                        "is_tutorial": is_tut,
                        "session_type": sess_type,
                        "is_common_event": bool(unit.get("is_common_event")),
                        "common_event_id": unit.get("common_event_id"),
                        "is_external_lab": is_external,
                        "is_provisional_room": (
                            getattr(effective_fixed_room, "is_provisional", True)
                            if (not is_lab and not unit.get("fixed_room_id")) else False
                        ),
                        "room_name": (
                            unit.get("fixed_room_name")
                            if (unit.get("fixed_room_id") and not is_lab)
                            else (effective_fixed_room.name if not is_lab else None)
                        ),
                        "batch": batch,
                        "batch_student_count": b_size if is_lab else None,
                        "duration_slots": 1,
                        "session_duration_slots": dur,
                        "session_start_period": p,
                        "required_batch_count": int(unit.get("required_batch_count", 1)),
                        "practical_session_id": sess_id if (is_lab or unit.get("common_event_type") == "NSS") else None,
                        "allocation_status": "SCHEDULED",
                        "allocation_notes": f"OR-Tools CP-SAT [P{unit.get('priority_tier', 3)}]: {reason}",
                        "preference_rank": pref_rank,
                        "is_fallback_faculty": is_fallback,
                    }
                    generated_slots.append(slot_dict)

        # -------------------------------------------------------------
        # 9. Independent Timetable Validation
        # -------------------------------------------------------------
        slots_as_models = [TimetableSlot(**s) for s in generated_slots]
        subs_map = {s.id: s for s in subjects}
        rooms_map = {r.id: r for r in available_rooms}
        labs_map = {l.id: l for l in available_labs}

        ext_validation_slots: List[TimetableSlot] = []
        valid_days_set = set(days)
        valid_periods_set = set(periods)
        for (ex_fid, ex_d, ex_p), busy_val in merged_ext_faculty_busy.items():
            if not busy_val or ex_d not in valid_days_set or ex_p not in valid_periods_set or not (1 <= int(ex_p) <= 8):
                continue
            ex_is_lab = busy_val == "LAB"
            ex_stype = "LAB" if ex_is_lab else ("NON_THEORY" if busy_val == "NON_THEORY" else "THEORY")
            ext_validation_slots.append(TimetableSlot(
                id=f"ext_f_{slug_name(ex_fid)}_{ex_d.lower()}_{ex_p}",
                timetable_id="__external__",
                day=DayOfWeek(ex_d),
                slot_number=int(ex_p),
                start_time=f"{8 + int(ex_p):02d}:00",
                end_time=f"{9 + int(ex_p):02d}:00",
                subject_id="__external__",
                faculty_id=ex_fid,
                is_lab=ex_is_lab,
                session_type=ex_stype,
            ))
        for (ex_rid, ex_d, ex_p), is_busy in merged_ext_rooms_busy.items():
            if not is_busy or ex_d not in valid_days_set or ex_p not in valid_periods_set or not (1 <= int(ex_p) <= 8):
                continue
            ext_validation_slots.append(TimetableSlot(
                id=f"ext_r_{slug_name(ex_rid)}_{ex_d.lower()}_{ex_p}",
                timetable_id="__external__",
                day=DayOfWeek(ex_d),
                slot_number=int(ex_p),
                start_time=f"{8 + int(ex_p):02d}:00",
                end_time=f"{9 + int(ex_p):02d}:00",
                subject_id="__external__",
                faculty_id="__external__",
                room_id=ex_rid,
                is_lab=False,
                session_type="THEORY",
            ))
        for (ex_lid, ex_d, ex_p), is_busy in normalized_ext_labs_busy.items():
            if not is_busy or ex_d not in valid_days_set or ex_p not in valid_periods_set or not (1 <= int(ex_p) <= 8):
                continue
            ext_validation_slots.append(TimetableSlot(
                id=f"ext_l_{slug_name(ex_lid)}_{ex_d.lower()}_{ex_p}",
                timetable_id="__external__",
                day=DayOfWeek(ex_d),
                slot_number=int(ex_p),
                start_time=f"{8 + int(ex_p):02d}:00",
                end_time=f"{9 + int(ex_p):02d}:00",
                subject_id="__external__",
                faculty_id="__external__",
                lab_id=ex_lid,
                is_lab=True,
                session_type="LAB",
            ))

        t_val_start = time.perf_counter()
        validation_result = schedule_validator.validate_slots(
            slots=slots_as_models,
            subjects_map=subs_map,
            faculty_map=effective_faculty_profiles,
            rooms_map=rooms_map,
            labs_map=labs_map,
            institutional_locked_slots=institutional_locked_slots,
            external_department_slots=ext_validation_slots,
            institutional_duties=institutional_duties,
            lunch_period=request.lunch_period,
            required_non_empty_days=mandatory_non_empty_days,
        )
        validation_ms = round((time.perf_counter() - t_val_start) * 1000.0, 2)
        logger.info(
            "Post-solve validation finished: timetable_id=%s valid=%s validation_ms=%.2f",
            timetable_id, validation_result.is_valid, validation_ms,
        )

        required_session_count = len(scheduling_units)
        scheduled_session_count = len(unit_chosen_slot)
        required_hours = sum(int(unit["duration"]) for unit in scheduling_units)
        scheduled_hours = sum(
            int(unit["duration"])
            for unit in scheduling_units
            if unit["id"] in unit_chosen_slot
        )
        is_complete = (
            scheduled_session_count == required_session_count
            and validation_result.is_valid
        )
        four_credit_exceptions: List[Dict[str, Any]] = []
        for f_id, (extra_var, ext_cnt) in four_credit_exception_vars.items():
            extra_val = int(solver.Value(extra_var))
            if extra_val > 0:
                four_credit_exceptions.append({
                    "faculty_id": f_id,
                    "extra_four_credit_subjects": extra_val,
                    "external_four_credit_count": ext_cnt,
                    "reason": "No eligible alternative faculty available without violating hard constraints",
                })
                engine_notes.append(
                    f"4-credit fallback exception for faculty '{f_id}': {extra_val} additional 4-credit subject(s) assigned due to no eligible alternative."
                )

        generation_diagnostics = {
            "mode": "PARTIAL_FALLBACK" if _allow_partial else "COMPLETE_ATTEMPT",
            "four_credit_exceptions": four_credit_exceptions,
            "timing_ms": {
                "model_build_ms": model_build_ms,
                "cpsat_solve_ms": cpsat_solve_ms,
                "validation_ms": validation_ms,
            },
            "solver_status": status_name,
            "fallback_from_complete_solver_status": "INFEASIBLE" if _allow_partial else None,
            "validation_is_valid": validation_result.is_valid,
            "validation_error_count": validation_result.error_count,
            "objective_priority_weights": objective_weights,
            "shared_time_budget_seconds": configured_total_time,
            "remaining_budget_at_solve_seconds": full_model_time,
        }

        return TimetableGenerationResponse(
            status=status_name,
            timetable_id=timetable_id,
            slots_generated=len(generated_slots),
            slots=generated_slots,
            is_complete=is_complete,
            required_session_count=required_session_count,
            scheduled_session_count=scheduled_session_count,
            unscheduled_session_count=required_session_count - scheduled_session_count,
            required_hours=required_hours,
            scheduled_hours=scheduled_hours,
            unscheduled_sessions=unscheduled_sessions,
            unscheduled_reasons=unscheduled_reasons,
            solver_status=status_name,
            generation_diagnostics=generation_diagnostics,
            diagnostics={
                "status": status_name,
                "generation_mode": generation_diagnostics["mode"],
                "objective_value": solver.ObjectiveValue(),
                "best_objective_bound": solver.BestObjectiveBound(),
                "wall_time_seconds": solver.WallTime(),
                "max_time_seconds": configured_total_time,
                "main_model_time_seconds": full_model_time,
                "shared_budget_elapsed_before_main_solve_seconds": shared_budget_elapsed,
                "precheck_status": stage1_status,
                "precheck_time_limit_seconds": stage1_budget,
                "precheck_time_seconds": precheck_elapsed,
                "precheck_diagnostic": stage1_err,
                "fallback_attempt": "FULL_MODEL",
                "attempted_full_model": True,
                "num_workers": solver.parameters.num_workers,
                "branches": solver.NumBranches(),
                "conflicts": solver.NumConflicts(),
                "num_vars": len(cp.Proto().variables),
                "num_constraints": len(cp.Proto().constraints),
                "relevant_faculty_count": len(all_faculty_ids),
                "objective_priority_weights": objective_weights,
                "required_session_count": required_session_count,
                "scheduled_session_count": scheduled_session_count,
                "unscheduled_session_count": required_session_count - scheduled_session_count,
                "required_hours": required_hours,
                "scheduled_hours": scheduled_hours,
                "unscheduled_sessions": unscheduled_sessions,
                "is_valid": validation_result.is_valid,
                "error_count": validation_result.error_count,
                "warning_count": validation_result.warning_count,
                "assignment_explanations": assignment_explanations,
                "notes": engine_notes,
            },
            validation_messages=[
                (
                    f"Generated a complete timetable with {scheduled_session_count} of "
                    f"{required_session_count} required sessions."
                    if is_complete
                    else (
                        f"Generated a partial timetable with {scheduled_session_count} of "
                        f"{required_session_count} required sessions; "
                        f"{required_session_count - scheduled_session_count} remain unscheduled."
                    )
                ),
                f"Preserved {len(locked_slots_generated)} Dean-locked slots.",
                f"Validation passed: {validation_result.is_valid} with {validation_result.error_count} errors.",
                *engine_notes,
            ],
        )


timetable_solver = TimetableSolverEngine()
