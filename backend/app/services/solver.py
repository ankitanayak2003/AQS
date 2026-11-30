"""
Google OR-Tools CP-SAT Centralized Timetable Scheduling Engine for AQS.

Constructs and solves constraint satisfaction models for Visvesvaraya Technological
University (VTU) affiliated engineering colleges.

Phase 2 Architecture:
1. Dynamic Faculty Assignment Variables:
   - Z[u, f] ∈ {0, 1}: Faculty f is assigned to scheduling unit u.
     Exact constraint: Σ_f Z[u, f] = 1 for each scheduling unit u.
   - W[u, f, d, p] ∈ {0, 1}: Combined faculty and time variable linking Z[u, f] and placement Y[u, d, p].
     Linking constraints: W ≤ Z, W ≤ Y, W ≥ Z + Y - 1, Σ_{(d, p)} W = Z.
2. Comprehensive Candidate Pool:
   - Originally allotted faculty (retained as strong candidates, not hard assignments).
   - Faculty with finalized ranked preferences for that subject (Rank 1, 2, 3).
   - Scope-appropriate fallback faculty (subject-owning and receiving departments, Basic Science).
3. Faculty Preference Optimization:
   - Dynamic preference rewards: Rank 1 (+100), Rank 2 (+70), Rank 3 (+40),
     Allotted without preference (+20), General fallback (+5).
   - Directly rewards Z[u, f], guaranteeing genuine influence and non-constant objective.
4. Comprehensive Faculty Clash and Workload Prevention:
   - Strict clash prevention on W across departments, semesters, sections, theory and practicals.
   - Enforces VTU designation-based maximum workload limits on Z[u, f].
   - Theory-Lab adjacency restriction on W.
5. Structured Decision Explanations:
   - Reports subject, selected faculty, preference rank, allotment status, and fallback reasons.
"""

import logging
import re
from typing import List, Dict, Any, Optional, Tuple, Set
from ortools.sat.python import cp_model

from app.models.entities import (
    Subject,
    FacultyProfile,
    Room,
    Lab,
    TimetableSlot,
    DayOfWeek,
    FacultySubjectPreference,
    TimetableStatus,
)
from app.schemas.entities import TimetableGenerationRequest, TimetableGenerationResponse
from app.services.workload_service import (
    get_designation_max_hours,
    get_designation_min_target_hours,
)
from app.services.validator import schedule_validator
from app.services.constraint_manager import constraint_manager

logger = logging.getLogger("aqs.solver")


def slug_name(text: str) -> str:
    """Helper for URL/ID safe slugs."""
    return re.sub(r"[^a-zA-Z0-9]+", "_", text.lower()).strip("_")


