"""
Natural-Language Processing and Intent Classification Engine for Soft Constraints in AQS.

Converts plain English scheduling instructions into structured, validated, and allowlisted
soft constraint operations for Google OR-Tools CP-SAT.

Safety Guarantees:
1. Hard Constraint Lockdown: Requests that attempt to disable room clash prevention,
   faculty double-booking prevention, lunch break, Dean-locked slots, or regulatory workload limits
   are explicitly intercepted, marked UNSAFE / REJECTED, and cannot reach the solver.
2. Zero Arbitrary Code: Operates via strict allowlisted rule types from constraint_catalogue.
3. Controlled Interpretation: Categorizes intents into ADD, REMOVE, MODIFY, QUERY.
4. Confidence Evaluation: Low-confidence or ambiguous prompts flag requires_clarification.
5. Unsupported Rule Rejection: Unsupported rules are explicitly flagged as unsupported rather than guessing.
6. Two-Phase Preview & Confirm: Generates an immutable preview requiring explicit user confirmation.
"""

import re
from typing import Dict, Any, Optional, Tuple, List
import logging
from app.models.entities import SoftConstraintCategory, ConstraintScopeType
from app.services.constraint_catalogue import (
    SUPPORTED_SOFT_CONSTRAINTS,
    PROTECTED_HARD_CONSTRAINTS,
    CatalogueConstraint,
)

logger = logging.getLogger("aqs.constraint_nlp")

# Dangerous requests that violate hard constraints
HARD_CONSTRAINT_VIOLATION_PATTERNS = [
    (r"(allow|permit|ignore|enable)?\s*double[\s\-_]*book", "Hard constraint: Faculty and room double-booking prevention cannot be disabled."),
    (r"(allow|ignore|bypass|permit|disable|make\s+optional)\s*(all\s+)?(faculty\s+|room\s+|lab\s+|schedule\s+|timetable\s+)*(clash(es)?|collision(s)?)", "Hard constraint: Room, laboratory, and schedule clash prevention cannot be bypassed."),
    (r"ignore\s*(all\s+)?(schedule\s+|timetable\s+)?clashes?", "Hard constraint: Clash detection is a mandatory institutional rule."),
    (r"(make|treat)\s*(all\s+)?(faculty\s+|room\s+|lab\s+|schedule\s+|timetable\s+)*(clash(es)?|collision(s)?)\s*(optional|permissive|allowed)", "Hard constraint: Room, laboratory, and schedule clash prevention cannot be bypassed."),
    (r"(skip|remove|bypass|ignore|cancel|disable|override)\s*(the\s+)?lunch", "Hard constraint: The mandatory institutional lunch period cannot be overridden."),
    (r"(remove|delete|cancel|bypass|override|disable)\s*(the\s+)?dean[\s\-_]*lock", "Hard constraint: Dean-locked slots are institutionally immutable."),
    (r"(override|bypass|disable)\s*dean", "Hard constraint: Dean institutional assignments cannot be modified by soft rules."),
    (r"(exceed|increase|raise|bypass|ignore)\s*(faculty\s+)?(workload|weekly\s+hours|maximum\s+limit|hours\s+limit)", "Hard constraint: Faculty maximum weekly workload cannot be breached."),
    (r"(workload\s+limit\s+to|hours\s+limit\s+to)\s*(2[0-9]|3[0-9]|4[0-9])", "Hard constraint: Faculty maximum weekly workload limit cannot exceed regulatory ceiling."),
    (r"(allow|permit|schedule)\s*multiple\s*(classes|sessions)\s*at\s*the\s*same\s*time\s*for\s*(a\s+)?(teacher|faculty|room)", "Hard constraint: Concurrent double-booking is forbidden."),
]

