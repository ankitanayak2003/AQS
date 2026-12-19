import test from 'node:test';
import assert from 'node:assert/strict';

import {
  filterFacilityUtilization,
  filterFacultySchedules,
  filterFinalizedTimetables,
  getContiguousColSpan,
  getSlotsAtDayPeriod,
} from '../src/utils/deanVerificationHelpers.ts';

test('filterFinalizedTimetables excludes DRAFT/LOCKED and filters dynamically', () => {
  const sample: any[] = [
    {
      id: 'tt_1',
      academic_year: '2026-2027',
      semester: 3,
      department_id: 'dept_aids',
      section: 'A',
      status: 'PUBLISHED',
    },
    {
      id: 'tt_2',
      academic_year: '2026-2027',
      semester: 1,
      department_id: 'BASIC_SCIENCE',
      section: 'B',
      status: 'FINALIZED',
    },
    {
      id: 'tt_3',
      academic_year: '2026-2027',
      semester: 3,
      department_id: 'dept_cse',
      section: 'A',
      status: 'DRAFT',
    },
    {
      id: 'tt_4',
      academic_year: '2026-2027',
      semester: 5,
      department_id: 'dept_ece',
      section: 'A',
      status: 'LOCKED',
    },
  ];

  const allFinal = filterFinalizedTimetables(sample, {
    academicYear: '',
    semester: '',
    departmentId: '',
    section: '',
  });
  assert.deepEqual(allFinal.map((t) => t.id), ['tt_1', 'tt_2']);

  const bsOnly = filterFinalizedTimetables(sample, {
    academicYear: '2026-2027',
    semester: '1',
    departmentId: 'BASIC_SCIENCE',
    section: 'b',
  });
  assert.deepEqual(bsOnly.map((t) => t.id), ['tt_2']);
});

test('getSlotsAtDayPeriod separates B1/B2 and preserves 2-period spans', () => {
  const slots: any[] = [
    {
      id: 'lab_b2',
      day: 'Thursday',
      period: 1,
      duration: 2,
      batch: 'B2',
      is_lab: true,
    },
    {
      id: 'lab_b1',
      day: 'Thursday',
      period: 1,
      duration: 2,
      batch: 'B1',
      is_lab: true,
    },
  ];

  const p1 = getSlotsAtDayPeriod(slots, 'Thursday', 1);
  assert.deepEqual(p1.startingHere.map((s) => s.batch), ['B1', 'B2']);
  assert.equal(p1.continuingFromPrevious.length, 0);

  const p2 = getSlotsAtDayPeriod(slots, 'Thursday', 2);
  assert.equal(p2.startingHere.length, 0);
  assert.deepEqual(p2.continuingFromPrevious.map((s) => s.batch), ['B1', 'B2']);

  assert.equal(getContiguousColSpan(1, 2), 2);
  assert.equal(getContiguousColSpan(3, 2), 2);
  assert.equal(getContiguousColSpan(6, 2), 2);
  // Across break boundaries stays colSpan 1
  assert.equal(getContiguousColSpan(2, 2), 1);
  assert.equal(getContiguousColSpan(4, 2), 1);
});

test('filterFacultySchedules and filterFacilityUtilization filter accurately', () => {
  const faculty: any[] = [
    {
      faculty_id: 'f1',
      name: 'Dr. Lolita Priya',
      designation: 'Associate Professor',
      department_id: 'dept_math',
      department_name: 'Mathematics',
    },
    {
      faculty_id: 'f2',
      name: 'Dr. Deepika B V',
      designation: 'Assistant Professor',
      department_id: 'dept_aids',
      department_name: 'Artificial Intelligence & Data Science',
    },
  ];
  assert.equal(filterFacultySchedules(faculty, 'dept_math', '').length, 1);
  assert.equal(filterFacultySchedules(faculty, '', 'deepika').length, 1);

  const facilities: any[] = [
    {
      facility_id: 'room_ab04',
      name: 'Lecture Hall AB04',
      room_number: 'AB04',
      facility_type: 'CLASSROOM',
      department_id: 'dept_aids',
      department_name: 'AIDS',
    },
    {
      facility_id: 'lab_ai',
      name: 'AI Lab',
      room_number: 'F103',
      facility_type: 'LABORATORY',
      department_id: 'dept_aids',
      department_name: 'AIDS',
    },
  ];
  assert.equal(filterFacilityUtilization(facilities, 'LABORATORY', '', '').length, 1);
  assert.equal(filterFacilityUtilization(facilities, '', 'dept_aids', 'AB04').length, 1);
});
