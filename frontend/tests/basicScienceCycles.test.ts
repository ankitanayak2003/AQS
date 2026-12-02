import test from 'node:test';
import assert from 'node:assert/strict';
import {
  isPhysicsCycleSubject,
  isChemistryCycleSubject,
  mapToBasicScienceSubject,
} from '../src/utils/cycleSubjects.ts';

// Complete Excel Subject Inventory for Chemistry Cycle (from Applied chemistry for cse stream)
const EXCEL_CHEM_SUBJECTS = [
  { id: 'sub_25macc111', code: '25MACC111', course_name: 'Applied mathematics for cse stream', cycle: 'Both', cycles: ['Chemistry', 'Physics'], semester: 1 },
  { id: 'sub_25chcc121', code: '25CHCC121', course_name: 'Applied chemistry for cse stream', cycle: 'Chemistry', cycles: ['Chemistry'], semester: 1, is_lab: true, is_ipcc: true },
  { id: 'sub_25cset130', code: '25CSET130', course_name: 'Introduction to AI and applications', cycle: 'Chemistry', cycles: ['Chemistry'], semester: 1 },
  { id: 'sub_25eces142', code: '25ECES142', course_name: 'Introduction to electronics and communication engineering', cycle: 'Chemistry', cycles: ['Chemistry', 'Physics'], semester: 1 },
  { id: 'sub_25cspc155', code: '25CSPC155', course_name: 'Python programming', cycle: 'Chemistry', cycles: ['Chemistry'], semester: 1, is_lab: true, is_ipcc: true },
  { id: 'sub_25huae160', code: '25HUAE160', course_name: 'Communication skills', cycle: 'Chemistry', cycles: ['Chemistry'], semester: 1 },
  { id: 'sub_25hunc170', code: '25HUNC170', course_name: 'Indian constitution and engineering ethics', cycle: 'Chemistry', cycles: ['Chemistry'], semester: 1 },
  { id: 'sub_25huse180', code: '25HUSE180', course_name: 'Innovation and design thinking lab', cycle: 'Both', cycles: ['Chemistry', 'Physics'], semester: 1, is_lab: true },
  { id: 'sub_25ecsd010', code: '25ECSD010', course_name: 'Electrohub skill lab', cycle: 'Chemistry', cycles: ['Chemistry'], semester: 1, is_lab: true },
];

// Complete Excel Subject Inventory for Physics Cycle (from Applied physics for CSE stream)
const EXCEL_PHY_SUBJECTS = [
  { id: 'sub_25macc111', code: '25MACC111', course_name: 'Applied mathematics for CSE stream', cycle: 'Both', cycles: ['Chemistry', 'Physics'], semester: 1 },
  { id: 'sub_25phcc121', code: '25PHCC121', course_name: 'Applied physics for CSE stream', cycle: 'Physics', cycles: ['Physics'], semester: 1, is_lab: true, is_ipcc: true },
  { id: 'sub_25mecc131', code: '25MECC131', course_name: 'Computer aided engineering drawing for CSE stream', cycle: 'Physics', cycles: ['Physics'], semester: 1, is_lab: true },
  { id: 'sub_25mees143', code: '25MEES143', course_name: 'Introduction to mechanical engineering', cycle: 'Physics', cycles: ['Physics'], semester: 1 },
  { id: 'sub_25cspc151', code: '25CSPC151', course_name: 'Programming in C', cycle: 'Physics', cycles: ['Physics'], semester: 1 },
  { id: 'sub_25hunc160', code: '25HUNC160', course_name: 'Soft skills', cycle: 'Physics', cycles: ['Physics'], semester: 1 },
  { id: 'sub_25cspl171', code: '25CSPL171', course_name: 'C programming lab', cycle: 'Physics', cycles: ['Physics'], semester: 1, is_lab: true },
  { id: 'sub_25huse180', code: '25HUSE180', course_name: 'Innovation and design thinking lab', cycle: 'Both', cycles: ['Chemistry', 'Physics'], semester: 1, is_lab: true },
  { id: 'sub_25huae198_199', code: '25HUAE198/25HUAE199', course_name: 'Samskrutika kannada / Balake kannada', cycle: 'Physics', cycles: ['Physics'], semester: 1 },
  { id: 'sub_25mesd020', code: '25MESD020', course_name: 'Makerspace - Digital fabrication skill lab', cycle: 'Physics', cycles: ['Physics'], semester: 1, is_lab: true },
];

test('1 & 2. Complete Excel inventories are correctly classified for Chemistry & Physics Cycles', () => {
  for (const sub of EXCEL_CHEM_SUBJECTS) {
    assert.equal(
      isChemistryCycleSubject(sub),
      true,
      `Subject ${sub.code} (${sub.course_name}) must be classified in Chemistry Cycle`
    );
  }

  for (const sub of EXCEL_PHY_SUBJECTS) {
    assert.equal(
      isPhysicsCycleSubject(sub),
      true,
      `Subject ${sub.code} (${sub.course_name}) must be classified in Physics Cycle`
    );
  }
});

test('3. No Physics-only subject is misclassified as Chemistry Cycle', () => {
  const physicsOnlyCodes = ['25PHCC121', '25MECC131', '25MEES143', '25CSPC151', '25CSPL171', '25HUNC160', '25MESD020'];
  for (const code of physicsOnlyCodes) {
    const sub = EXCEL_PHY_SUBJECTS.find((s) => s.code === code);
    assert.ok(sub, `Subject ${code} must exist in Physics inventory`);
    assert.equal(
      isChemistryCycleSubject(sub),
      false,
      `Physics-only subject ${code} must NOT be classified in Chemistry Cycle`
    );
  }
});

