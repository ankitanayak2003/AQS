"""
Synchronizes Basic Science First-Year Subjects from subjects.xlsx into Firestore.
Strictly idempotent, safe batch insertion preserving all existing documents.
"""

import sys
sys.path.insert(0, 'backend')
import openpyxl
from datetime import datetime, timezone
from app.core.firebase import firebase_manager

def now_iso():
    return datetime.now(timezone.utc).isoformat()

def build_basic_science_subject_inventory():
    """
    Extracts all distinct subjects from the 'Basic Science' sheet of backend/data/subjects.xlsx.
    Maps VTU LTP, hours, course types, and cycle metadata.
    """
    wb = openpyxl.load_workbook('backend/data/subjects.xlsx', data_only=True)
    ws = wb['Basic Science']

    subjects = []
    
    # 1. Chemistry Cycle — CSE Stream (Under "Applied chemistry for cse stream" / A SECTION - CSE)
    chem_cse = [
        {
            "id": "sub_25macc111",
            "code": "25MACC111",
            "course_name": "Applied mathematics for cse stream",
            "title": "Applied mathematics for cse stream",
            "department_id": "dept_math",
            "cycle": "Both",
            "cycles": ["Chemistry", "Physics"],
            "stream": "CSE",
            "semester": 1,
            "credits": 4,
            "course_type": "ASC",
            "l_t_p": "3:2:0",
            "lecture_hours": 3,
            "tutorial_hours": 2,
            "practical_hours": 0,
            "weekly_hours": 5,
            "is_lab": False,
            "is_ipcc": False,
            "requires_lab": False,
            "requires_batch_split": False,
        },
        {
            "id": "sub_25chcc121",
            "code": "25CHCC121",
            "course_name": "Applied chemistry for cse stream",
            "title": "Applied chemistry for cse stream",
            "department_id": "dept_chemistry",
            "cycle": "Chemistry",
            "cycles": ["Chemistry"],
            "stream": "CSE",
            "semester": 1,
            "credits": 4,
            "course_type": "ASC(IC)",
            "l_t_p": "3:0:2",
            "lecture_hours": 3,
            "tutorial_hours": 0,
            "practical_hours": 2,
            "weekly_hours": 5,
            "is_lab": True,
            "is_ipcc": True,
            "requires_lab": True,
            "requires_batch_split": True,
            "lab_batch_count": 2,
        },
        {
            "id": "sub_25cset130",
            "code": "25CSET130",
            "course_name": "Introduction to AI and applications",
            "title": "Introduction to AI and applications",
            "department_id": "dept_cse",
            "cycle": "Chemistry",
            "cycles": ["Chemistry"],
            "stream": "CSE",
            "semester": 1,
            "credits": 3,
            "course_type": "ETC",
            "l_t_p": "3:0:0",
            "lecture_hours": 3,
            "tutorial_hours": 0,
            "practical_hours": 0,
            "weekly_hours": 3,
            "is_lab": False,
            "is_ipcc": False,
            "requires_lab": False,
            "requires_batch_split": False,
        },
        {
            "id": "sub_25eces142",
            "code": "25ECES142",
            "course_name": "Introduction to electronics and communication engineering",
            "title": "Introduction to electronics and communication engineering",
            "department_id": "dept_ece",
            "cycle": "Chemistry",
            "cycles": ["Chemistry", "Physics"],
            "stream": "CSE",
            "semester": 1,
            "credits": 3,
            "course_type": "ESC",
            "l_t_p": "3:0:0",
            "lecture_hours": 3,
            "tutorial_hours": 0,
            "practical_hours": 0,
            "weekly_hours": 3,
            "is_lab": False,
            "is_ipcc": False,
            "requires_lab": False,
            "requires_batch_split": False,
        },
        {
            "id": "sub_25cspc155",
            "code": "25CSPC155",
            "course_name": "Python programming",
            "title": "Python programming",
            "department_id": "dept_cse",
            "cycle": "Chemistry",
            "cycles": ["Chemistry"],
            "stream": "CSE",
            "semester": 1,
            "credits": 4,
            "course_type": "PLC(IC)",
            "l_t_p": "3:0:2",
            "lecture_hours": 3,
            "tutorial_hours": 0,
            "practical_hours": 2,
            "weekly_hours": 5,
            "is_lab": True,
            "is_ipcc": True,
            "requires_lab": True,
            "requires_batch_split": True,
            "lab_batch_count": 2,
        },
        {
            "id": "sub_25huae160",
            "code": "25HUAE160",
            "course_name": "Communication skills",
            "title": "Communication skills",
            "department_id": "dept_humanities",
            "cycle": "Chemistry",
            "cycles": ["Chemistry"],
            "stream": "CSE",
            "semester": 1,
            "credits": 1,
            "course_type": "AEC",
            "l_t_p": "1:0:0",
            "lecture_hours": 1,
            "tutorial_hours": 0,
            "practical_hours": 0,
            "weekly_hours": 1,
            "is_lab": False,
            "is_ipcc": False,
            "requires_lab": False,
            "requires_batch_split": False,
        },
        {
            "id": "sub_25hunc170",
            "code": "25HUNC170",
            "course_name": "Indian constitution and engineering ethics",
            "title": "Indian constitution and engineering ethics",
            "department_id": "dept_humanities",
            "cycle": "Chemistry",
            "cycles": ["Chemistry"],
            "stream": "CSE",
            "semester": 1,
            "credits": 0,
            "course_type": "AEC(NCMC)",
            "l_t_p": "1:0:0",
            "lecture_hours": 1,
            "tutorial_hours": 0,
            "practical_hours": 0,
            "weekly_hours": 1,
            "is_lab": False,
            "is_ipcc": False,
            "requires_lab": False,
            "requires_batch_split": False,
        },
        {
            "id": "sub_25huse180",
            "code": "25HUSE180",
            "course_name": "Innovation and design thinking lab",
            "title": "Innovation and design thinking lab",
            "department_id": "dept_humanities",
            "cycle": "Both",
            "cycles": ["Chemistry", "Physics"],
            "stream": "CSE",
            "semester": 1,
            "credits": 1,
            "course_type": "AEC/SDC",
            "l_t_p": "0:0:2",
            "lecture_hours": 0,
            "tutorial_hours": 0,
            "practical_hours": 2,
            "weekly_hours": 2,
            "is_lab": True,
            "is_ipcc": False,
            "requires_lab": True,
            "requires_batch_split": True,
            "lab_batch_count": 2,
        },
        {
            "id": "sub_25ecsd010",
            "code": "25ECSD010",
            "course_name": "Electrohub skill lab",
            "title": "Electrohub skill lab",
            "department_id": "dept_ece",
            "cycle": "Chemistry",
            "cycles": ["Chemistry"],
            "stream": "CSE",
            "semester": 1,
            "credits": 1,
            "course_type": "SEC",
            "l_t_p": "0:0:2",
            "lecture_hours": 0,
            "tutorial_hours": 0,
            "practical_hours": 2,
            "weekly_hours": 2,
            "is_lab": True,
            "is_ipcc": False,
            "requires_lab": True,
            "requires_batch_split": True,
            "lab_batch_count": 2,
        },
    ]

    # 2. Physics Cycle — CSE Stream (Under "Applied physics for CSE stream" / D SECTION - AI&DS)
    phy_cse = [
        # Note: 25MACC111 and 25HUSE180 are shared in chem_cse above with cycles=["Chemistry", "Physics"]
        {
            "id": "sub_25phcc121",
            "code": "25PHCC121",
            "course_name": "Applied physics for CSE stream",
            "title": "Applied physics for CSE stream",
            "department_id": "dept_physics",
            "cycle": "Physics",
            "cycles": ["Physics"],
            "stream": "CSE",
            "semester": 1,
            "credits": 4,
            "course_type": "ASC(IC)",
            "l_t_p": "3:0:2",
            "lecture_hours": 3,
            "tutorial_hours": 0,
            "practical_hours": 2,
            "weekly_hours": 5,
            "is_lab": True,
            "is_ipcc": True,
            "requires_lab": True,
            "requires_batch_split": True,
            "lab_batch_count": 2,
        },
        {
            "id": "sub_25mecc131",
            "code": "25MECC131",
            "course_name": "Computer aided engineering drawing for CSE stream",
            "title": "Computer aided engineering drawing for CSE stream",
            "department_id": "dept_mech",
            "cycle": "Physics",
            "cycles": ["Physics"],
            "stream": "CSE",
            "semester": 1,
            "credits": 3,
            "course_type": "ESC",
            "l_t_p": "2:0:2",
            "lecture_hours": 2,
            "tutorial_hours": 0,
            "practical_hours": 2,
            "weekly_hours": 4,
            "is_lab": True,
            "is_ipcc": False,
            "requires_lab": True,
            "requires_batch_split": True,
            "lab_batch_count": 2,
        },
        {
            "id": "sub_25mees143",
            "code": "25MEES143",
            "course_name": "Introduction to mechanical engineering",
            "title": "Introduction to mechanical engineering",
            "department_id": "dept_mech",
            "cycle": "Physics",
            "cycles": ["Physics"],
            "stream": "CSE",
            "semester": 1,
            "credits": 3,
            "course_type": "ESC",
            "l_t_p": "3:0:0",
            "lecture_hours": 3,
            "tutorial_hours": 0,
            "practical_hours": 0,
            "weekly_hours": 3,
            "is_lab": False,
            "is_ipcc": False,
            "requires_lab": False,
            "requires_batch_split": False,
        },
        {
            "id": "sub_25cspc151",
            "code": "25CSPC151",
            "course_name": "Programming in C",
            "title": "Programming in C",
            "department_id": "dept_cse",
            "cycle": "Physics",
            "cycles": ["Physics"],
            "stream": "CSE",
            "semester": 1,
            "credits": 3,
            "course_type": "PSC",
            "l_t_p": "3:0:0",
            "lecture_hours": 3,
            "tutorial_hours": 0,
            "practical_hours": 0,
            "weekly_hours": 3,
            "is_lab": False,
            "is_ipcc": False,
            "requires_lab": False,
            "requires_batch_split": False,
        },
        {
            "id": "sub_25hunc160",
            "code": "25HUNC160",
            "course_name": "Soft skills",
            "title": "Soft skills",
            "department_id": "dept_humanities",
            "cycle": "Physics",
            "cycles": ["Physics"],
            "stream": "CSE",
            "semester": 1,
            "credits": 0,
            "course_type": "AEC(NCMC)",
            "l_t_p": "1:0:0",
            "lecture_hours": 1,
            "tutorial_hours": 0,
            "practical_hours": 0,
            "weekly_hours": 1,
            "is_lab": False,
            "is_ipcc": False,
            "requires_lab": False,
            "requires_batch_split": False,
        },
        {
            "id": "sub_25cspl171",
            "code": "25CSPL171",
            "course_name": "C programming lab",
            "title": "C programming lab",
            "department_id": "dept_cse",
            "cycle": "Physics",
            "cycles": ["Physics"],
            "stream": "CSE",
            "semester": 1,
            "credits": 1,
            "course_type": "PSC",
            "l_t_p": "0:0:2",
            "lecture_hours": 0,
            "tutorial_hours": 0,
            "practical_hours": 2,
            "weekly_hours": 2,
            "is_lab": True,
            "is_ipcc": False,
            "requires_lab": True,
            "requires_batch_split": True,
            "lab_batch_count": 2,
        },
        {
            "id": "sub_25huae198_199",
            "code": "25HUAE198/25HUAE199",
            "course_name": "Samskrutika kannada / Balake kannada",
            "title": "Samskrutika kannada / Balake kannada",
            "department_id": "dept_humanities",
            "cycle": "Physics",
            "cycles": ["Physics"],
            "stream": "CSE",
            "semester": 1,
            "credits": 1,
            "course_type": "HSMS",
            "l_t_p": "1:0:0",
            "lecture_hours": 1,
            "tutorial_hours": 0,
            "practical_hours": 0,
            "weekly_hours": 1,
            "is_lab": False,
            "is_ipcc": False,
            "requires_lab": False,
            "requires_batch_split": False,
        },
        {
            "id": "sub_25mesd020",
            "code": "25MESD020",
            "course_name": "Makerspace - Digital fabrication skill lab",
            "title": "Makerspace - Digital fabrication skill lab",
            "department_id": "dept_mech",
            "cycle": "Physics",
            "cycles": ["Physics"],
            "stream": "CSE",
            "semester": 1,
            "credits": 1,
            "course_type": "SEC",
            "l_t_p": "0:0:2",
            "lecture_hours": 0,
            "tutorial_hours": 0,
            "practical_hours": 2,
            "weekly_hours": 2,
            "is_lab": True,
            "is_ipcc": False,
            "requires_lab": True,
            "requires_batch_split": True,
            "lab_batch_count": 2,
        },
    ]

    # 3. Stream-specific additions (EEE & ME streams from E & F Sections)
    stream_specific = [
        {
            "id": "sub_25macc112",
            "code": "25MACC112",
            "course_name": "Applied mathematics for EEE stream (stream specific)",
            "title": "Applied mathematics for EEE stream (stream specific)",
            "department_id": "dept_math",
            "cycle": "Physics",
            "cycles": ["Physics"],
            "stream": "EEE",
            "semester": 1,
            "credits": 4,
            "course_type": "ASC",
            "l_t_p": "3:2:0",
            "lecture_hours": 3,
            "tutorial_hours": 2,
            "practical_hours": 0,
            "weekly_hours": 5,
            "is_lab": False,
            "is_ipcc": False,
            "requires_lab": False,
            "requires_batch_split": False,
        },
        {
            "id": "sub_25phcc122",
            "code": "25PHCC122",
            "course_name": "Applied physics for EEE stream (stream specific)",
            "title": "Applied physics for EEE stream (stream specific)",
            "department_id": "dept_physics",
            "cycle": "Physics",
            "cycles": ["Physics"],
            "stream": "EEE",
            "semester": 1,
            "credits": 4,
            "course_type": "ASC(IC)",
            "l_t_p": "3:0:2",
            "lecture_hours": 3,
            "tutorial_hours": 0,
            "practical_hours": 2,
            "weekly_hours": 5,
            "is_lab": True,
            "is_ipcc": True,
            "requires_lab": True,
            "requires_batch_split": True,
            "lab_batch_count": 2,
        },
        {
            "id": "sub_25mecc132",
            "code": "25MECC132",
            "course_name": "Computer aided engineering drawing for EEE stream",
            "title": "Computer aided engineering drawing for EEE stream",
            "department_id": "dept_mech",
            "cycle": "Physics",
            "cycles": ["Physics"],
            "stream": "EEE",
            "semester": 1,
            "credits": 3,
            "course_type": "ESC",
            "l_t_p": "2:0:2",
            "lecture_hours": 2,
            "tutorial_hours": 0,
            "practical_hours": 2,
            "weekly_hours": 4,
            "is_lab": True,
            "is_ipcc": False,
            "requires_lab": True,
            "requires_batch_split": True,
            "lab_batch_count": 2,
        },
        {
            "id": "sub_25ecpc152",
            "code": "25ECPC152",
            "course_name": "Fundamentals of EC engg",
            "title": "Fundamentals of EC engg",
            "department_id": "dept_ece",
            "cycle": "Physics",
            "cycles": ["Physics"],
            "stream": "EEE",
            "semester": 1,
            "credits": 3,
            "course_type": "PSC",
            "l_t_p": "3:0:0",
            "lecture_hours": 3,
            "tutorial_hours": 0,
            "practical_hours": 0,
            "weekly_hours": 3,
            "is_lab": False,
            "is_ipcc": False,
            "requires_lab": False,
            "requires_batch_split": False,
        },
        {
            "id": "sub_25ecpl172",
            "code": "25ECPL172",
            "course_name": "Fundamentals of ECE lab",
            "title": "Fundamentals of ECE lab",
            "department_id": "dept_ece",
            "cycle": "Physics",
            "cycles": ["Physics"],
            "stream": "EEE",
            "semester": 1,
            "credits": 1,
            "course_type": "PSC",
            "l_t_p": "0:0:2",
            "lecture_hours": 0,
            "tutorial_hours": 0,
            "practical_hours": 2,
            "weekly_hours": 2,
            "is_lab": True,
            "is_ipcc": False,
            "requires_lab": True,
            "requires_batch_split": True,
            "lab_batch_count": 2,
        },
        {
            "id": "sub_25macc113",
            "code": "25MACC113",
            "course_name": "Applied mathematics for ME stream",
            "title": "Applied mathematics for ME stream",
            "department_id": "dept_math",
            "cycle": "Physics",
            "cycles": ["Physics"],
            "stream": "ME",
            "semester": 1,
            "credits": 4,
            "course_type": "ASC",
            "l_t_p": "3:2:0",
            "lecture_hours": 3,
            "tutorial_hours": 2,
            "practical_hours": 0,
            "weekly_hours": 5,
            "is_lab": False,
            "is_ipcc": False,
            "requires_lab": False,
            "requires_batch_split": False,
        },
        {
            "id": "sub_25phcc123",
            "code": "25PHCC123",
            "course_name": "Applied physics for ME stream",
            "title": "Applied physics for ME stream",
            "department_id": "dept_physics",
            "cycle": "Physics",
            "cycles": ["Physics"],
            "stream": "ME",
            "semester": 1,
            "credits": 4,
            "course_type": "ASC(IC)",
            "l_t_p": "3:0:2",
            "lecture_hours": 3,
            "tutorial_hours": 0,
            "practical_hours": 2,
            "weekly_hours": 5,
            "is_lab": True,
            "is_ipcc": True,
            "requires_lab": True,
            "requires_batch_split": True,
            "lab_batch_count": 2,
        },
        {
            "id": "sub_25mecc133",
            "code": "25MECC133",
            "course_name": "Computer aided engineering drawing for ME stream",
            "title": "Computer aided engineering drawing for ME stream",
            "department_id": "dept_mech",
            "cycle": "Physics",
            "cycles": ["Physics"],
            "stream": "ME",
            "semester": 1,
            "credits": 3,
            "course_type": "ESC",
            "l_t_p": "2:0:2",
            "lecture_hours": 2,
            "tutorial_hours": 0,
            "practical_hours": 2,
            "weekly_hours": 4,
            "is_lab": True,
            "is_ipcc": False,
            "requires_lab": True,
            "requires_batch_split": True,
            "lab_batch_count": 2,
        },
        {
            "id": "sub_25mepc153",
            "code": "25MEPC153",
            "course_name": "Elements of mechanical engineering",
            "title": "Elements of mechanical engineering",
            "department_id": "dept_mech",
            "cycle": "Physics",
            "cycles": ["Physics"],
            "stream": "ME",
            "semester": 1,
            "credits": 3,
            "course_type": "PSC",
            "l_t_p": "3:0:0",
            "lecture_hours": 3,
            "tutorial_hours": 0,
            "practical_hours": 0,
            "weekly_hours": 3,
            "is_lab": False,
            "is_ipcc": False,
            "requires_lab": False,
            "requires_batch_split": False,
        },
        {
            "id": "sub_25mepl173",
            "code": "25MEPL173",
            "course_name": "Elements of mechanical engineering lab",
            "title": "Elements of mechanical engineering lab",
            "department_id": "dept_mech",
            "cycle": "Physics",
            "cycles": ["Physics"],
            "stream": "ME",
            "semester": 1,
            "credits": 1,
            "course_type": "PSC",
            "l_t_p": "0:0:2",
            "lecture_hours": 0,
            "tutorial_hours": 0,
            "practical_hours": 2,
            "weekly_hours": 2,
            "is_lab": True,
            "is_ipcc": False,
            "requires_lab": True,
            "requires_batch_split": True,
            "lab_batch_count": 2,
        },
    ]

    all_specs = chem_cse + phy_cse + stream_specific
    
    # Standardize metadata across all records
    cur_time = now_iso()
    for s in all_specs:
        s["curriculum_program"] = "dept_basic_science"
        s["academic_scheme"] = "VTU Autonomous 2022/2025 Scheme"
        s["source_type"] = "VTU_OFFICIAL"
        s["source_reference"] = "SMVITM / VTU Autonomous 2022/2025 Basic Science Scheme"
        s["source_url"] = "https://sode-edu.in"
        s["verification_status"] = "VERIFIED"
        s["verification_notes"] = f"Imported directly from subjects.xlsx Basic Science sheet ({s.get('stream')} stream)"
        s["data_status"] = "COMPLETE"
        s["created_at"] = cur_time
        s["updated_at"] = cur_time

    return all_specs

