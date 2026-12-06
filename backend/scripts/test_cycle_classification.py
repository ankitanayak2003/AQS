import sys
sys.path.insert(0, 'backend')
from app.core.firebase import firebase_manager

firebase_manager.initialize()
db = firebase_manager.get_db()
all_subs = [d.to_dict() for d in db.collection('subjects').stream()]

def is_physics(s):
    if s.get('semester', 1) > 2:
        return False
    code = (s.get('code') or '').strip().upper()
    name = (s.get('course_name') or s.get('title') or '').strip().lower()
    dept = (s.get('department_id') or '').strip().lower()
    cycle = (s.get('cycle') or '').strip().lower()
    cycles = [str(c).lower() for c in s.get('cycles', [])]

    if cycle == 'physics' or 'physics' in cycles or cycle == 'both':
        return True
    if cycle == 'chemistry' and 'physics' not in cycles:
        return False
    if dept == 'dept_physics':
        return True
    if dept == 'dept_chemistry':
        return False
    if code.startswith('25PH'):
        return True
    if code.startswith('25CH'):
        return False
    return False

def is_chem(s):
    if s.get('semester', 1) > 2:
        return False
    code = (s.get('code') or '').strip().upper()
    name = (s.get('course_name') or s.get('title') or '').strip().lower()
    dept = (s.get('department_id') or '').strip().lower()
    cycle = (s.get('cycle') or '').strip().lower()
    cycles = [str(c).lower() for c in s.get('cycles', [])]

    if cycle == 'chemistry' or 'chemistry' in cycles or cycle == 'both':
        return True
    if cycle == 'physics' and 'chemistry' not in cycles:
        return False
    if dept == 'dept_chemistry':
        return True
    if dept == 'dept_physics':
        return False
    if code.startswith('25CH'):
        return True
    if code.startswith('25PH'):
        return False
    return False

phy = [s for s in all_subs if is_physics(s)]
chem = [s for s in all_subs if is_chem(s)]

print(f"Physics count: {len(phy)}")
for s in sorted(phy, key=lambda x: x.get('code', '')):
    print(f"  {s.get('code'):22s} | {s.get('course_name'):50s} | {s.get('cycle')}")

print(f"\nChemistry count: {len(chem)}")
for s in sorted(chem, key=lambda x: x.get('code', '')):
    print(f"  {s.get('code'):22s} | {s.get('course_name'):50s} | {s.get('cycle')}")
