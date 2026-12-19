import hashlib
import json
from typing import Any, Dict, List


_FINGERPRINT_FIELDS = (
    "id",
    "day",
    "slot_number",
    "period",
    "subject_id",
    "faculty_id",
    "co_faculty_ids",
    "room_id",
    "lab_id",
    "section",
    "department_id",
    "is_locked",
    "is_lab",
    "is_practical",
    "batch",
    "duration_slots",
    "session_duration_slots",
    "is_tutorial",
    "is_common_event",
    "common_event_id",
    "practical_session_id",
    "scheduling_unit_id",
    "session_start_period",
    "required_batch_count",
    "required_faculty_count",
)


def schedule_state_fingerprint(slots: List[Dict[str, Any]]) -> str:
    canonical = []
    for slot in slots:
        normalized = {field: slot.get(field) for field in _FINGERPRINT_FIELDS}
        normalized["co_faculty_ids"] = sorted(slot.get("co_faculty_ids") or [])
        canonical.append(normalized)
    canonical.sort(key=lambda slot: str(slot.get("id") or ""))
    encoded = json.dumps(canonical, sort_keys=True, separators=(",", ":"), default=str)
    return hashlib.sha256(encoded.encode("utf-8")).hexdigest()
