import type {
  DeanVerificationFacilityUtilization,
  DeanVerificationFacultySchedule,
  DeanVerificationSlot,
  DeanVerificationTimetable,
} from '../services/api';

export const VTU_DAYS = [
  'Monday',
  'Tuesday',
  'Wednesday',
  'Thursday',
  'Friday',
  'Saturday',
] as const;

export const VTU_PERIODS = [
  { period: 1, roman: 'I', time: '9:00–9:55' },
  { period: 2, roman: 'II', time: '9:55–10:50' },
  { period: 3, roman: 'III', time: '11:10–12:05' },
  { period: 4, roman: 'IV', time: '12:05–1:00' },
  { period: 5, roman: 'V', time: '1:55–2:50' },
  { period: 6, roman: 'VI', time: '3:00–3:55' },
  { period: 7, roman: 'VII', time: '3:55–4:45' },
] as const;

export interface TimetableFilterCriteria {
  academicYear: string;
  semester: string;
  departmentId: string;
  section: string;
}

export function filterFinalizedTimetables(
  timetables: DeanVerificationTimetable[],
  criteria: TimetableFilterCriteria
): DeanVerificationTimetable[] {
  return timetables.filter((tt) => {
    // Defense-in-depth lifecycle guard
    const statusUpper = String(tt.status || '').toUpperCase();
    if (statusUpper !== 'FINALIZED' && statusUpper !== 'PUBLISHED') {
      return false;
    }
    if (criteria.academicYear && tt.academic_year !== criteria.academicYear) {
      return false;
    }
    if (criteria.semester && String(tt.semester ?? '') !== criteria.semester) {
      return false;
    }
    if (criteria.departmentId && tt.department_id !== criteria.departmentId) {
      return false;
    }
    if (
      criteria.section &&
      String(tt.section || '').toUpperCase() !== criteria.section.toUpperCase()
    ) {
      return false;
    }
    return true;
  });
}

export function getSlotsAtDayPeriod(
  slots: DeanVerificationSlot[],
  day: string,
  period: number
): {
  startingHere: DeanVerificationSlot[];
  continuingFromPrevious: DeanVerificationSlot[];
} {
  const normDay = day.toLowerCase();
  const startingHere: DeanVerificationSlot[] = [];
  const continuingFromPrevious: DeanVerificationSlot[] = [];

  for (const s of slots) {
    if (String(s.day || '').toLowerCase() !== normDay || s.period == null) {
      continue;
    }
    const startP = s.period;
    const dur = Math.max(1, s.duration || 1);
    const endP = startP + dur - 1;
    if (startP === period) {
      startingHere.push(s);
    } else if (period > startP && period <= endP) {
      continuingFromPrevious.push(s);
    }
  }

  startingHere.sort((a, b) => (a.batch || '').localeCompare(b.batch || ''));
  continuingFromPrevious.sort((a, b) => (a.batch || '').localeCompare(b.batch || ''));

  return { startingHere, continuingFromPrevious };
}

/**
 * Computes whether a multi-period block starting at `startPeriod` can visually
 * span `colSpan` across adjacent period columns without crossing a break column
 * (breaks sit after periods 2, 4, 5).
 */
export function getContiguousColSpan(startPeriod: number, duration: number): number {
  if (duration <= 1) return 1;
  // Break boundaries occur right after periods 2 (Tea), 4 (Lunch), and 5 (Leisure)
  if ((startPeriod === 1 && duration >= 2) || (startPeriod === 3 && duration >= 2) || (startPeriod === 6 && duration >= 2)) {
    return 2;
  }
  return 1;
}

export function filterFacultySchedules(
  items: DeanVerificationFacultySchedule[],
  departmentId: string,
  searchQuery: string
): DeanVerificationFacultySchedule[] {
  const q = searchQuery.trim().toLowerCase();
  return items.filter((f) => {
    if (departmentId && f.department_id !== departmentId) {
      return false;
    }
    if (q) {
      const hay = `${f.name} ${f.designation} ${f.department_name}`.toLowerCase();
      if (!hay.includes(q)) return false;
    }
    return true;
  });
}

export function filterFacilityUtilization(
  items: DeanVerificationFacilityUtilization[],
  facilityType: string,
  departmentId: string,
  searchQuery: string
): DeanVerificationFacilityUtilization[] {
  const q = searchQuery.trim().toLowerCase();
  return items.filter((r) => {
    if (facilityType && r.facility_type !== facilityType) {
      return false;
    }
    if (departmentId && r.department_id !== departmentId) {
      return false;
    }
    if (q) {
      const hay = `${r.name} ${r.room_number} ${r.department_name}`.toLowerCase();
      if (!hay.includes(q)) return false;
    }
    return true;
  });
}