test('4. No Chemistry-only subject is misclassified as Physics Cycle', () => {
  const chemistryOnlyCodes = ['25CHCC121', '25CSET130', '25CSPC155', '25HUAE160', '25HUNC170', '25ECSD010'];
  for (const code of chemistryOnlyCodes) {
    const sub = EXCEL_CHEM_SUBJECTS.find((s) => s.code === code);
    assert.ok(sub, `Subject ${code} must exist in Chemistry inventory`);
    assert.equal(
      isPhysicsCycleSubject(sub),
      false,
      `Chemistry-only subject ${code} must NOT be classified in Physics Cycle`
    );
  }
});

test('5 & 6. Allocated Subjects mapping preserves complete inventory and metadata', () => {
  const liveAllotments = [
    { subject_id: 'sub_25chcc121', subject_code: '25CHCC121', faculty_name: 'Dr. Subbulakshmi N Karanth' },
    { subject_id: 'sub_25phcc121', subject_code: '25PHCC121', faculty_name: 'Dr. Ravindra H J' },
  ];

  const chemAllocated = EXCEL_CHEM_SUBJECTS.map((s) => mapToBasicScienceSubject(s, 'Chemistry', liveAllotments));
  const phyAllocated = EXCEL_PHY_SUBJECTS.map((s) => mapToBasicScienceSubject(s, 'Physics', liveAllotments));

  assert.equal(chemAllocated.length, 9, 'Chemistry Cycle allocated subjects count must be exactly 9');
  assert.equal(phyAllocated.length, 10, 'Physics Cycle allocated subjects count must be exactly 10');

  // Verify faculty assignment preservation
  const chemAllotted = chemAllocated.find((s) => s.code === '25CHCC121');
  assert.deepEqual(chemAllotted?.facultyNames, ['Dr. Subbulakshmi N Karanth']);

  const phyAllotted = phyAllocated.find((s) => s.code === '25PHCC121');
  assert.deepEqual(phyAllotted?.facultyNames, ['Dr. Ravindra H J']);
});

test('7 & 8. Timetable trays receive full verified subject inventory', () => {
  const chemTray = EXCEL_CHEM_SUBJECTS.map((s) => mapToBasicScienceSubject(s, 'Chemistry', []));
  const phyTray = EXCEL_PHY_SUBJECTS.map((s) => mapToBasicScienceSubject(s, 'Physics', []));

  const chemCodes = chemTray.map((s) => s.code);
  assert.ok(chemCodes.includes('25CHCC121'));
  assert.ok(chemCodes.includes('25CSPC155'));
  assert.ok(chemCodes.includes('25MACC111'));
  assert.ok(chemCodes.includes('25ECSD010'));

  const phyCodes = phyTray.map((s) => s.code);
  assert.ok(phyCodes.includes('25PHCC121'));
  assert.ok(phyCodes.includes('25MECC131'));
  assert.ok(phyCodes.includes('25MACC111'));
  assert.ok(phyCodes.includes('25MESD020'));
});

test('9. Subjects already allocated to faculty are NOT hidden from tray or list', () => {
  const liveAllotments = [
    { subject_id: 'sub_25chcc121', subject_code: '25CHCC121', faculty_name: 'Dr. Subbulakshmi N Karanth' },
  ];

  // Subject 25CHCC121 is allocated to Dr. Subbulakshmi N Karanth
  const mapped = mapToBasicScienceSubject(
    EXCEL_CHEM_SUBJECTS.find((s) => s.code === '25CHCC121'),
    'Chemistry',
    liveAllotments
  );

  assert.equal(mapped.code, '25CHCC121');
  assert.deepEqual(mapped.facultyNames, ['Dr. Subbulakshmi N Karanth']);
  assert.equal(isChemistryCycleSubject(mapped, liveAllotments), true);
});

test('10. Subjects without optional course codes are not omitted', () => {
  const subjectWithoutCode = {
    id: 'sub_custom_activity_1',
    name: 'Induction Program & Foundation Activity',
    cycle: 'Physics',
    department_id: 'dept_basic_science',
    semester: 1,
  };

  assert.equal(isPhysicsCycleSubject(subjectWithoutCode), true);
  const mapped = mapToBasicScienceSubject(subjectWithoutCode, 'Physics', []);
  assert.equal(mapped.name, 'Induction Program & Foundation Activity');
  assert.equal(mapped.code, '');
});

test('11. Upper semester subjects (sem > 2) are strictly excluded from First-Year cycles', () => {
  const upperSemSubjects = [
    { id: 'sub_25adcc310', code: '25ADCC310', course_name: 'Data Structures and Algorithms', semester: 3, department_id: 'dept_aids' },
    { id: 'sub_25csip420', code: '25CSIP420', course_name: 'Operating Systems', semester: 4, department_id: 'dept_cse' },
  ];

  for (const s of upperSemSubjects) {
    assert.equal(isPhysicsCycleSubject(s), false, `Upper semester ${s.code} must not be in Physics cycle`);
    assert.equal(isChemistryCycleSubject(s), false, `Upper semester ${s.code} must not be in Chemistry cycle`);
  }
});