def resolve_working_days(
    working_days_count: Optional[int] = None,
    explicit_days: Optional[List[Any]] = None,
) -> List[DayOfWeek]:
    """
    Resolves the list of active working days for timetable generation.
    1. If explicit_days is provided and non-empty, use explicit_days.
    2. Else if working_days_count is specified:
       - 6: MONDAY through SATURDAY
       - <= 5: MONDAY through FRIDAY
       - >= 7: MONDAY through SUNDAY
    3. Default fallback: MONDAY through FRIDAY (5 days).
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
    elif working_days_count is not None and working_days_count >= 7:
        return [
            DayOfWeek.MONDAY,
            DayOfWeek.TUESDAY,
            DayOfWeek.WEDNESDAY,
            DayOfWeek.THURSDAY,
            DayOfWeek.FRIDAY,
            DayOfWeek.SATURDAY,
            DayOfWeek.SUNDAY,
        ]
    else:
        return [
            DayOfWeek.MONDAY,
            DayOfWeek.TUESDAY,
            DayOfWeek.WEDNESDAY,
            DayOfWeek.THURSDAY,
            DayOfWeek.FRIDAY,
        ]


class TimetableSolverEngine:
    """Centralized CP-SAT scheduling engine for VTU timetables with dynamic faculty assignment."""

    def __init__(self):
        self.days_enum = [
            DayOfWeek.MONDAY,
            DayOfWeek.TUESDAY,
            DayOfWeek.WEDNESDAY,
            DayOfWeek.THURSDAY,
            DayOfWeek.FRIDAY,
        ]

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
    ) -> TimetableGenerationResponse:
        """
        Executes centralized timetable scheduling using Google OR-Tools CP-SAT
        with dynamic faculty assignment variables (Z, W), candidate pool resolution,
        preference optimization, clash prevention, and workload constraints.
        """
        cp = cp_model.CpModel()

        if request.days:
            resolved_days_enum = resolve_working_days(explicit_days=request.days)
        else:
            resolved_days_enum = resolve_working_days(
                working_days_count=getattr(request, "working_days_count", None),
                explicit_days=None,
            )
        days = [d.value if hasattr(d, "value") else str(d) for d in resolved_days_enum]
        periods = [p for p in range(1, request.periods_per_day + 1) if p != request.lunch_period]

        dept_tag = request.department_id.replace("dept_", "") if request.department_id else "firstyear"
        clean_ay = request.academic_year.replace("-", "_")
        clean_sec = request.section.replace("Section", "").strip().lower()
        timetable_id = f"tt_{clean_ay}_{dept_tag}_sem{request.semester}_sec{clean_sec}"

        # Consolidate external venue reservations across rooms and labs
        external_venues_busy: Dict[Tuple[str, str, int], bool] = {}
        if external_rooms_busy:
            external_venues_busy.update(external_rooms_busy)
        if external_labs_busy:
            external_venues_busy.update(external_labs_busy)

        # -------------------------------------------------------------
        # 1. Venues & Facilities Setup
        # -------------------------------------------------------------
        effective_fixed_room = fixed_classroom
        if not effective_fixed_room:
            year_str = "year1" if request.semester <= 2 else ("year2" if request.semester <= 4 else ("year3" if request.semester <= 6 else "year4"))
            provisional_room_id = f"classroom_{dept_tag}_{year_str}_section_{clean_sec}"
            provisional_name = f"Classroom ({dept_tag.upper()} Sem {request.semester} Sec {clean_sec.upper()})"
            effective_fixed_room = Room(
                id=provisional_room_id,
                name=provisional_name,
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

        # Exclude unavailable / maintenance labs
        available_labs = [
            l for l in labs
            if l.is_available and l.availability_status in ("AVAILABLE", "EXTERNAL")
        ]

        # -------------------------------------------------------------
        # 2. Faculty Pool, Preference Map, and Capacity Limits Setup
        # -------------------------------------------------------------
        all_faculty_ids: Set[str] = set()
        for alt in allotments:
            if alt.get("faculty_id"):
                all_faculty_ids.add(alt["faculty_id"])
            for co_fac in alt.get("co_faculty_ids", []):
                all_faculty_ids.add(co_fac)
        for f_id in faculty_profiles.keys():
            all_faculty_ids.add(f_id)

        # Ensure every known faculty has a profile in effective_faculty_profiles
        effective_faculty_profiles: Dict[str, FacultyProfile] = dict(faculty_profiles)
        for f_id in all_faculty_ids:
            if f_id not in effective_faculty_profiles:
                effective_faculty_profiles[f_id] = FacultyProfile(
                    id=f_id,
                    name=f_id,
                    department_id=request.department_id or "dept_general",
                    email=f"{slug_name(f_id)}@sode-edu.in",
                )

        # Map designation max hours for every known faculty member
        faculty_max_hours: Dict[str, int] = {}
        for f_id in all_faculty_ids:
            fac_prof = effective_faculty_profiles.get(f_id)
            desig = getattr(fac_prof, "designation", None) if fac_prof else None
            custom_max = (
                getattr(fac_prof, "max_weekly_hours", None)
                or getattr(fac_prof, "max_teaching_hours_per_week", None)
                if fac_prof else None
            )
            desig_val = getattr(desig, "value", str(desig or ""))
            faculty_max_hours[f_id] = get_designation_max_hours(desig_val, custom_max)

        # Factor in coordinator reduction and blocked periods from institutional duties
        faculty_duty_hours: Dict[str, float] = {f_id: 0.0 for f_id in all_faculty_ids}
        coordinator_duty_reduction: Dict[str, float] = {f_id: 0.0 for f_id in all_faculty_ids}
        faculty_duty_blocked: Set[Tuple[str, str, int]] = set()

        if institutional_duties:
            for duty in institutional_duties:
                if not duty.get("is_active", True):
                    continue
                d_fac = duty.get("faculty_id")
                if d_fac in all_faculty_ids:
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

        # Dean-locked institutional slots blocking
        dean_locked_faculty_slots: Set[Tuple[str, str, int]] = set()
        if institutional_locked_slots:
            for lock in institutional_locked_slots:
                l_fac = lock.get("faculty_id")
                l_day = lock.get("day")
                l_p = lock.get("slot_number") or lock.get("startPeriod") or lock.get("period")
                if l_fac and l_day and l_p:
                    dean_locked_faculty_slots.add((l_fac, l_day, int(l_p)))

        # Pre-compute external teaching commitments for workload deduction
        external_faculty_hours: Dict[str, int] = {f_id: 0 for f_id in all_faculty_ids}
        if external_faculty_busy:
            for (f_id, _, _) in external_faculty_busy.keys():
                if f_id in external_faculty_hours:
                    external_faculty_hours[f_id] += 1

        # Check if COORDINATOR_WORKLOAD_REDUCTION soft constraint is active
        coord_rule = None
        if soft_constraints is not None:
            coord_rule = next((r for r in soft_constraints if r.get("rule_type") == "COORDINATOR_WORKLOAD_REDUCTION" and r.get("is_enabled", True)), None)
        target_coord_reduction = 0
        if coord_rule:
            target_coord_reduction = int(coord_rule.get("parameters", {}).get("reduction_hours", 3))

        # Calculate authoritative available teaching capacity per faculty
        faculty_available_capacity: Dict[str, int] = {}
        for f_id in all_faculty_ids:
            fac_max = faculty_max_hours.get(f_id, 16)
            duty_h = int(faculty_duty_hours.get(f_id, 0.0))
            ext_h = external_faculty_hours.get(f_id, 0)

            # Apply coordinator workload reduction soft constraint without double reduction
            coord_extra_red = 0
            if target_coord_reduction > 0:
                fac_prof = effective_faculty_profiles.get(f_id)
                fac_role = getattr(fac_prof, "role", None) or getattr(fac_prof, "designation", None)
                is_coord = (
                    coordinator_duty_reduction.get(f_id, 0.0) > 0
                    or "coord" in str(fac_role or "").lower()
                )
                if is_coord:
                    existing_red = int(coordinator_duty_reduction.get(f_id, 0.0))
                    coord_extra_red = max(0, target_coord_reduction - existing_red)

            faculty_available_capacity[f_id] = max(0, fac_max - duty_h - ext_h - coord_extra_red)

        # -------------------------------------------------------------
        # 2.1 Parse Finalized Faculty Preferences
        # -------------------------------------------------------------
        # faculty_subject_rank: (faculty_id, subject_id) -> rank (1, 2, 3...)
        faculty_subject_rank: Dict[Tuple[str, str], int] = {}
        if faculty_preferences:
            for pref in faculty_preferences:
                f_id = getattr(pref, "faculty_id", None) or (pref.get("faculty_id") if isinstance(pref, dict) else None)
                if not f_id:
                    continue
                all_faculty_ids.add(f_id)
                pref_items = getattr(pref, "preferences", None) or (pref.get("preferences") if isinstance(pref, dict) else None) or []
                for r_pref in pref_items:
                    s_id = getattr(r_pref, "subject_id", None) or (r_pref.get("subject_id") if isinstance(r_pref, dict) else None)
                    if not s_id:
                        continue
                    p_rank = getattr(r_pref, "preference_rank", None) or (r_pref.get("preference_rank") if isinstance(r_pref, dict) else None) or 1
                    try:
                        p_rank_int = int(p_rank)
                    except (TypeError, ValueError):
                        p_rank_int = 1
                    # Keep best rank if duplicate
                    if (f_id, s_id) not in faculty_subject_rank or p_rank_int < faculty_subject_rank[(f_id, s_id)]:
                        faculty_subject_rank[(f_id, s_id)] = p_rank_int

        # Helper: Build Candidate Faculty Pool for a Subject
        def build_candidate_faculty_pool(subject: Subject, allotted_fac_ids: List[str]) -> List[str]:
            """
            Constructs the candidate faculty pool for a subject:
            1. Originally allotted faculty.
            2. Faculty who submitted finalized preferences for this subject.
            3. Scope-appropriate fallback faculty (subject-owning and receiving departments, Basic Science).
            Excludes non-faculty institutional accounts and invalid records.
            Returns deterministically sorted list of faculty IDs.
            """
            candidates: Set[str] = set()

            # 1. Originally allotted faculty (if present in known faculty)
            for f in allotted_fac_ids:
                if f and f in all_faculty_ids:
                    candidates.add(f)

            # 2. Faculty who submitted preferences for this subject
            for (f_id, s_id) in faculty_subject_rank.keys():
                if s_id == subject.id and f_id in all_faculty_ids:
                    candidates.add(f_id)

            # 3. Scope-appropriate fallback faculty
            sub_dept = getattr(subject, "department_id", None)
            is_basic_sci = (
                sub_dept in ("dept_physics", "dept_chemistry", "dept_math", "dept_humanities", "dept_basic_science")
                or request.department_id is None
            )

            for f_id, prof in effective_faculty_profiles.items():
                # Exclude non-faculty institutional accounts
                f_role = getattr(prof, "role", None)
                if f_role and str(f_role).lower() in ("admin", "dean", "student"):
                    continue

                p_dept = getattr(prof, "department_id", None)
                if is_basic_sci:
                    if p_dept in ("dept_physics", "dept_chemistry", "dept_math", "dept_humanities", "dept_basic_science"):
                        candidates.add(f_id)
                else:
                    if sub_dept and p_dept == sub_dept:
                        candidates.add(f_id)
                    elif request.department_id and p_dept == request.department_id:
                        candidates.add(f_id)

            # Fallback if candidates set is still empty: allow any valid faculty in all_faculty_ids
            if not candidates:
                for f_id in all_faculty_ids:
                    candidates.add(f_id)

            # Deterministic ordering: (preference_rank_priority, is_allotted_priority, faculty_id)
            def candidate_sort_key(cand_id: str) -> Tuple[int, int, str]:
                pref_rank = faculty_subject_rank.get((cand_id, subject.id), 999)
                is_allotted = 0 if cand_id in allotted_fac_ids else 1
                return (pref_rank, is_allotted, cand_id)

            return sorted(list(candidates), key=candidate_sort_key)

        # -------------------------------------------------------------
        # 3. Lab-First & Theory Scheduling Decomposition
        # -------------------------------------------------------------
        lab_subjects = [
            s for s in subjects
            if s.is_lab or (s.practical_hours and s.practical_hours > 0) or s.course_type == "PCCL"
        ]
        theory_subjects = [
            s for s in subjects
            if (s.lecture_hours and s.lecture_hours > 0) or (
                not s.is_lab and s.course_type != "PCCL" and s.weekly_hours and s.weekly_hours > 0
            )
        ]

        scheduling_units: List[Dict[str, Any]] = []

        # 3.1 LAB UNITS
        if lab_subjects and not available_labs:
            return TimetableGenerationResponse(
                status="INFEASIBLE",
                timetable_id=timetable_id,
                slots_generated=0,
                slots=[],
                diagnostics={
                    "status": "INFEASIBLE",
                    "reason": "No active laboratory facilities are available for practical scheduling.",
                    "required_lab_subjects": [s.course_name for s in lab_subjects],
                },
                validation_messages=[
                    "Cannot generate timetable: Practical lab subjects are required but no active labs are available."
                ],
            )

        student_count = request.student_count or 60
        min_lab_cap = min([l.capacity for l in available_labs]) if available_labs else 30
        num_batches = request.batch_count if student_count > min_lab_cap else 1
        batch_size = student_count // num_batches

        def get_alloted_lab_faculty(sub_id: str) -> List[str]:
            for alt in allotments:
                if alt.get("subject_id") == sub_id:
                    fac_list = []
                    if alt.get("faculty_id"):
                        fac_list.append(alt["faculty_id"])
                    for co in alt.get("co_faculty_ids", []):
                        if co not in fac_list:
                            fac_list.append(co)
                    return fac_list
            return []

        # If 2 batches and at least 2 distinct lab subjects:
        # Paired parallel rotation: B1 attends Lab A while B2 attends Lab B.
        # On rotation session: B1 attends Lab B while B2 attends Lab A.
        if num_batches == 2 and len(lab_subjects) >= 2:
            lab_a = lab_subjects[0]
            lab_b = lab_subjects[1]

            fac_a = get_alloted_lab_faculty(lab_a.id)
            fac_b = get_alloted_lab_faculty(lab_b.id)

            cands_a = build_candidate_faculty_pool(lab_a, fac_a)
            cands_b = build_candidate_faculty_pool(lab_b, fac_b)

            if not cands_a:
                return TimetableGenerationResponse(
                    status="INFEASIBLE",
                    timetable_id=timetable_id,
                    slots_generated=0,
                    slots=[],
                    diagnostics={
                        "status": "INFEASIBLE",
                        "reason": f"No eligible faculty candidate pool found for laboratory subject '{lab_a.course_name}' ({lab_a.id}).",
                        "subject_id": lab_a.id,
                    },
                    validation_messages=[
                        f"Cannot generate timetable: No candidate faculty available for laboratory course '{lab_a.course_name}'."
                    ],
                )

            if not cands_b:
                return TimetableGenerationResponse(
                    status="INFEASIBLE",
                    timetable_id=timetable_id,
                    slots_generated=0,
                    slots=[],
                    diagnostics={
                        "status": "INFEASIBLE",
                        "reason": f"No eligible faculty candidate pool found for laboratory subject '{lab_b.course_name}' ({lab_b.id}).",
                        "subject_id": lab_b.id,
                    },
                    validation_messages=[
                        f"Cannot generate timetable: No candidate faculty available for laboratory course '{lab_b.course_name}'."
                    ],
                )

            # Session 1: B1 -> Lab A, B2 -> Lab B (Parallel, 2 periods)
            scheduling_units.append({
                "id": f"lab_{lab_a.id}_B1_s1",
                "subject": lab_a,
                "candidate_faculty": cands_a,
                "allotted_faculty_ids": fac_a,
                "co_faculty_ids": [f for f in fac_a[1:2]] if len(fac_a) > 1 else [],
                "is_lab": True,
                "is_tutorial": False,
                "batch": "B1",
                "duration": 2,
                "student_count": batch_size,
                "session_group": "parallel_lab_block_1",
                "paired_with": f"lab_{lab_b.id}_B2_s1",
            })
            scheduling_units.append({
                "id": f"lab_{lab_b.id}_B2_s1",
                "subject": lab_b,
                "candidate_faculty": cands_b,
                "allotted_faculty_ids": fac_b,
                "co_faculty_ids": [f for f in fac_b[1:2]] if len(fac_b) > 1 else [],
                "is_lab": True,
                "is_tutorial": False,
                "batch": "B2",
                "duration": 2,
                "student_count": batch_size,
                "session_group": "parallel_lab_block_1",
                "paired_with": f"lab_{lab_a.id}_B1_s1",
            })

            # Session 2 (Curriculum Rotation): B1 -> Lab B, B2 -> Lab A (Parallel, 2 periods)
            scheduling_units.append({
                "id": f"lab_{lab_b.id}_B1_s2",
                "subject": lab_b,
                "candidate_faculty": cands_b,
                "allotted_faculty_ids": fac_b,
                "co_faculty_ids": [f for f in fac_b[1:2]] if len(fac_b) > 1 else [],
                "is_lab": True,
                "is_tutorial": False,
                "batch": "B1",
                "duration": 2,
                "student_count": batch_size,
                "session_group": "parallel_lab_block_2",
                "paired_with": f"lab_{lab_a.id}_B2_s2",
            })
            scheduling_units.append({
                "id": f"lab_{lab_a.id}_B2_s2",
                "subject": lab_a,
                "candidate_faculty": cands_a,
                "allotted_faculty_ids": fac_a,
                "co_faculty_ids": [f for f in fac_a[1:2]] if len(fac_a) > 1 else [],
                "is_lab": True,
                "is_tutorial": False,
                "batch": "B2",
                "duration": 2,
                "student_count": batch_size,
                "session_group": "parallel_lab_block_2",
                "paired_with": f"lab_{lab_b.id}_B1_s2",
            })

        else:
            # Standard Lab allocation (single lab subject with batches, or 1 batch of 60)
            for sub in lab_subjects:
                assigned_fac = get_alloted_lab_faculty(sub.id)
                cands = build_candidate_faculty_pool(sub, assigned_fac)
                if not cands:
                    return TimetableGenerationResponse(
                        status="INFEASIBLE",
                        timetable_id=timetable_id,
                        slots_generated=0,
                        slots=[],
                        diagnostics={
                            "status": "INFEASIBLE",
                            "reason": f"No eligible faculty candidate pool found for laboratory subject '{sub.course_name}' ({sub.id}).",
                            "subject_id": sub.id,
                        },
                        validation_messages=[
                            f"Cannot generate timetable: No candidate faculty available for laboratory course '{sub.course_name}'."
                        ],
                    )

                for b_idx in range(1, num_batches + 1):
                    batch_label = f"B{b_idx}" if num_batches > 1 else None
                    scheduling_units.append({
                        "id": f"lab_{sub.id}_{batch_label or 'ALL'}",
                        "subject": sub,
                        "candidate_faculty": cands,
                        "allotted_faculty_ids": assigned_fac,
                        "co_faculty_ids": [f for f in assigned_fac[1:]] if len(assigned_fac) > 1 else [],
                        "is_lab": True,
                        "is_tutorial": False,
                        "batch": batch_label,
                        "duration": 2,
                        "student_count": batch_size,
                        "session_group": f"lab_grp_{sub.id}_{batch_label or 'ALL'}",
                    })

        # 3.2 THEORY UNITS
        for sub in theory_subjects:
            allotted_facs = [
                a["faculty_id"] for a in allotments
                if a.get("subject_id") == sub.id and a.get("faculty_id")
            ]
            cands = build_candidate_faculty_pool(sub, allotted_facs)
            if not cands:
                return TimetableGenerationResponse(
                    status="INFEASIBLE",
                    timetable_id=timetable_id,
                    slots_generated=0,
                    slots=[],
                    diagnostics={
                        "status": "INFEASIBLE",
                        "reason": f"No eligible faculty candidate pool found for theory subject '{sub.course_name}' ({sub.id}).",
                        "subject_id": sub.id,
                        "missing_field": "faculty_allotment",
                    },
                    validation_messages=[
                        f"Cannot generate timetable: No candidate faculty available for theory course '{sub.course_name}'."
                    ],
                )

            th_hours = sub.lecture_hours if sub.lecture_hours is not None else (
                0 if sub.course_type == "PCCL" else sub.weekly_hours
            )
            for th_idx in range(th_hours):
                scheduling_units.append({
                    "id": f"th_{sub.id}_{th_idx + 1}",
                    "subject": sub,
                    "candidate_faculty": cands,
                    "allotted_faculty_ids": allotted_facs,
                    "co_faculty_ids": [],
                    "is_lab": False,
                    "is_tutorial": False,
                    "batch": None,
                    "duration": 1,
                    "student_count": student_count,
                    "session_group": f"th_grp_{sub.id}",
                })

        # 3.3 TUTORIAL UNITS
        tutorial_subjects = [s for s in subjects if (getattr(s, "tutorial_hours", 0) or 0) > 0]
        for sub in tutorial_subjects:
            allotted_facs = [
                a["faculty_id"] for a in allotments
                if a.get("subject_id") == sub.id and a.get("faculty_id")
            ]
            cands = build_candidate_faculty_pool(sub, allotted_facs)
            if not cands:
                return TimetableGenerationResponse(
                    status="INFEASIBLE",
                    timetable_id=timetable_id,
                    slots_generated=0,
                    slots=[],
                    diagnostics={
                        "status": "INFEASIBLE",
                        "reason": f"No eligible faculty candidate pool found for tutorial subject '{sub.course_name}' ({sub.id}).",
                        "subject_id": sub.id,
                        "missing_field": "faculty_allotment",
                    },
                    validation_messages=[
                        f"Cannot generate timetable: No candidate faculty available for tutorial course '{sub.course_name}'."
                    ],
                )

            tut_hours = sub.tutorial_hours
            for tut_idx in range(tut_hours):
                scheduling_units.append({
                    "id": f"tut_{sub.id}_{tut_idx + 1}",
                    "subject": sub,
                    "candidate_faculty": cands,
                    "allotted_faculty_ids": allotted_facs,
                    "co_faculty_ids": [],
                    "is_lab": False,
                    "is_tutorial": True,
                    "batch": None,
                    "duration": 1,
                    "student_count": student_count,
                    "session_group": f"tut_grp_{sub.id}",
                })

        # -------------------------------------------------------------
        # 4. Decision Variables
        # -------------------------------------------------------------
        # 4.1 X[unit_id, day, period, venue_id] -> BoolVar
        X = {}
        # 4.2 Y[unit_id, day, period] -> BoolVar (session starts at day, period)
        Y = {}
        # 4.3 Z[unit_id, faculty_id] -> BoolVar (Faculty f is assigned to unit u)
        Z = {}
        # 4.4 W[unit_id, faculty_id, day, period] -> BoolVar (Combined faculty & time)
        W = {}

        for unit in scheduling_units:
            u_id = unit["id"]
            dur = unit["duration"]
            is_lab = unit["is_lab"]
            b_size = unit["student_count"]
            cand_facs = unit["candidate_faculty"]

            # Candidate venues
            candidate_venues = []
            if is_lab:
                for l in available_labs:
                    if l.capacity >= b_size:
                        candidate_venues.append(l.id)
                if not candidate_venues and available_labs:
                    candidate_venues.append(available_labs[0].id)
            else:
                candidate_venues.append(effective_fixed_room.id)

            # Faculty Assignment Variable Z[u, f]
            for f_id in cand_facs:
                Z[(u_id, f_id)] = cp.NewBoolVar(f"Z_{slug_name(u_id)}_{slug_name(f_id)}")

            # Timetable Placement Variable Y[u, d, p] and Venue Variable X[u, d, p, v]
            for d in days:
                for p in periods:
                    if dur == 2:
                        next_p = p + 1
                        if next_p not in periods or next_p == request.lunch_period:
                            continue

                    y_var = cp.NewBoolVar(f"Y_{slug_name(u_id)}_{d}_{p}")
                    Y[(u_id, d, p)] = y_var

                    for v_id in candidate_venues:
                        X[(u_id, d, p, v_id)] = cp.NewBoolVar(f"X_{slug_name(u_id)}_{d}_{p}_{slug_name(v_id)}")

                    # Linking Y and X: Y[u, d, p] == sum(X[u, d, p, v])
                    venue_vars = [X[(u_id, d, p, v_id)] for v_id in candidate_venues]
                    cp.Add(y_var == sum(venue_vars))

                    # Combined Decision Variable W[u, f, d, p]
                    # Meaning: Faculty f teaches scheduling unit u starting on day d, period p
                    for f_id in cand_facs:
                        w_var = cp.NewBoolVar(f"W_{slug_name(u_id)}_{slug_name(f_id)}_{d}_{p}")
                        W[(u_id, f_id, d, p)] = w_var
                        z_var = Z[(u_id, f_id)]

                        # Linear linking inequalities: W <= Z, W <= Y, W >= Z + Y - 1
                        cp.Add(w_var <= z_var)
                        cp.Add(w_var <= y_var)
                        cp.Add(w_var >= z_var + y_var - 1)

            # Structural linking cut: Σ_{(d, p)} W[u, f, d, p] == Z[u, f]
            for f_id in cand_facs:
                unit_w_vars = [W[(u_id, f_id, d, p)] for (u, f, d, p) in W.keys() if u == u_id and f == f_id]
                if unit_w_vars:
                    cp.Add(sum(unit_w_vars) == Z[(u_id, f_id)])

        # -------------------------------------------------------------
        # 5. Hard Constraints
        # -------------------------------------------------------------
        objective_terms: List[Any] = []

        # 5.1 Exactly one time placement and exactly one faculty assignment per scheduling unit
        for unit in scheduling_units:
            u_id = unit["id"]
            # Exactly one time slot
            unit_slots = [Y[(u_id, d, p)] for (u, d, p) in Y.keys() if u == u_id]
            if unit_slots:
                cp.Add(sum(unit_slots) == 1)

            # Exactly one faculty assignment: Σ Z[u, f] = 1
            unit_faculty_vars = [Z[(u_id, f)] for f in unit["candidate_faculty"] if (u_id, f) in Z]
            if unit_faculty_vars:
                cp.Add(sum(unit_faculty_vars) == 1)

        # 5.1b Theory Subject Instructor Continuity: All theory lectures of the same subject in this section share the same faculty
        subject_ids = {u["subject"].id for u in scheduling_units if not u["is_lab"]}
        for s_id in subject_ids:
            same_sub_units = [u for u in scheduling_units if u["subject"].id == s_id and not u["is_lab"]]
            if len(same_sub_units) >= 2:
                u_base = same_sub_units[0]["id"]
                for u_other in same_sub_units[1:]:
                    u_other_id = u_other["id"]
                    for f_id in same_sub_units[0]["candidate_faculty"]:
                        if (u_base, f_id) in Z and (u_other_id, f_id) in Z:
                            cp.Add(Z[(u_base, f_id)] == Z[(u_other_id, f_id)])

        # 5.2 Synchronize paired parallel lab sessions (B1 in Lab A while B2 in Lab B)
        for unit in scheduling_units:
            paired_id = unit.get("paired_with")
            if paired_id:
                u_id = unit["id"]
                for d in days:
                    for p in periods:
                        if (u_id, d, p) in Y and (paired_id, d, p) in Y:
                            cp.Add(Y[(u_id, d, p)] == Y[(paired_id, d, p)])

        # 5.3 Subject-day spacing: at most one lecture per day, and at most one tutorial per day
        all_non_lab_units = [u for u in scheduling_units if not u["is_lab"]]
        subject_ids = {u["subject"].id for u in all_non_lab_units}
        for s_id in subject_ids:
            for d in days:
                lecture_day_vars = [
                    Y[(u["id"], d, p)]
                    for u in scheduling_units
                    if u["subject"].id == s_id and not u["is_lab"] and not u.get("is_tutorial", False)
                    for p in periods
                    if (u["id"], d, p) in Y
                ]
                if lecture_day_vars:
                    cp.Add(sum(lecture_day_vars) <= 1)

                tutorial_day_vars = [
                    Y[(u["id"], d, p)]
                    for u in scheduling_units
                    if u["subject"].id == s_id and not u["is_lab"] and u.get("is_tutorial", False)
                    for p in periods
                    if (u["id"], d, p) in Y
                ]
                if tutorial_day_vars:
                    cp.Add(sum(tutorial_day_vars) <= 1)

                # Preferentially schedule tutorials on days without a lecture of the same subject if feasible
                if lecture_day_vars and tutorial_day_vars:
                    same_day_tut = cp.NewBoolVar(f"same_day_tut_{slug_name(s_id)}_{d}")
                    cp.Add(sum(lecture_day_vars) + sum(tutorial_day_vars) - 1 <= same_day_tut)
                    objective_terms.append(-10 * same_day_tut)

        # 5.4 Section & Batch Clash Prevention
        for d in days:
            for p in periods:
                whole_class_vars = []
                b1_vars = []
                b2_vars = []

                for unit in scheduling_units:
                    u_id = unit["id"]
                    dur = unit["duration"]
                    batch = unit["batch"]

                    active_vars = []
                    if (u_id, d, p) in Y:
                        active_vars.append(Y[(u_id, d, p)])
                    if dur == 2 and (p - 1) in periods and (u_id, d, p - 1) in Y:
                        active_vars.append(Y[(u_id, d, p - 1)])

                    if not active_vars:
                        continue

                    if batch is None:
                        whole_class_vars.extend(active_vars)
                    elif batch == "B1":
                        b1_vars.extend(active_vars)
                    elif batch == "B2":
                        b2_vars.extend(active_vars)

                if whole_class_vars:
                    cp.Add(sum(whole_class_vars) <= 1)
                    for wc in whole_class_vars:
                        for b1 in b1_vars:
                            cp.Add(wc + b1 <= 1)
                        for b2 in b2_vars:
                            cp.Add(wc + b2 <= 1)

                if b1_vars:
                    cp.Add(sum(b1_vars) <= 1)
                if b2_vars:
                    cp.Add(sum(b2_vars) <= 1)

        # 5.5 Faculty Double-Booking & Clash Prevention (Dynamic using W)
        # For every faculty f, day d, period p:
        # A faculty member cannot teach more than one session simultaneously.
        faculty_period_active_vars: Dict[Tuple[str, str, int], Any] = {}

        for f_id in all_faculty_ids:
            for d in days:
                for p in periods:
                    active_terms = []

                    for unit in scheduling_units:
                        u_id = unit["id"]
                        dur = unit["duration"]

                        # Check if f_id is candidate lead faculty
                        if f_id in unit["candidate_faculty"]:
                            if (u_id, f_id, d, p) in W:
                                active_terms.append(W[(u_id, f_id, d, p)])
                            if dur == 2 and (p - 1) in periods and (u_id, f_id, d, p - 1) in W:
                                active_terms.append(W[(u_id, f_id, d, p - 1)])

                        # Check if f_id is pre-assigned co-faculty
                        if f_id in unit.get("co_faculty_ids", []):
                            if (u_id, d, p) in Y:
                                active_terms.append(Y[(u_id, d, p)])
                            if dur == 2 and (p - 1) in periods and (u_id, d, p - 1) in Y:
                                active_terms.append(Y[(u_id, d, p - 1)])

                    if not active_terms:
                        continue

                    # Indicator variable for faculty f being active at (d, p)
                    act_indicator = cp.NewBoolVar(f"act_{slug_name(f_id)}_{d}_{p}")
                    cp.Add(act_indicator == sum(active_terms))
                    faculty_period_active_vars[(f_id, d, p)] = act_indicator

                    # External bookings (cross-department clash prevention)
                    if external_faculty_busy and external_faculty_busy.get((f_id, d, p)):
                        cp.Add(act_indicator == 0)
                        continue

                    # Institutional duty blocked periods
                    if (f_id, d, p) in faculty_duty_blocked:
                        cp.Add(act_indicator == 0)
                        continue

                    # Dean-locked slots
                    if (f_id, d, p) in dean_locked_faculty_slots:
                        cp.Add(act_indicator == 0)
                        continue

                    # Double-booking constraint: at most 1 session simultaneously
                    cp.Add(act_indicator <= 1)

        # 5.6 Room and Laboratory Double-Booking Prevention & Cross-Department Reservations
        all_venue_ids = {v_id for (_, _, _, v_id) in X.keys()}
        for v_id in all_venue_ids:
            for d in days:
                for p in periods:
                    if external_venues_busy and external_venues_busy.get((v_id, d, p)):
                        for unit in scheduling_units:
                            u_id = unit["id"]
                            dur = unit["duration"]
                            if (u_id, d, p, v_id) in X:
                                cp.Add(X[(u_id, d, p, v_id)] == 0)
                            if dur == 2 and (p - 1) in periods and (u_id, d, p - 1, v_id) in X:
                                cp.Add(X[(u_id, d, p - 1, v_id)] == 0)
                        continue

                    venue_active = []
                    for unit in scheduling_units:
                        u_id = unit["id"]
                        dur = unit["duration"]
                        if (u_id, d, p, v_id) in X:
                            venue_active.append(X[(u_id, d, p, v_id)])
                        if dur == 2 and (p - 1) in periods and (u_id, d, p - 1, v_id) in X:
                            venue_active.append(X[(u_id, d, p - 1, v_id)])

                    if venue_active:
                        cp.Add(sum(venue_active) <= 1)

        # 5.7 Faculty Workload Maximum Limit Enforcement (Dynamic on Z)
        # For every faculty member, total assigned teaching hours cannot exceed available capacity
        for f_id in all_faculty_ids:
            avail_cap = faculty_available_capacity.get(f_id, 16)
            fac_teaching_workload = []

            for unit in scheduling_units:
                u_id = unit["id"]
                dur = unit["duration"]

                if f_id in unit["candidate_faculty"] and (u_id, f_id) in Z:
                    fac_teaching_workload.append(dur * Z[(u_id, f_id)])
                if f_id in unit.get("co_faculty_ids", []):
                    fac_teaching_workload.append(dur)

            if fac_teaching_workload:
                cp.Add(sum(fac_teaching_workload) <= avail_cap)

        # 5.8 Hard Adjacency Restriction: No theory class immediately before or after a faculty member's lab
        # If faculty f teaches a lab starting at (d, p) (spanning p and p+1),
        # theory of f cannot be scheduled at (d, p-1) or (d, p+2).
        for f_id in all_faculty_ids:
            for d in days:
                for p in periods:
                    # Lab units where f_id is teaching starting at (d, p)
                    lab_vars = [
                        W[(u["id"], f_id, d, p)]
                        for u in scheduling_units
                        if u["is_lab"] and f_id in u["candidate_faculty"]
                        and (u["id"], f_id, d, p) in W
                    ]
                    if not lab_vars:
                        continue

                    # Theory at p-1
                    prev_p = p - 1
                    if prev_p in periods and prev_p != request.lunch_period:
                        theory_prev = [
                            W[(u["id"], f_id, d, prev_p)]
                            for u in scheduling_units
                            if not u["is_lab"] and f_id in u["candidate_faculty"]
                            and (u["id"], f_id, d, prev_p) in W
                        ]
                        for lv in lab_vars:
                            for tv in theory_prev:
                                cp.Add(lv + tv <= 1)

                    # Theory at p+2
                    next_p = p + 2
                    if next_p in periods and next_p != request.lunch_period:
                        theory_next = [
                            W[(u["id"], f_id, d, next_p)]
                            for u in scheduling_units
                            if not u["is_lab"] and f_id in u["candidate_faculty"]
                            and (u["id"], f_id, d, next_p) in W
                        ]
                        for lv in lab_vars:
                            for tv in theory_next:
                                cp.Add(lv + tv <= 1)

        # 5.9 Preserve Dean-Locked Institutional Slots
        locked_slots_generated: List[Dict[str, Any]] = []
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
                l_day = str(lock.get("day") or "").upper()
                l_p = lock.get("slot_number") or lock.get("startPeriod") or lock.get("period")
                if l_p is not None:
                    try:
                        l_p = int(l_p)
                    except (ValueError, TypeError):
                        l_p = None

                if l_day in days and l_p in periods:
                    for unit in scheduling_units:
                        u_id = unit["id"]
                        dur = unit["duration"]
                        if (u_id, l_day, l_p) in Y:
                            cp.Add(Y[(u_id, l_day, l_p)] == 0)
                        if dur == 2 and (l_p - 1) in periods and (u_id, l_day, l_p - 1) in Y:
                            cp.Add(Y[(u_id, l_day, l_p - 1)] == 0)

                    locked_slots_generated.append({
                        "id": f"slot_{timetable_id}_{l_day.lower()}_{l_p}_locked",
                        "timetable_id": timetable_id,
                        "day": l_day,
                        "slot_number": l_p,
                        "period": l_p,
                        "start_time": f"{8 + l_p:02d}:00",
                        "end_time": f"{9 + l_p:02d}:00",
                        "subject_id": lock.get("subject_id") or lock.get("name", "Institutional Activity"),
                        "subject_code": lock.get("subject_code") or lock.get("code") or "INST",
                        "subject_name": lock.get("subject_name") or lock.get("name", "Institutional Activity"),
                        "faculty_id": lock.get("faculty_id"),
                        "faculty_name": lock.get("faculty_name") or lock.get("assignedFaculty", "Institutional Staff"),
                        "room_id": lock.get("room_id") or lock.get("venue", "Auditorium"),
                        "room_name": lock.get("room_name") or lock.get("venue", "Auditorium"),
                        "lab_id": lock.get("lab_id"),
                        "is_lab": bool(lock.get("is_lab")),
                        "is_tutorial": False,
                        "session_type": "INSTITUTIONAL",
                        "duration_slots": 1,
                        "session_duration_slots": 1,
                        "is_locked": True,
                        "locked_by": lock.get("locked_by", "usr_dean"),
                        "lock_reason": lock.get("lock_reason") or lock.get("name", "Dean-Locked Institutional Assignment"),
                        "batch": lock.get("batch"),
                        "allocation_status": "SCHEDULED",
                        "allocation_notes": "Preserved Dean-Locked Institutional Assignment",
                    })

        # -------------------------------------------------------------
        # 6. Configurable Soft Constraints & Optimization Objectives
        # -------------------------------------------------------------
        rules_list = soft_constraints if soft_constraints is not None else []
        active_soft_rules = [r for r in rules_list if r.get("is_enabled", True)] if soft_constraints is not None else []
        # objective_terms list initialized in Section 5 (retains any structural soft preferences)

        # 6.1 Faculty Preference Optimization (Dynamic on Z)
        # Weight scales dynamically with FACULTY_SUBJECT_PREFERENCES configured weight
        if soft_constraints is None:
            # Documented default behavior when no constraint configuration passed (multiplier 1.0)
            pref_multiplier = 1.0
        else:
            pref_rule = next((r for r in rules_list if r.get("rule_type") == "FACULTY_SUBJECT_PREFERENCES"), None)
            if pref_rule and pref_rule.get("is_enabled", True):
                w = float(pref_rule.get("weight", 15.0))
                pref_multiplier = max(0.0, w / 15.0) if w > 0.0 else 0.0
            else:
                pref_multiplier = 0.0

        if pref_multiplier > 0.0:
            for unit in scheduling_units:
                u_id = unit["id"]
                sub = unit["subject"]
                allotted_facs = unit.get("allotted_faculty_ids", [])

                for f_id in unit["candidate_faculty"]:
                    if (u_id, f_id) not in Z:
                        continue
                    z_var = Z[(u_id, f_id)]

                    pref_rank = faculty_subject_rank.get((f_id, sub.id))
                    if pref_rank == 1:
                        reward = int(100 * pref_multiplier)
                    elif pref_rank == 2:
                        reward = int(70 * pref_multiplier)
                    elif pref_rank == 3:
                        reward = int(40 * pref_multiplier)
                    elif pref_rank is not None and pref_rank > 3:
                        reward = int(30 * pref_multiplier)
                    elif f_id in allotted_facs:
                        reward = int(20 * pref_multiplier)
                    else:
                        reward = int(5 * pref_multiplier)

                    if reward > 0:
                        objective_terms.append(reward * z_var)

        # 6.2 Avoid Continuous Classes (3+ consecutive penalty) & Faculty Break Preference
        cont_rule = next((r for r in active_soft_rules if r.get("rule_type") == "AVOID_CONTINUOUS_CLASSES"), None)
        break_rule = next((r for r in active_soft_rules if r.get("rule_type") == "FACULTY_BREAK_PREFERENCE"), None)

        if cont_rule:
            cont_weight = int(cont_rule.get("weight", 10.0))
            if cont_weight > 0:
                penalty_3_consec = cont_weight
                for f_id in all_faculty_ids:
                    f_slug = slug_name(f_id)
                    for d in days:
                        for p in periods:
                            p1, p2 = p + 1, p + 2
                            if (
                                p1 in periods and p2 in periods
                                and p != request.lunch_period
                                and p1 != request.lunch_period
                                and p2 != request.lunch_period
                                and (f_id, d, p) in faculty_period_active_vars
                                and (f_id, d, p1) in faculty_period_active_vars
                                and (f_id, d, p2) in faculty_period_active_vars
                            ):
                                act_p = faculty_period_active_vars[(f_id, d, p)]
                                act_p1 = faculty_period_active_vars[(f_id, d, p1)]
                                act_p2 = faculty_period_active_vars[(f_id, d, p2)]
                                is_3_consec = cp.NewBoolVar(f"cont3_{f_slug}_{d}_{p}")
                                cp.Add(act_p + act_p1 + act_p2 - 2 <= is_3_consec)
                                objective_terms.append(-penalty_3_consec * is_3_consec)

        # Faculty break preference between distinct sessions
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
                            and p != request.lunch_period
                            and p1 != request.lunch_period
                            and (f_id, d, p) in faculty_period_active_vars
                            and (f_id, d, p1) in faculty_period_active_vars
                        ):
                            act_p = faculty_period_active_vars[(f_id, d, p)]
                            act_p1 = faculty_period_active_vars[(f_id, d, p1)]
                            same_lab_cont = [
                                W[(u["id"], f_id, d, p)]
                                for u in scheduling_units
                                if u["is_lab"] and u["duration"] == 2 and f_id in u["candidate_faculty"]
                                and (u["id"], f_id, d, p) in W
                            ]
                            is_pair = cp.NewBoolVar(f"pair_{f_slug}_{d}_{p}")
                            cp.Add(act_p + act_p1 - sum(same_lab_cont) - 1 <= is_pair)
                            objective_terms.append(-break_weight * is_pair)

        # 6.3 Prefer End of Day Free Periods (Periods 6 & 7)
        end_rule = next((r for r in active_soft_rules if r.get("rule_type") == "PREFER_END_OF_DAY_FREE" and r.get("is_enabled", True)), None)
        if end_rule:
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
                            objective_terms.append(end_weight * is_free)

        # 6.4 Prefer Morning Theory Sessions (Periods 1, 2, 3)
        morning_rule = next((r for r in active_soft_rules if r.get("rule_type") == "PREFER_MORNING_THEORY" and r.get("is_enabled", True)), None)
        if morning_rule:
            morning_weight = int(morning_rule.get("weight", 4.0))
            morning_periods = morning_rule.get("parameters", {}).get("morning_periods") or [1, 2, 3]
            for unit in scheduling_units:
                if not unit["is_lab"]:
                    u_id = unit["id"]
                    for d in days:
                        for p in morning_periods:
                            if (u_id, d, p) in Y:
                                objective_terms.append(morning_weight * Y[(u_id, d, p)])

        # 6.5 Prefer Afternoon Practical Sessions (Periods 4, 5, 6, 7)
        afternoon_rule = next((r for r in active_soft_rules if r.get("rule_type") == "PREFER_AFTERNOON_PRACTICAL" and r.get("is_enabled", True)), None)
        if afternoon_rule:
            afternoon_weight = int(afternoon_rule.get("weight", 5.0))
            afternoon_periods = afternoon_rule.get("parameters", {}).get("afternoon_periods") or [4, 5, 6, 7]
            for unit in scheduling_units:
                if unit["is_lab"]:
                    u_id = unit["id"]
                    for d in days:
                        for p in afternoon_periods:
                            if (u_id, d, p) in Y:
                                objective_terms.append(afternoon_weight * Y[(u_id, d, p)])

        # 6.6 Avoid Repeated Subject on Same Day (Theory + Lab of same course)
        repeat_rule = next((r for r in active_soft_rules if r.get("rule_type") == "AVOID_REPEATED_SUBJECT_SAME_DAY" and r.get("is_enabled", True)), None)
        if repeat_rule:
            repeat_penalty = int(repeat_rule.get("weight", 8.0))
            for s in subjects:
                th_units = [u for u in scheduling_units if u["subject"].id == s.id and not u["is_lab"]]
                lab_units = [u for u in scheduling_units if u["subject"].id == s.id and u["is_lab"]]
                if th_units and lab_units:
                    for d in days:
                        th_vars = [Y[(u["id"], d, p)] for u in th_units for p in periods if (u["id"], d, p) in Y]
                        lab_vars = [Y[(u["id"], d, p)] for u in lab_units for p in periods if (u["id"], d, p) in Y]
                        if th_vars and lab_vars:
                            has_repeat = cp.NewBoolVar(f"rep_{slug_name(s.id)}_{d}")
                            cp.Add(sum(th_vars) + sum(lab_vars) - 1 <= has_repeat)
                            objective_terms.append(-repeat_penalty * has_repeat)

        # 6.7 Even Weekly Subject Distribution (Spread across distinct days)
        dist_rule = next((r for r in active_soft_rules if r.get("rule_type") == "EVEN_WEEKLY_DISTRIBUTION" and r.get("is_enabled", True)), None)
        if dist_rule:
            dist_weight = int(dist_rule.get("weight", 8.0))
            for s in subjects:
                sub_th_units = [u for u in scheduling_units if u["subject"].id == s.id and not u["is_lab"] and not u.get("is_tutorial", False)]
                if len(sub_th_units) >= 2:
                    for d in days:
                        th_day_vars = [Y[(u["id"], d, p)] for u in sub_th_units for p in periods if (u["id"], d, p) in Y]
                        if th_day_vars:
                            day_used = cp.NewBoolVar(f"dist_{slug_name(s.id)}_{d}")
                            cp.Add(sum(th_day_vars) == day_used)
                            objective_terms.append(dist_weight * day_used)

                sub_tut_units = [u for u in scheduling_units if u["subject"].id == s.id and not u["is_lab"] and u.get("is_tutorial", False)]
                if len(sub_tut_units) >= 2:
                    for d in days:
                        tut_day_vars = [Y[(u["id"], d, p)] for u in sub_tut_units for p in periods if (u["id"], d, p) in Y]
                        if tut_day_vars:
                            tut_day_used = cp.NewBoolVar(f"dist_tut_{slug_name(s.id)}_{d}")
                            cp.Add(sum(tut_day_vars) == tut_day_used)
                            objective_terms.append(dist_weight * tut_day_used)

        # 6.8 Theory-Lab Separation Preference (Buffer spacing beyond hard adjacency)
        sep_rule = next((r for r in active_soft_rules if r.get("rule_type") == "THEORY_LAB_SEPARATION" and r.get("is_enabled", True)), None)
        if sep_rule:
            sep_penalty = int(sep_rule.get("weight", 6.0))
            for f_id in all_faculty_ids:
                for d in days:
                    for p in periods:
                        lab_vars = [
                            W[(u["id"], f_id, d, p)]
                            for u in scheduling_units
                            if u["is_lab"] and f_id in u["candidate_faculty"]
                            and (u["id"], f_id, d, p) in W
                        ]
                        if not lab_vars:
                            continue
                        for buffer_p in (p - 2, p + 3):
                            if buffer_p in periods and buffer_p != request.lunch_period:
                                th_buf = [
                                    W[(u["id"], f_id, d, buffer_p)]
                                    for u in scheduling_units
                                    if not u["is_lab"] and f_id in u["candidate_faculty"]
                                    and (u["id"], f_id, d, buffer_p) in W
                                ]
                                for lv in lab_vars:
                                    for tv in th_buf:
                                        is_buf = cp.NewBoolVar(f"buf_{slug_name(f_id)}_{d}_{p}_{buffer_p}")
                                        cp.Add(lv + tv - 1 <= is_buf)
                                        objective_terms.append(-sep_penalty * is_buf)

        # 6.9 Subject Suitability & Department Specialization Match
        suit_rule = next((r for r in active_soft_rules if r.get("rule_type") == "SUBJECT_SUITABILITY" and r.get("is_enabled", True)), None)
        if suit_rule:
            suit_weight = int(suit_rule.get("weight", 4.0))
            for unit in scheduling_units:
                u_id = unit["id"]
                sub = unit["subject"]
                sub_dept = getattr(sub, "department_id", None)
                for f_id in unit["candidate_faculty"]:
                    if (u_id, f_id) in Z:
                        prof = effective_faculty_profiles.get(f_id)
                        p_dept = getattr(prof, "department_id", None) if prof else None
                        if sub_dept and p_dept == sub_dept:
                            objective_terms.append(suit_weight * Z[(u_id, f_id)])

        # 6.10 Compact Schedule & Gap Minimization
        gap_rule = next((r for r in active_soft_rules if r.get("rule_type") == "AVOID_GAPS_SPREAD" and r.get("is_enabled", True)), None)
        if gap_rule:
            gap_weight = int(gap_rule.get("weight", 6.0))
            if gap_weight > 0:
                for (u, d, p), var in Y.items():
                    if p <= 4:
                        objective_terms.append(max(1, int(gap_weight * 0.5)) * var)

        # 6.11 Baseline Timetable Placement Reward
        for unit in scheduling_units:
            for (u, d, p), var in Y.items():
                if u == unit["id"]:
                    objective_terms.append(2 * var)

        # 6.12 Soft Subject Instructor Consistency
        # Encourages assigning the same faculty member across lectures of the same subject in this section
        for s_id in subject_ids:
            same_sub_units = [u for u in scheduling_units if u["subject"].id == s_id and not u["is_lab"]]
            if len(same_sub_units) >= 2:
                for idx in range(len(same_sub_units) - 1):
                    u1 = same_sub_units[idx]["id"]
                    u2 = same_sub_units[idx + 1]["id"]
                    shared_cands = set(same_sub_units[idx]["candidate_faculty"]).intersection(
                        set(same_sub_units[idx + 1]["candidate_faculty"])
                    )
                    for f_id in shared_cands:
                        if (u1, f_id) in Z and (u2, f_id) in Z:
                            same_fac = cp.NewBoolVar(f"same_{slug_name(u1)}_{slug_name(u2)}_{slug_name(f_id)}")
                            cp.Add(Z[(u1, f_id)] + Z[(u2, f_id)] - 1 <= same_fac)
                            objective_terms.append(10 * same_fac)

        if objective_terms:
            cp.Maximize(sum(objective_terms))

        # -------------------------------------------------------------
        # 7. Solve
        # -------------------------------------------------------------
        solver = cp_model.CpSolver()
        solver.parameters.max_time_in_seconds = request.max_solve_time_seconds or 10.0
        solver.parameters.num_workers = 1
        status = solver.Solve(cp)

        status_name = solver.StatusName(status)
        logger.info("CP-SAT Solver finished with status: %s", status_name)

        if status not in (cp_model.OPTIMAL, cp_model.FEASIBLE):
            diagnostics = {
                "status": status_name,
                "scheduling_units_count": len(scheduling_units),
                "available_rooms_count": len(available_rooms),
                "available_labs_count": len(available_labs),
                "unsatisfied_reasons": [
                    "Required laboratory duration or capacity constraints violated.",
                    "Theory-lab adjacency restriction conflict with available timetable slots.",
                    "Faculty workload maximum hours reached for one or more candidates.",
                    "Faculty double-booking conflict across external department timetables.",
                    "Dean-locked institutional slot conflicts with mandatory core blocks.",
                ],
            }
            return TimetableGenerationResponse(
                status=status_name,
                timetable_id=timetable_id,
                slots_generated=0,
                slots=[],
                diagnostics=diagnostics,
                validation_messages=[
                    f"Solver could not generate an optimal timetable (Status: {status_name}). "
                    f"Please review faculty workload limits, lab availability, and locked slots."
                ],
            )

        # -------------------------------------------------------------
        # 8. Extract Generated Slots and Decision Explanations
        # -------------------------------------------------------------
        generated_slots: List[Dict[str, Any]] = list(locked_slots_generated)
        assignment_explanations: List[Dict[str, Any]] = []

        for unit in scheduling_units:
            u_id = unit["id"]
            sub = unit["subject"]
            is_lab = unit["is_lab"]
            batch = unit["batch"]
            dur = unit["duration"]
            b_size = unit["student_count"]
            cand_facs = unit["candidate_faculty"]
            allotted_facs = unit.get("allotted_faculty_ids", [])
            co_facs = unit.get("co_faculty_ids", [])

            # Identify dynamically selected faculty via Z[u, f] == 1
            selected_fac_id = None
            for f_id in cand_facs:
                if (u_id, f_id) in Z and solver.Value(Z[(u_id, f_id)]) == 1:
                    selected_fac_id = f_id
                    break

            if not selected_fac_id:
                selected_fac_id = cand_facs[0] if cand_facs else (allotted_facs[0] if allotted_facs else "fac_unassigned")

            fac_prof = effective_faculty_profiles.get(selected_fac_id)
            fac_name = fac_prof.name if fac_prof else selected_fac_id

            # Determine decision explanation
            pref_rank = faculty_subject_rank.get((selected_fac_id, sub.id))
            is_allotted = selected_fac_id in allotted_facs
            if pref_rank is not None:
                asgn_type = "PREFERENCE"
                is_fallback = False
                reason = f"Assigned based on Rank {pref_rank} faculty preference"
            elif is_allotted:
                asgn_type = "ORIGINAL_ALLOTMENT"
                is_fallback = False
                reason = "Assigned to pre-allotted faculty (no preference submitted)"
            else:
                asgn_type = "FALLBACK"
                is_fallback = True
                reason = f"Assigned fallback faculty '{fac_name}' because higher-ranked/allotted faculty was unavailable or conflicted."

            assignment_explanations.append({
                "unit_id": u_id,
                "subject_id": sub.id,
                "subject_name": sub.course_name,
                "selected_faculty_id": selected_fac_id,
                "selected_faculty_name": fac_name,
                "is_originally_allotted": is_allotted,
                "preference_rank": pref_rank,
                "assignment_type": asgn_type,
                "is_fallback": is_fallback,
                "reason": reason,
            })

            # Find placed day and start period via Y[u, d, p] == 1
            for (u, d, p), var in Y.items():
                if u == u_id and solver.Value(var) == 1:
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

                    sess_id = f"sess_{u_id}_{d}_{p}"

                    for offset in range(dur):
                        slot_p = p + offset
                        start_h = 8 + slot_p
                        end_h = 9 + slot_p
                        is_tut = bool(unit.get("is_tutorial", False))
                        if is_lab:
                            sess_type = "LAB"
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
                            "subject_code": getattr(sub, "code", None) or getattr(sub, "course_code", None),
                            "subject_name": getattr(sub, "course_name", None) or getattr(sub, "title", None),
                            "faculty_id": selected_fac_id,
                            "faculty_name": fac_name,
                            "co_faculty_ids": co_facs,
                            "room_id": assigned_room if not is_lab else None,
                            "lab_id": assigned_lab if is_lab else None,
                            "is_lab": is_lab,
                            "is_tutorial": is_tut,
                            "session_type": sess_type,
                            "is_external_lab": is_external,
                            "is_provisional_room": getattr(effective_fixed_room, "is_provisional", True) if not is_lab else False,
                            "room_name": effective_fixed_room.name if not is_lab else None,
                            "batch": batch,
                            "batch_student_count": b_size if is_lab else None,
                            "duration_slots": 1,
                            "session_duration_slots": dur,
                            "practical_session_id": sess_id if is_lab else None,
                            "allocation_status": "SCHEDULED",
                            "allocation_notes": f"OR-Tools CP-SAT Dynamic: {reason}",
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

        validation_result = schedule_validator.validate_slots(
            slots=slots_as_models,
            subjects_map=subs_map,
            faculty_map=effective_faculty_profiles,
            rooms_map=rooms_map,
            labs_map=labs_map,
            institutional_locked_slots=institutional_locked_slots,
            institutional_duties=institutional_duties,
        )

        return TimetableGenerationResponse(
            status=status_name,
            timetable_id=timetable_id,
            slots_generated=len(generated_slots),
            slots=generated_slots,
            diagnostics={
                "status": status_name,
                "objective_value": solver.ObjectiveValue(),
                "wall_time_seconds": solver.WallTime(),
                "branches": solver.NumBranches(),
                "conflicts": solver.NumConflicts(),
                "is_valid": validation_result.is_valid,
                "error_count": validation_result.error_count,
                "assignment_explanations": assignment_explanations,
            },
            validation_messages=[
                f"Successfully generated timetable with {len(generated_slots)} slots.",
                f"Preserved {len(locked_slots_generated)} Dean-locked slots.",
                f"Validation passed: {validation_result.is_valid} with {validation_result.error_count} errors.",
            ],
        )


timetable_solver = TimetableSolverEngine()