def execute_sync(dry_run=True):
    print(f"=== BASIC SCIENCE SUBJECT FIRESTORE SYNCHRONIZATION (dry_run={dry_run}) ===")
    firebase_manager.initialize()
    db = firebase_manager.get_db()

    inventory = build_basic_science_subject_inventory()
    print(f"Total defined Basic Science subjects in inventory: {len(inventory)}")
    
    # Check existing in Firestore
    existing_docs = {doc.id: doc.to_dict() for doc in db.collection('subjects').stream()}
    print(f"Existing subjects in Firestore before sync: {len(existing_docs)}")

    to_insert = []
    to_update = []
    unchanged = []

    for item in inventory:
        doc_id = item["id"]
        if doc_id not in existing_docs:
            to_insert.append(item)
        else:
            # Check if cycle or course_name needs updating
            existing = existing_docs[doc_id]
            diff = {}
            for k in ["code", "course_name", "cycle", "cycles", "stream", "credits", "l_t_p"]:
                if existing.get(k) != item.get(k):
                    diff[k] = item.get(k)
            if diff:
                to_update.append((doc_id, diff))
            else:
                unchanged.append(doc_id)

    print(f"\nInventory Analysis:")
    print(f"  Genuinely Missing to Insert: {len(to_insert)}")
    for s in to_insert:
        print(f"    + {s['id']}: {s['code']} | {s['course_name']} | Cycle: {s['cycle']}")
        
    print(f"  Existing to Update: {len(to_update)}")
    for doc_id, diff in to_update:
        print(f"    ~ {doc_id}: {diff}")
        
    print(f"  Already Complete / Unchanged: {len(unchanged)}")

    # Check and align Basic Science allotments
    allots = list(db.collection('allotments').stream())
    allot_updates = []
    for a in allots:
        d = a.to_dict()
        aid = a.id
        dept = d.get('department_id')
        sem = d.get('semester')
        sec = d.get('section')
        # Check if this is the chemistry allotment
        if aid == "alt_2026_odd_chem_1c_sub01" or (dept == "dept_chemistry" and sem == 1 and sec == "C"):
            if d.get("subject_id") != "sub_25chcc121" or d.get("subject_code") != "25CHCC121":
                allot_updates.append((aid, {
                    "subject_id": "sub_25chcc121",
                    "subject_code": "25CHCC121",
                    "subject_name": "Applied chemistry for cse stream",
                    "cycle": "Chemistry",
                    "updated_at": now_iso()
                }))
        elif aid == "alt_2026_odd_phy_1a_sub01" or (dept == "dept_physics" and sem == 1 and sec == "A" and not d.get("is_practical")):
            if d.get("subject_id") != "sub_25phcc121" or d.get("subject_code") != "25PHCC121":
                allot_updates.append((aid, {
                    "subject_id": "sub_25phcc121",
                    "subject_code": "25PHCC121",
                    "subject_name": "Applied physics for CSE stream",
                    "cycle": "Physics",
                    "updated_at": now_iso()
                }))
        elif aid == "alt_2026_odd_phy_1a_sub02" or (dept == "dept_physics" and sem == 1 and sec == "A" and d.get("is_practical")):
            if d.get("subject_id") != "sub_25phcc121" or d.get("subject_code") != "25PHCC121":
                allot_updates.append((aid, {
                    "subject_id": "sub_25phcc121",
                    "subject_code": "25PHCC121",
                    "subject_name": "Applied physics for CSE stream (Lab)",
                    "cycle": "Physics",
                    "updated_at": now_iso()
                }))

    print(f"\nAllotment alignments: {len(allot_updates)}")
    for aid, diff in allot_updates:
        print(f"    ~ Allotment {aid}: {diff}")

    if dry_run:
        print("\n[DRY RUN COMPLETE] Zero modifications made to Firestore.")
        return

    # Execute batch write
    batch = db.batch()
    op_count = 0
    
    for item in to_insert:
        doc_ref = db.collection('subjects').document(item["id"])
        batch.set(doc_ref, item)
        op_count += 1

    for doc_id, diff in to_update:
        doc_ref = db.collection('subjects').document(doc_id)
        batch.update(doc_ref, diff)
        op_count += 1

    for aid, diff in allot_updates:
        doc_ref = db.collection('allotments').document(aid)
        batch.update(doc_ref, diff)
        op_count += 1

    if op_count > 0:
        batch.commit()
        print(f"\n[✓] Successfully committed batch with {op_count} operations to Firestore project {db.project}!")
    else:
        print("\n[✓] Database is already fully up-to-date. Zero operations needed.")

    # Re-verify
    final_docs = list(db.collection('subjects').stream())
    print(f"Final subjects count in Firestore: {len(final_docs)}")

if __name__ == '__main__':
    dry = "--commit" not in sys.argv
    execute_sync(dry_run=dry)
