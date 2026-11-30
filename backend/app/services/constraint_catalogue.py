"""
Structured Allowlisted Constraint Catalogue and Categories for AQS.

Defines:
1. Supported allowlisted soft constraints with default weights, priorities, and parameters.
2. Protected hard constraints (immutable, cannot be disabled or modified via NLP).
3. Precedence and scope rules (INSTITUTION, BASIC_SCIENCE, DEPARTMENT).
"""

from typing import Dict, Any, List, Optional
from enum import Enum
from pydantic import BaseModel, Field
from app.models.entities import SoftConstraintCategory, ConstraintScopeType, utc_now_iso


class ConstraintPriorityLevel(str, Enum):
    LOW = "LOW"
    MEDIUM = "MEDIUM"
    HIGH = "HIGH"
    VERY_HIGH = "VERY_HIGH"
    CRITICAL = "CRITICAL"


class CatalogueConstraint(BaseModel):
    constraint_id: str
    name: str
    description: str
    category: str
    default_priority: int = 2
    priority_level: ConstraintPriorityLevel = ConstraintPriorityLevel.MEDIUM
    default_weight: float = 10.0
    is_hard_constraint: bool = False
    supported_scopes: List[str] = Field(default_factory=lambda: ["INSTITUTION", "BASIC_SCIENCE", "DEPARTMENT"])
    default_parameters: Dict[str, Any] = Field(default_factory=dict)
    solver_objective_term: str = ""
    example_prompts: List[str] = Field(default_factory=list)


