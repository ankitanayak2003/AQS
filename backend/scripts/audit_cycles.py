import openpyxl
from app.core.firebase import firebase_manager

# 1. Read Excel
wb = openpyxl.load_workbook('backend/data/subjects.xlsx', data_only=True)
ws = wb['Basic Science']

excel_chem_cse = []
excel_phy_cse = []
excel_all_chem = []
excel_all_phy = []
current_sec = None

for r_idx, row in enumerate(ws.iter_rows(values_only=True)):
    code, name, credit, ctype = row[0], row[1], row[2], row[3]
    if code and isinstance(code, str) and 'SECTION' in code:
        current_sec = code.strip()
        continue
    if not code and not name:
        continue
    if code == 'BASIC SCIENCE':
        continue
    
    item = {
        'row': r_idx,
        'code': str(code).strip() if code else '',
        'name': str(name).strip() if name else '',
        'credits': credit,
        'type': str(ctype).strip() if ctype else '',
        'section': current_sec
    }
    
    if current_sec == 'A SECTION - CSE':
        excel_chem_cse.append(item)
    elif current_sec == 'D SECTION - AI&DS':
        excel_phy_cse.append(item)
        
    if current_sec in ('A SECTION - CSE', 'B SECTION - CSE', 'C SECTION - AI&ML'):
        excel_all_chem.append(item)
    elif current_sec in ('D SECTION - AI&DS', 'E SECTION - ECE', 'F SECTION - ME'):
        excel_all_phy.append(item)

def dedupe(items):
    seen = {}
    for it in items:
        k = it['code'] if it['code'] else it['name']
        if k not in seen:
            seen[k] = it
    return list(seen.values())

distinct_chem_cse = dedupe(excel_chem_cse)
distinct_phy_cse = dedupe(excel_phy_cse)

print("=== EXCEL AUDIT: CHEMISTRY CYCLE (Applied chemistry for CSE stream) ===")
print(f"Total rows in A SECTION - CSE: {len(excel_chem_cse)}")
for it in distinct_chem_cse:
    print(f"  {it['code']:<22} | {it['name']:<55} | Credits: {str(it['credits']):<3} | Type: {it['type']}")

print("\n=== EXCEL AUDIT: PHYSICS CYCLE (Applied physics for CSE stream) ===")
print(f"Total rows in D SECTION - AI&DS: {len(excel_phy_cse)}")
for it in distinct_phy_cse:
    print(f"  {it['code']:<22} | {it['name']:<55} | Credits: {str(it['credits']):<3} | Type: {it['type']}")

print("\n=== ALL FIRST YEAR DISTINCT (Including E & F Sections) ===")
all_chem_deduped = dedupe(excel_all_chem)
all_phy_deduped = dedupe(excel_all_phy)
print(f"All Chem Cycle subjects (A, B, C): {len(all_chem_deduped)}")
for it in all_chem_deduped:
    print(f"  {it['code']:<22} | {it['name']:<55} | Section: {it['section']}")
print(f"All Phy Cycle subjects (D, E, F): {len(all_phy_deduped)}")
for it in all_phy_deduped:
    print(f"  {it['code']:<22} | {it['name']:<55} | Section: {it['section']}")

# 2. Query Firestore
firebase_manager.initialize()
db = firebase_manager.get_db()
all_docs = list(db.collection('subjects').stream())
print(f"\n=== FIRESTORE INVENTORY: TOTAL {len(all_docs)} SUBJECTS ===")

fs_map_by_code = {}
fs_map_by_name = {}
for doc in all_docs:
    d = doc.to_dict()
    d['doc_id'] = doc.id
    code = (d.get('code') or '').strip().upper()
    name = (d.get('course_name') or d.get('title') or '').strip().lower()
    if code:
        fs_map_by_code[code] = d
    if name:
        fs_map_by_name[name] = d

print("\n--- Matching Chemistry Cycle Subjects (Applied chemistry for CSE stream) in Firestore ---")
for it in distinct_chem_cse:
    c = it['code'].upper()
    n = it['name'].lower()
    match = fs_map_by_code.get(c)
    if not match:
        # try by name
        for fn, fd in fs_map_by_name.items():
            if n in fn or fn in n:
                match = fd
                break
    if match:
        print(f"  FOUND: {it['code']} -> Firestore doc '{match['doc_id']}' (code={match.get('code')}, cycle={match.get('cycle')}, dept={match.get('department_id')}, sem={match.get('semester')})")
    else:
        print(f"  MISSING: {it['code']} | {it['name']}")

print("\n--- Matching Physics Cycle Subjects (Applied physics for CSE stream) in Firestore ---")
for it in distinct_phy_cse:
    c = it['code'].upper()
    n = it['name'].lower()
    match = fs_map_by_code.get(c)
    if not match:
        # check partial code if e.g. 25HUAE198/25HUAE199
        for part in c.split('/'):
            if part in fs_map_by_code:
                match = fs_map_by_code[part]
                break
    if not match:
        for fn, fd in fs_map_by_name.items():
            if n in fn or fn in n:
                match = fd
                break
    if match:
        print(f"  FOUND: {it['code']} -> Firestore doc '{match['doc_id']}' (code={match.get('code')}, cycle={match.get('cycle')}, dept={match.get('department_id')}, sem={match.get('semester')})")
    else:
        print(f"  MISSING: {it['code']} | {it['name']}")
