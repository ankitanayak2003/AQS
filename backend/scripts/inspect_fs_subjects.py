import sys
sys.path.insert(0, 'backend')
from app.core.firebase import firebase_manager

firebase_manager.initialize()
db = firebase_manager.get_db()
all_docs = list(db.collection('subjects').stream())
print(f"Total Firestore subjects: {len(all_docs)}")

for doc in all_docs:
    d = doc.to_dict()
    code = d.get('code') or ''
    name = d.get('course_name') or d.get('title') or ''
    sem = d.get('semester')
    dept = d.get('department_id')
    cycle = d.get('cycle')
    if sem in (1, 2) or '25' in code or 'phy' in code.lower() or 'che' in code.lower() or 'basic' in str(dept).lower():
        print(f"Doc {doc.id}: code={code}, name={name}, sem={sem}, dept={dept}, cycle={cycle}")

print("\n--- Check Allotments in Firestore ---")
all_allots = list(db.collection('allotments').stream())
print(f"Total Firestore allotments: {len(all_allots)}")
for doc in all_allots:
    d = doc.to_dict()
    sem = d.get('semester')
    dept = d.get('department_id')
    cycle = d.get('cycle')
    sec = d.get('section')
    if sem in (1, 2) or 'phy' in str(dept).lower() or 'chem' in str(dept).lower() or 'basic' in str(dept).lower() or cycle:
        print(f"Allotment {doc.id}: sub_code={d.get('subject_code')}, sub_name={d.get('subject_name')}, fac={d.get('faculty_name')}, sem={sem}, dept={dept}, sec={sec}, cycle={cycle}")
