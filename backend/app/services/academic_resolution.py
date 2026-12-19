"""
Shared Academic Subject Resolution & Preference Snapshot Services for AQS.

1. Deterministic section-specific subject filtering by (semester, department_id, cycle, stream)
   without guessing missing section cycle/stream metadata from section letters.
2. Authoritative preference ranking resolution (`hod_modified_preferences` precedence) and
   immutable generation-time preference approval snapshots.
"""

from datetime import datetime, timezone
from typing import Any, Dict, List, Optional, Tuple


APPROVED_PREFERENCE_STATUSES = {
    "APPROVED",
    "MODIFIED_AND_APPROVED",
    "FINALIZED",
    "ACCEPTED",
}

PENDING_PREFERENCE_STATUSES = {
    "PENDING",
    "SUBMITTED",
    "UNDER_REVIEW",
}


def utc_now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


def _norm_str(val: Optional[Any]) -> str:
    return str(val or "").strip().lower()


VALID_SECTION_CYCLES = {"PHYSICS", "CHEMISTRY"}
VALID_SUBJECT_CYCLES = {"PHYSICS", "CHEMISTRY", "BOTH"}
VALID_SECTION_STREAMS = {"CSE", "EEE", "ECE", "ME", "CV", "CIVIL", "AIDS", "AIML", "ISE"}


def validate_cycle_value(cycle: Optional[str], allow_both: bool = False) -> Optional[str]:
    """Validates and normalizes cycle metadata; rejects unknown cycle names."""
    if cycle is None or not str(cycle).strip():
        return None
    norm = str(cycle).strip().upper()
    allowed = VALID_SUBJECT_CYCLES if allow_both else VALID_SECTION_CYCLES
    if norm not in allowed:
        raise ValueError(
            f"Invalid cycle '{cycle}'. Expected one of: {', '.join(sorted(allowed))}."
        )
    return norm


def validate_stream_value(stream: Optional[str]) -> Optional[str]:
    """Validates and normalizes stream metadata; rejects unknown stream codes."""
    if stream is None or not str(stream).strip():
        return None
    norm = str(stream).strip().upper()
    if norm not in VALID_SECTION_STREAMS:
        raise ValueError(
            f"Invalid stream '{stream}'. Expected one of: {', '.join(sorted(VALID_SECTION_STREAMS))}."
        )
    return norm


def detect_first_year_ambiguity(subjects: List[Dict[str, Any]]) -> Dict[str, bool]:
    """Detects whether a First-Year subject pool mixes multiple cycles or streams."""
    cycles = set()
    streams = set()
    for sub in subjects:
        c = _norm_str(sub.get("cycle"))
        if c and c != "both":
            cycles.add(c)
        for c_item in (sub.get("cycles") or []):
            cn = _norm_str(c_item)
            if cn and cn != "both":
                cycles.add(cn)
        st = _norm_str(sub.get("stream"))
        if st and st not in ("all", "common", "both"):
            streams.add(st)
    return {
        "has_mixed_cycles": len(cycles) > 1,
        "has_mixed_streams": len(streams) > 1,
    }


def filter_subjects_for_section_metadata(
    subjects: List[Dict[str, Any]],
    semester: Optional[int] = None,
    cycle: Optional[str] = None,
    stream: Optional[str] = None,
) -> Dict[str, Any]:
    """
    Filters subject dicts using explicit semester, cycle, and stream metadata.
    Never guesses missing cycle/stream from section letters.
    """
    norm_cycle = _norm_str(cycle)
    norm_stream = _norm_str(stream)

    matched: List[Dict[str, Any]] = []
    for sub in subjects:
        if semester is not None and sub.get("semester") is not None:
            if int(sub["semester"]) != int(semester):
                continue

        if norm_cycle:
            sub_cycle = _norm_str(sub.get("cycle"))
            sub_cycles = [_norm_str(c) for c in (sub.get("cycles") or []) if c]
            cycle_ok = (
                sub_cycle == norm_cycle
                or sub_cycle == "both"
                or norm_cycle in sub_cycles
                or "both" in sub_cycles
            )
            if not cycle_ok:
                continue

        if norm_stream:
            sub_stream = _norm_str(sub.get("stream"))
            # Enforce stream isolation: do not mix EEE subjects into CSE sections or vice versa
            if sub_stream and sub_stream != norm_stream and sub_stream not in ("all", "common", "both"):
                continue

        matched.append(sub)

    return {
        "subjects": matched,
        "missing_cycle": bool(semester in (1, 2) and not norm_cycle),
        "missing_stream": bool(semester in (1, 2) and not norm_stream),
    }