# Department name to ID mapping
DEPT_NAME_MAP = {
    "ai and ds": "dept_aids",
    "ai & ds": "dept_aids",
    "aids": "dept_aids",
    "ai and ml": "dept_aiml",
    "ai & ml": "dept_aiml",
    "aiml": "dept_aiml",
    "computer science": "dept_cse",
    "cse": "dept_cse",
    "electronics": "dept_ece",
    "ece": "dept_ece",
    "mechanical": "dept_mech",
    "mech": "dept_mech",
    "civil": "dept_civil",
    "basic science": "dept_basic_science",
    "first year": "dept_basic_science",
    "mathematics": "dept_math",
    "physics": "dept_physics",
    "chemistry": "dept_chemistry",
    "humanities": "dept_humanities",
}


class ConstraintNLPService:
    """Safe, allowlisted NLP parser for scheduling preferences."""

    @staticmethod
    def inspect_for_hard_constraint_violations(text: str) -> Optional[str]:
        """Detects if instruction attempts to tamper with protected hard constraints."""
        lower = text.lower()
        for pattern, msg in HARD_CONSTRAINT_VIOLATION_PATTERNS:
            if re.search(pattern, lower):
                return msg
        return None

    @staticmethod
    def detect_scope(text: str, default_dept: Optional[str] = None) -> Tuple[str, str]:
        """Detects the intended scope (INSTITUTION vs BASIC_SCIENCE vs DEPARTMENT)."""
        lower = text.lower()

        # Check basic science or first year mention
        if "basic science" in lower or "first year" in lower or "physics cycle" in lower or "chemistry cycle" in lower:
            return ConstraintScopeType.BASIC_SCIENCE.value, "BASIC_SCIENCE"

        # Check department mention
        for name, d_id in DEPT_NAME_MAP.items():
            if re.search(rf"\b{re.escape(name)}\b", lower):
                return ConstraintScopeType.DEPARTMENT.value, d_id

        # Check all faculty / institutional
        if "all faculty" in lower or "institution" in lower or "college" in lower or "everyone" in lower or "campus" in lower:
            return ConstraintScopeType.INSTITUTION.value, "ALL"

        if default_dept:
            if str(default_dept).lower() in ("dept_basic_science", "dept_firstyear", "firstyear", "none"):
                return ConstraintScopeType.BASIC_SCIENCE.value, "BASIC_SCIENCE"
            return ConstraintScopeType.DEPARTMENT.value, default_dept

        return ConstraintScopeType.INSTITUTION.value, "ALL"

    @staticmethod
    def detect_intent(text: str) -> str:
        """Categorizes high-level user intent: ADD, REMOVE, MODIFY, QUERY."""
        lower = text.lower()
        if re.search(r"\b(remove|delete|drop|cancel|clear|turn off|disable|deactivate)\b", lower):
            return "REMOVE"
        if re.search(r"\b(increase|boost|raise|higher|decrease|lower|reduce|change weight|set weight|more priority|less priority)\b", lower):
            return "MODIFY"
        if re.search(r"\b(what are|show me|list|view|display|check active|current constraints)\b", lower):
            return "QUERY"
        return "ADD"

    def parse_instruction(
        self, instruction: str, caller_department_id: Optional[str] = None
    ) -> Dict[str, Any]:
        """
        Parses natural language instruction and generates a structured preview.
        Maps plain English to allowlisted constraint catalogue.
        """
        clean_text = instruction.strip()
        lower = clean_text.lower()

        # 1. Hard Constraint Safety Check
        safety_error = self.inspect_for_hard_constraint_violations(clean_text)
        if safety_error:
            return {
                "operation": "REJECTED",
                "intent": "REJECTED",
                "target_rule_type": "BLOCKED",
                "constraint_id": "BLOCKED",
                "rule_name": "Hard Constraint Protection",
                "category": "HARD_CONSTRAINT",
                "scope_type": "INSTITUTION",
                "scope_id": "ALL",
                "weight": 0.0,
                "priority": 0,
                "parameters": {},
                "explanation": f"Safety Violation: {safety_error}",
                "is_safe": False,
                "safety_message": safety_error,
                "rejection_reason": safety_error,
                "confidence_score": 0.0,
                "requires_confirmation": False,
                "requires_clarification": False,
                "is_supported": False,
            }

        # 2. Scope Detection
        scope_type, scope_id = self.detect_scope(clean_text, caller_department_id)

        # 3. Intent Detection
        intent = self.detect_intent(clean_text)

        # 4. Allowlisted Constraint Mapping & Parameter Extraction
        target_rule: Optional[str] = None
        parameters: Dict[str, Any] = {}
        confidence = 0.95
        matched_category = ""
        rule_name = ""
        explanation = ""
        default_weight = 10.0
        priority = 3

        # Rule Pattern 1: Afternoon practical sessions
        if (
            re.search(r"(afternoon|after\s+lunch|post\s+lunch).*(practical|lab)", lower)
            or re.search(r"(practical|lab).*(afternoon|after\s+lunch|post\s+lunch)", lower)
        ):
            target_rule = "PREFER_AFTERNOON_PRACTICAL"
            parameters = {"afternoon_periods": [4, 5, 6, 7]}
            if intent == "REMOVE":
                explanation = "Remove the preference for scheduling laboratory sessions in afternoon periods."
            else:
                explanation = "Prefer scheduling 2-hour laboratory sessions during afternoon periods (periods 4, 5, 6, and 7)."

        # Rule Pattern 2: Morning theory sessions
        elif (
            re.search(r"(morning|early|before\s+lunch|pre\s+lunch|first\s*(three|3)\s*periods).*(theory|lecture|class)", lower)
            or re.search(r"(theory|lecture|class).*(morning|early|before\s+lunch|pre\s+lunch|first\s*(three|3)\s*periods)", lower)
        ):
            target_rule = "PREFER_MORNING_THEORY"
            parameters = {"morning_periods": [1, 2, 3]}
            if intent == "REMOVE":
                explanation = "Remove the preference for scheduling theory lecture classes in morning periods."
            else:
                explanation = "Prefer scheduling theory lecture classes during morning periods (periods 1, 2, and 3)."

        # Rule Pattern 3: Avoid repeated subject on same day
        elif (
            re.search(r"(same\s+subject|same\s+course|repeated\s+subject).*(same\s+day|multiple\s+times|twice)", lower)
            or re.search(r"(multiple\s+times|more\s+than\s+once|twice).*(same\s+subject|same\s+course)", lower)
            or re.search(r"(separate|split)\s+theory\s+and\s+(lab|practical)", lower)
        ):
            target_rule = "AVOID_REPEATED_SUBJECT_SAME_DAY"
            parameters = {}
            if intent == "REMOVE":
                explanation = "Allow multiple sessions of the same subject on the same day without soft penalty."
            else:
                explanation = "Avoid scheduling both a theory lecture and a practical lab of the same subject on the same day."

        # Rule Pattern 4: Even weekly distribution
        elif (
            re.search(r"(distribute|spread|balance).*(evenly|across.*(week|days)|over\s+the\s+week)", lower)
            or re.search(r"even(ly)?\s*(weekly\s+)?(distribution|spread)", lower)
        ):
            target_rule = "EVEN_WEEKLY_DISTRIBUTION"
            parameters = {}
            if intent == "REMOVE":
                explanation = "Disable even weekly subject distribution preference."
            else:
                explanation = "Distribute theory classes evenly across days of the academic week rather than clustering them."

        # Rule Pattern 5: Faculty break preference
        elif (
            re.search(r"(break|rest|interval)\s*(between|for\s+faculty|between\s+classes|between\s+sessions)", lower)
            or re.search(r"(prefer|give|allow|provide)\s*(faculty\s+)?(a\s+)?break", lower)
            or re.search(r"time\s+between\s+classes", lower)
        ):
            target_rule = "FACULTY_BREAK_PREFERENCE"
            parameters = {}
            if intent == "REMOVE":
                explanation = "Disable preferred breaks between distinct faculty teaching sessions."
            else:
                explanation = "Prefer a scheduled break between distinct teaching sessions for faculty whenever feasible."

        # Rule Pattern 6: Continuous Classes (3+ consecutive)
        elif (
            re.search(r"(continuous|back-to-back|consecutive)", lower)
            and re.search(r"(class|session|lecture|teaching|limit|avoid|two|2|three|3)", lower)
        ):
            target_rule = "AVOID_CONTINUOUS_CLASSES"
            parameters = {"max_consecutive": 2}
            if intent == "REMOVE":
                explanation = "Disable the soft penalty for faculty having 3 or more continuous classes."
            else:
                explanation = "Allow at most 2 consecutive classes; penalize 3 or more continuous teaching sessions for faculty."

        # Rule Pattern 7: End of day free periods (last period, periods 6 & 7)
        elif (
            re.search(r"(end\s+of\s+(the\s+)?day|last\s+period|final\s+period|late\s+period|period\s*6\s*and\s*7|late\s+afternoon\s+free)", lower)
            or re.search(r"(free|no\s+classes)\s*(at\s+the\s+end|in\s+the\s+last\s+period|during\s+late\s+periods)", lower)
            or re.search(r"keep\s+faculty\s+free", lower)
        ):
            target_rule = "PREFER_END_OF_DAY_FREE"
            parameters = {"free_periods": [6, 7]}
            if intent == "REMOVE":
                explanation = "Remove the preference for keeping faculty free during the last period."
            elif intent == "MODIFY" and re.search(r"(reduce|lower|decrease|less)", lower):
                explanation = "Reduce the importance of keeping faculty free during the last period."
            else:
                explanation = "Prefer keeping faculty free during late periods (periods 6 and 7) whenever possible."

        # Rule Pattern 8: Theory-Lab separation / adjacency preference
        elif (
            re.search(r"(theory.*(before|after).*(practical|lab)|(practical|lab).*(before|after).*theory)", lower)
            or re.search(r"(separat(e|ing)|space\s+between|buffer\s+between).*(theory.*(lab|practical)|(lab|practical).*theory)", lower)
        ):
            target_rule = "THEORY_LAB_SEPARATION"
            parameters = {"buffer_periods": 1}
            if intent == "REMOVE":
                explanation = "Remove additional theory/lab separation buffer preference (mandatory adjacency restriction remains strictly enforced)."
            else:
                explanation = "Prefer separation between theory lectures and laboratory sessions for the same faculty member."

        # Rule Pattern 9: Faculty Subject Preferences priority
        elif (
            re.search(r"(faculty\s+preference|subject\s+preference|ranked\s+preference|faculty\s+choice)", lower)
            or re.search(r"(importance\s+of\s+faculty\s+preference|respect\s+faculty\s+preference|honor\s+faculty\s+choice)", lower)
        ):
            target_rule = "FACULTY_SUBJECT_PREFERENCES"
            parameters = {"rank_1_multiplier": 1.0, "rank_2_multiplier": 0.7, "rank_3_multiplier": 0.4}
            if intent == "MODIFY":
                if re.search(r"(increase|boost|raise|higher|more)", lower):
                    explanation = "Increase the optimization weight and importance of faculty finalized subject preferences."
                else:
                    explanation = "Reduce the optimization weight of faculty finalized subject preferences."
            else:
                explanation = "Award highest optimization priority to faculty finalized subject preferences (Rank 1 > Rank 2 > Rank 3)."

        # Rule Pattern 10: Compact Schedule Gaps
        elif re.search(r"(compact\s+schedule|minimize\s+gaps?|idle\s+periods?|free\s+periods?\s+in\s+student|gaps?\s+between\s+lectures)", lower):
            target_rule = "AVOID_GAPS_SPREAD"
            parameters = {}
            explanation = "Avoid isolated single-period idle gaps in daily student schedules."

        # Rule Pattern 11: Coordinator Workload Reduction
        elif (
            re.search(r"coordinator.*(fewer|less|reduce|reduction).*(hours|workload|sessions|classes|teaching)", lower)
            or re.search(r"reduce.*coordinator.*(hours|workload|teaching)", lower)
            or re.search(r"(give|allow).*coordinator.*(fewer|less)", lower)
        ):
            target_rule = "COORDINATOR_WORKLOAD_REDUCTION"
            reduction = 3
            match_num = re.search(r"(\d+)\s*(hours|hrs)", lower)
            if match_num:
                reduction = int(match_num.group(1))
            parameters = {"reduction_hours": reduction}
            explanation = f"Reduce coordinator teaching target by {reduction} hours per week."

        # Rule Pattern 12: General Subject Suitability
        elif re.search(r"(specialization|suitability|matching\s+faculty|department\s+specialization|specialized\s+faculty)", lower):
            target_rule = "SUBJECT_SUITABILITY"
            parameters = {}
            explanation = "Reward faculty specialization matching while allowing general fallback."

        # 5. Unsupported or Ambiguous Instruction Handling
        if not target_rule:
            # Check if text is completely unrelated to academic timetable constraints
            is_nonsense = len(clean_text.split()) < 3 or re.search(
                r"(weather|rain|coffee|lunch menu|holiday|salary|wifi|bus|cricket|exam date)", lower
            )
            return {
                "operation": "UNSUPPORTED",
                "intent": "QUERY" if intent == "QUERY" else "UNSUPPORTED",
                "target_rule_type": "UNSUPPORTED",
                "constraint_id": "UNSUPPORTED",
                "rule_name": "Unsupported Instruction",
                "category": "GENERAL",
                "scope_type": scope_type,
                "scope_id": scope_id,
                "weight": 0.0,
                "priority": 0,
                "parameters": {},
                "explanation": (
                    f"The instruction '{clean_text}' does not match any allowlisted soft constraint rule in the catalogue. "
                    "Supported constraints include: Faculty preferences, avoiding 3+ continuous classes, "
                    "faculty breaks, end-of-day free periods, morning theory, afternoon practicals, "
                    "theory/lab separation, even weekly distribution, and avoiding repeated subjects."
                ),
                "is_safe": True,
                "safety_message": None,
                "confidence_score": 0.25 if is_nonsense else 0.45,
                "requires_confirmation": False,
                "requires_clarification": True,
                "is_supported": False,
            }

        # 6. Resolve Metadata from Catalogue
        cat_rule = SUPPORTED_SOFT_CONSTRAINTS[target_rule]
        rule_name = cat_rule.name
        matched_category = cat_rule.category
        default_weight = cat_rule.default_weight
        priority = cat_rule.default_priority

        # 7. Extract requested weight
        requested_weight = default_weight
        match_explicit_weight = re.search(r"(to\s+weight|weight\s+to|weight\s*=\s*)\s*(\d+(\.\d+)?)", lower)
        if match_explicit_weight:
            requested_weight = float(match_explicit_weight.group(2))
            intent = "MODIFY"
        elif intent == "MODIFY":
            if re.search(r"(increase|boost|raise|higher|more)", lower):
                requested_weight = min(35.0, default_weight + 5.0)
            elif re.search(r"(reduce|lower|decrease|less)", lower):
                requested_weight = max(1.0, default_weight - 3.0)

        # Determine operation code for API compatibility
        if intent == "REMOVE":
            operation = "DISABLE"
        elif intent == "MODIFY":
            operation = "UPDATE_WEIGHT"
        else:
            operation = "ENABLE"

        return {
            "operation": operation,
            "intent": intent,
            "target_rule_type": target_rule,
            "constraint_id": target_rule,
            "rule_name": rule_name,
            "category": matched_category,
            "scope_type": scope_type,
            "scope_id": scope_id,
            "weight": requested_weight,
            "current_weight": default_weight,
            "requested_weight": requested_weight,
            "priority": priority,
            "parameters": parameters,
            "explanation": explanation,
            "is_safe": True,
            "safety_message": None,
            "confidence_score": confidence,
            "requires_confirmation": True,
            "requires_clarification": False,
            "is_supported": True,
        }

    async def apply_constraint_operation(
        self,
        request_data: Dict[str, Any],
        user_context: Optional[Any] = None,
    ) -> Dict[str, Any]:
        """
        Validates authorization and atomically saves/updates the soft constraint in Firestore
        with persistent audit logging.
        """
        from app.services.constraint_manager import constraint_manager
        from app.models.entities import UserRole

        op = (request_data.get("operation") or request_data.get("intent") or "ENABLE").upper()
        rule_type = request_data.get("target_rule_type") or request_data.get("constraint_id")
        if not rule_type or rule_type in ("BLOCKED", "UNSUPPORTED"):
            raise ValueError("Cannot apply an invalid or unsupported constraint rule.")

        scope_type = request_data.get("scope_type", "INSTITUTION")
        scope_id = request_data.get("scope_id", "ALL")

        # RBAC Check: Department coordinators can only modify their own department's scope
        caller_role = "COORDINATOR"
        user_id = "user"
        if user_context and hasattr(user_context, "role"):
            caller_role = user_context.role.value if hasattr(user_context.role, "value") else str(user_context.role)
            caller_dept = getattr(user_context, "department_id", None)
            is_admin = getattr(user_context, "is_admin", False) or user_context.role in (
                UserRole.ADMIN, UserRole.PRINCIPAL, UserRole.CHIEF_COORDINATOR
            )
            user_id = getattr(user_context, "uid", "user")

            if user_context.role == UserRole.DEAN:
                raise PermissionError("Access denied: Dean role is restricted to Institutional Classrooms & Laboratories management.")

            if not is_admin:
                if scope_type == "INSTITUTION":
                    raise PermissionError("Only Institutional Admin or Principal can modify institution-wide soft constraints.")
                if scope_type == "DEPARTMENT" and caller_dept and scope_id != caller_dept:
                    raise PermissionError(f"Unauthorized: You cannot modify constraints for department '{scope_id}'.")
                if scope_type == "BASIC_SCIENCE" and caller_role != UserRole.BASIC_SCIENCE_COORDINATOR.value:
                    raise PermissionError("Only Basic Science Coordinator or Admin can modify Basic Science cycle constraints.")

        # Resolve rule metadata from catalogue
        cat_meta = SUPPORTED_SOFT_CONSTRAINTS.get(rule_type)
        rule_name = request_data.get("rule_name") or (cat_meta.name if cat_meta else rule_type)
        category = request_data.get("category") or (cat_meta.category if cat_meta else "GENERAL")
        from app.services.constraint_manager import validate_constraint_weight
        raw_w = request_data.get("weight") if request_data.get("weight") is not None else (
            request_data.get("requested_weight") or (cat_meta.default_weight if cat_meta else 10.0)
        )
        weight = validate_constraint_weight(raw_w)
        priority = int(request_data.get("priority") or (cat_meta.default_priority if cat_meta else 2))
        parameters = request_data.get("parameters") or (cat_meta.default_parameters if cat_meta else {})

        # Generate deterministic rule ID
        scope_slug = scope_id.lower().replace("dept_", "")
        rule_id = f"sc_{rule_type.lower()}_{scope_slug}"

        if op in ("DISABLE", "REMOVE"):
            is_enabled = False
            action_code = "DISABLE" if op == "DISABLE" else "REMOVE"
            result = await constraint_manager.save_constraint(
                {
                    "id": rule_id,
                    "name": rule_name,
                    "rule_type": rule_type,
                    "category": category,
                    "is_enabled": is_enabled,
                    "priority": priority,
                    "weight": weight,
                    "scope_type": scope_type,
                    "scope_id": scope_id,
                    "parameters": parameters,
                    "source": "natural_language",
                },
                user_id=user_id,
                user_role=caller_role,
                action=action_code,
            )
            return {"status": "DISABLED", "constraint": result}

        else:  # ADD, ENABLE, MODIFY, UPDATE_WEIGHT, CHANGE_SCOPE
            result = await constraint_manager.save_constraint(
                {
                    "id": rule_id,
                    "name": rule_name,
                    "rule_type": rule_type,
                    "category": category,
                    "is_enabled": True,
                    "priority": priority,
                    "weight": weight,
                    "scope_type": scope_type,
                    "scope_id": scope_id,
                    "parameters": parameters,
                    "source": "natural_language",
                },
                user_id=user_id,
                user_role=caller_role,
                action=op,
            )
            return {"status": "APPLIED", "constraint": result}


constraint_nlp_service = ConstraintNLPService()