# ---------------------------------------------------------------------------
# 1. ALLOWLISTED SOFT CONSTRAINTS CATALOGUE
# ---------------------------------------------------------------------------
SUPPORTED_SOFT_CONSTRAINTS: Dict[str, CatalogueConstraint] = {
    "FACULTY_SUBJECT_PREFERENCES": CatalogueConstraint(
        constraint_id="FACULTY_SUBJECT_PREFERENCES",
        name="Faculty Subject Preferences",
        description="Awards highest priority to faculty finalized subject preferences (Rank 1 > Rank 2 > Rank 3).",
        category=SoftConstraintCategory.FACULTY_PREFERENCE.value,
        default_priority=5,
        priority_level=ConstraintPriorityLevel.VERY_HIGH,
        default_weight=20.0,
        default_parameters={"rank_1_multiplier": 1.0, "rank_2_multiplier": 0.7, "rank_3_multiplier": 0.4},
        solver_objective_term="sum(Reward(rank) * (weight / 15.0) * Z[u, f])",
        example_prompts=[
            "Increase the importance of faculty preferences",
            "Give highest priority to faculty subject choices",
            "Respect faculty ranked preferences",
        ],
    ),
    "AVOID_CONTINUOUS_CLASSES": CatalogueConstraint(
        constraint_id="AVOID_CONTINUOUS_CLASSES",
        name="Avoid 3+ Continuous Classes",
        description="Allows 2 consecutive classes for faculty; penalizes 3 or more consecutive teaching sessions.",
        category=SoftConstraintCategory.ADJACENCY.value,
        default_priority=4,
        priority_level=ConstraintPriorityLevel.HIGH,
        default_weight=10.0,
        default_parameters={"max_consecutive": 2},
        solver_objective_term="-penalty_3_consec * is_3_consec",
        example_prompts=[
            "Avoid giving faculty more than two continuous classes",
            "Do not schedule 3 back-to-back classes for teachers",
            "Limit continuous lectures to at most 2",
        ],
    ),
    "FACULTY_BREAK_PREFERENCE": CatalogueConstraint(
        constraint_id="FACULTY_BREAK_PREFERENCE",
        name="Faculty Break Preference",
        description="Prefers a scheduled break period between distinct teaching sessions whenever feasible.",
        category=SoftConstraintCategory.ADJACENCY.value,
        default_priority=3,
        priority_level=ConstraintPriorityLevel.MEDIUM,
        default_weight=6.0,
        default_parameters={},
        solver_objective_term="-break_pref_penalty * is_pair",
        example_prompts=[
            "Give faculty a break between long teaching sessions",
            "Prefer breaks between classes whenever feasible",
            "Avoid scheduling consecutive classes where possible",
        ],
    ),
    "PREFER_END_OF_DAY_FREE": CatalogueConstraint(
        constraint_id="PREFER_END_OF_DAY_FREE",
        name="Prefer Faculty Free at End of Day",
        description="Prefers keeping late periods (periods 6 and 7) free for research, evaluation, and meetings.",
        category=SoftConstraintCategory.COMPACTNESS.value,
        default_priority=3,
        priority_level=ConstraintPriorityLevel.MEDIUM,
        default_weight=6.0,
        default_parameters={"free_periods": [6, 7]},
        solver_objective_term="+end_weight * is_free[f, d, p]",
        example_prompts=[
            "Keep faculty free during the last period whenever possible",
            "Prefer keeping late afternoon periods free for teachers",
            "Reduce the importance of keeping the last period free",
        ],
    ),
    "THEORY_LAB_SEPARATION": CatalogueConstraint(
        constraint_id="THEORY_LAB_SEPARATION",
        name="Theory/Lab Separation Preference",
        description="Prefers spacing between theory and practical sessions for the same faculty member beyond the mandatory adjacency restriction.",
        category=SoftConstraintCategory.ADJACENCY.value,
        default_priority=4,
        priority_level=ConstraintPriorityLevel.HIGH,
        default_weight=12.0,
        default_parameters={"buffer_periods": 1},
        solver_objective_term="-buffer_penalty * is_adjacent_buffer",
        example_prompts=[
            "Avoid theory classes immediately before or after practical sessions",
            "Prefer separating theory classes from lab sessions",
            "Give faculty time before starting lab sessions",
        ],
    ),
    "EVEN_WEEKLY_DISTRIBUTION": CatalogueConstraint(
        constraint_id="EVEN_WEEKLY_DISTRIBUTION",
        name="Even Weekly Subject Distribution",
        description="Distributes theory classes evenly across the days of the week rather than clustering them on consecutive days.",
        category=SoftConstraintCategory.SPREAD.value,
        default_priority=3,
        priority_level=ConstraintPriorityLevel.MEDIUM,
        default_weight=8.0,
        default_parameters={},
        solver_objective_term="+spread_weight * sum(day_has_subject[s, d])",
        example_prompts=[
            "Try to distribute classes evenly across the week",
            "Spread course lectures across multiple days",
            "Avoid clustering all subject classes on consecutive days",
        ],
    ),
    "PREFER_MORNING_THEORY": CatalogueConstraint(
        constraint_id="PREFER_MORNING_THEORY",
        name="Morning Theory Preference",
        description="Prefers scheduling theory lecture classes during morning periods (periods 1, 2, and 3).",
        category=SoftConstraintCategory.COMPACTNESS.value,
        default_priority=2,
        priority_level=ConstraintPriorityLevel.LOW,
        default_weight=4.0,
        default_parameters={"morning_periods": [1, 2, 3]},
        solver_objective_term="+morning_weight * Y[u_th, d, p]",
        example_prompts=[
            "Prefer morning sessions for theory classes",
            "Schedule lectures in the first three periods",
            "Keep theory classes in the morning",
        ],
    ),
    "PREFER_AFTERNOON_PRACTICAL": CatalogueConstraint(
        constraint_id="PREFER_AFTERNOON_PRACTICAL",
        name="Afternoon Practical Preference",
        description="Prefers scheduling 2-hour laboratory sessions during afternoon periods (periods 4, 5, 6, and 7).",
        category=SoftConstraintCategory.COMPACTNESS.value,
        default_priority=2,
        priority_level=ConstraintPriorityLevel.LOW,
        default_weight=5.0,
        default_parameters={"afternoon_periods": [4, 5, 6, 7]},
        solver_objective_term="+afternoon_weight * Y[u_lab, d, p]",
        example_prompts=[
            "Prefer practical sessions in the afternoon",
            "Schedule lab sessions after lunch",
            "Remove the preference for afternoon practical sessions",
        ],
    ),
    "AVOID_REPEATED_SUBJECT_SAME_DAY": CatalogueConstraint(
        constraint_id="AVOID_REPEATED_SUBJECT_SAME_DAY",
        name="Avoid Repeated Subject on Same Day",
        description="Avoids scheduling both a theory lecture and a laboratory session of the same subject on the same day.",
        category=SoftConstraintCategory.SPREAD.value,
        default_priority=3,
        priority_level=ConstraintPriorityLevel.MEDIUM,
        default_weight=8.0,
        default_parameters={},
        solver_objective_term="-repeat_weight * same_day_th_lab[s, d]",
        example_prompts=[
            "Avoid scheduling the same subject multiple times on the same day",
            "Do not schedule both theory and lab of a course on the same day",
            "Separate theory and practical days for the same course",
        ],
    ),
    "SUBJECT_SUITABILITY": CatalogueConstraint(
        constraint_id="SUBJECT_SUITABILITY",
        name="Subject Suitability & General Fallback",
        description="Rewards matching faculty specialization as a soft preference, while permitting general fallback to avoid infeasibility.",
        category=SoftConstraintCategory.FACULTY_PREFERENCE.value,
        default_priority=1,
        priority_level=ConstraintPriorityLevel.LOW,
        default_weight=4.0,
        default_parameters={},
        solver_objective_term="+suitability_weight * Z[u, f]",
        example_prompts=[
            "Assign faculty matching department specialization",
            "Reward subject suitability match",
        ],
    ),
    "AVOID_GAPS_SPREAD": CatalogueConstraint(
        constraint_id="AVOID_GAPS_SPREAD",
        name="Compact Student Schedule",
        description="Avoids isolated single-period idle gaps in student daily schedules.",
        category=SoftConstraintCategory.SPREAD.value,
        default_priority=3,
        priority_level=ConstraintPriorityLevel.MEDIUM,
        default_weight=6.0,
        default_parameters={},
        solver_objective_term="+compact_weight * is_compact[d, p]",
        example_prompts=[
            "Minimize gaps between lectures for students",
            "Avoid isolated free periods in student timetables",
            "Make student schedules compact",
        ],
    ),
    "COORDINATOR_WORKLOAD_REDUCTION": CatalogueConstraint(
        constraint_id="COORDINATOR_WORKLOAD_REDUCTION",
        name="Coordinator Workload Reduction",
        description="Reduces teaching workload target for departmental and institutional coordinators.",
        category=SoftConstraintCategory.WORKLOAD.value,
        default_priority=3,
        priority_level=ConstraintPriorityLevel.MEDIUM,
        default_weight=10.0,
        default_parameters={"reduction_hours": 3},
        solver_objective_term="Deducted from available teaching capacity before solve",
        example_prompts=[
            "Reduce coordinator teaching hours by 3 hours",
            "Give academic coordinators fewer teaching sessions",
        ],
    ),
}