def summarize_unmapped_sections(sections: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
    """Identifies First-Year or general sections missing explicit cycle or stream metadata."""
    unmapped: List[Dict[str, Any]] = []
    for sec in sections:
        sem = sec.get("semester")
        if sem in (1, 2):
            missing = []
            if not sec.get("cycle"):
                missing.append("cycle")
            if not sec.get("stream"):
                missing.append("stream")
            if missing:
                unmapped.append({
                    "section_id": sec.get("id"),
                    "academic_year": sec.get("academic_year"),
                    "semester": sem,
                    "section": sec.get("section"),
                    "missing_fields": missing,
                })
    return unmapped


def get_effective_ranked_preferences(pref_doc: Any) -> List[Dict[str, Any]]:
    """
    Returns authoritative ranked preferences for a faculty preference document.
    When HOD modified preferences (`hod_modified_preferences`) are present,
    they take precedence over the original faculty submission.
    """
    if isinstance(pref_doc, dict):
        mod = pref_doc.get("hod_modified_preferences")
        raw = mod if mod is not None and len(mod) > 0 else (pref_doc.get("preferences") or [])
    else:
        mod = getattr(pref_doc, "hod_modified_preferences", None)
        raw = mod if mod is not None and len(mod) > 0 else (getattr(pref_doc, "preferences", None) or [])

    normalized: List[Dict[str, Any]] = []
    for item in raw:
        if isinstance(item, dict):
            normalized.append(dict(item))
        elif hasattr(item, "model_dump"):
            normalized.append(item.model_dump())
    return normalized


def is_preference_approved_status(status_val: Optional[Any]) -> bool:
    s = str(getattr(status_val, "value", status_val) or "").strip().upper()
    return s in APPROVED_PREFERENCE_STATUSES


def is_preference_pending_status(status_val: Optional[Any]) -> bool:
    s = str(getattr(status_val, "value", status_val) or "").strip().upper()
    return s in PENDING_PREFERENCE_STATUSES


def build_generation_preference_snapshot(
    preference_docs: List[Any],
    academic_year: str,
    semester: int,
    department_id: Optional[str],
    faculty_ids_in_scope: Optional[List[str]] = None,
) -> Tuple[List[Dict[str, Any]], Dict[str, Any]]:
    """
    Builds an immutable generation-time preference snapshot without altering
    permanent preference approval statuses in Firestore.

    - Approved (`APPROVED`, `MODIFIED_AND_APPROVED`, `FINALIZED`, `ACCEPTED`):
      source = "HOD_APPROVED"
    - Pending (`PENDING`, `SUBMITTED`, `UNDER_REVIEW`):
      source = "PENDING_FALLBACK_SNAPSHOT" (used for this generation only)
    - No preference / rejected / empty:
      source = "NO_PREFERENCES" (faculty stays eligible without penalty)
    """
    captured_at = utc_now_iso()
    frozen_solver_prefs: List[Dict[str, Any]] = []
    snapshot_entries: List[Dict[str, Any]] = []
    seen_fac_ids = set()

    pending_fallback_count = 0
    approved_count = 0

    for doc in preference_docs or []:
        d = doc.model_dump() if hasattr(doc, "model_dump") else dict(doc)
        fac_id = d.get("faculty_id")
        if not fac_id:
            continue
        seen_fac_ids.add(fac_id)

        raw_status = str(getattr(d.get("status"), "value", d.get("status")) or "NOT_SUBMITTED").upper()
        effective = get_effective_ranked_preferences(d)

        if is_preference_approved_status(raw_status):
            approval_source = "HOD_APPROVED"
            approved_count += 1
        elif is_preference_pending_status(raw_status):
            approval_source = "PENDING_FALLBACK_SNAPSHOT"
            pending_fallback_count += 1
        else:
            approval_source = "NO_PREFERENCES"
            effective = []

        if effective and approval_source in ("HOD_APPROVED", "PENDING_FALLBACK_SNAPSHOT"):
            frozen_copy = dict(d)
            frozen_copy["preferences"] = effective
            frozen_copy["hod_modified_preferences"] = None  # already normalized into preferences
            frozen_solver_prefs.append(frozen_copy)

        snapshot_entries.append({
            "faculty_id": fac_id,
            "faculty_name": d.get("faculty_name"),
            "preference_id": d.get("id"),
            "preference_version": int(d.get("version") or 1),
            "permanent_status": raw_status,
            "approval_source": approval_source,
            "approved_by": d.get("approved_by") or d.get("finalized_by"),
            "approved_at": d.get("approved_at") or d.get("finalized_at"),
            "submitted_at": d.get("submitted_at") or d.get("updated_at"),
            "effective_subject_ids": [p.get("subject_id") for p in effective if p.get("subject_id")],
            "captured_at": captured_at,
        })

    for fid in sorted(set(faculty_ids_in_scope or []) - seen_fac_ids):
        snapshot_entries.append({
            "faculty_id": fid,
            "preference_id": None,
            "preference_version": 0,
            "permanent_status": "NOT_SUBMITTED",
            "approval_source": "NO_PREFERENCES",
            "effective_subject_ids": [],
            "captured_at": captured_at,
        })

    snapshot_meta = {
        "captured_at": captured_at,
        "academic_year": academic_year,
        "semester": semester,
        "department_id": department_id,
        "approved_count": approved_count,
        "pending_fallback_count": pending_fallback_count,
        "total_faculty_entries": len(snapshot_entries),
        "entries": snapshot_entries,
    }
    return frozen_solver_prefs, snapshot_meta