# ---------------------------------------------------------------------------
# 2. PROTECTED HARD CONSTRAINTS (IMMUTABLE, STRICTLY NOT MODIFIABLE VIA NLP)
# ---------------------------------------------------------------------------
PROTECTED_HARD_CONSTRAINTS: Dict[str, Dict[str, Any]] = {
    "HARD_FACULTY_NO_OVERLAP": {
        "name": "Faculty Simultaneous Clash Prevention",
        "description": "A faculty member cannot teach more than one lecture, lab, duty, or external session at the same time.",
        "enforcement": "SUM(W[u, f, d, p]) <= 1 and external_faculty_busy == 0",
        "is_immutable": True,
    },
    "HARD_ROOM_NO_OVERLAP": {
        "name": "Room Double-Booking Prevention",
        "description": "A classroom cannot host more than one lecture session at the same time.",
        "enforcement": "SUM(X[u, d, p, v]) <= 1 and external_rooms_busy == 0",
        "is_immutable": True,
    },
    "HARD_LAB_NO_OVERLAP": {
        "name": "Laboratory Double-Booking Prevention",
        "description": "A laboratory facility cannot host more than one session at the same time.",
        "enforcement": "SUM(X[u, d, p, lab_v]) <= 1 and external_labs_busy == 0",
        "is_immutable": True,
    },
    "HARD_LUNCH_BREAK": {
        "name": "Mandatory Institutional Lunch Break",
        "description": "No academic teaching sessions can start or span across the designated institutional lunch period (Period 4 / Period 5).",
        "enforcement": "Y[u, d, lunch_period] == 0 for all units",
        "is_immutable": True,
    },
    "HARD_DEAN_LOCKED_SLOTS": {
        "name": "Dean Institutional Locked Slots Preservation",
        "description": "Pre-reserved institutional activity slots locked by the Dean cannot be overwritten or displaced.",
        "enforcement": "Y[u, l_day, l_p] == 0 and assigned faculty blocked",
        "is_immutable": True,
    },
    "HARD_MAX_WORKLOAD": {
        "name": "Statutory Faculty Maximum Workload Limit",
        "description": "Faculty weekly teaching hours cannot exceed regulatory designation ceilings (16 hrs Asst Prof, 14 hrs Assoc Prof/Prof, 8 hrs HoD, 4 hrs Dean).",
        "enforcement": "SUM(dur * Z[u, f]) <= faculty_available_capacity[f]",
        "is_immutable": True,
    },
    "HARD_THEORY_LAB_ADJACENCY": {
        "name": "Theory-Lab Adjacency Restriction",
        "description": "No theory lecture can be scheduled immediately before (p-1) or immediately after (p+2) a faculty member's 2-hour lab session.",
        "enforcement": "W[u_lab, f, d, p] + W[u_th, f, d, p-1] <= 1 and W[u_lab, f, d, p] + W[u_th, f, d, p+2] <= 1",
        "is_immutable": True,
    },
    "HARD_THEORY_MAX_ONE_PER_DAY": {
        "name": "Single Theory Lecture per Subject per Day",
        "description": "At most one theory lecture session of the same subject can be scheduled in a section on any given day.",
        "enforcement": "SUM(Y[u_th, d, p] for p in periods) <= 1",
        "is_immutable": True,
    },
}
