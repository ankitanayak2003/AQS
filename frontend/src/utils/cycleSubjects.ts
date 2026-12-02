import type { BasicScienceSubject } from '../types/workflow.ts';

/**
 * Returns true if the subject belongs to Physics Cycle.
 * Strictly respects cycle metadata, course codes, and curriculum specifications.
 * Upper semester subjects (semester > 2) are never classified as first-year cycle subjects.
 */
export function isPhysicsCycleSubject(s: any, liveAllotments: any[] = []): boolean {
  if (!s) return false;
  if (s.semester && s.semester > 2) return false;

  const code = (s.code || s.course_code || '').trim().toUpperCase();
  const name = (s.course_name || s.title || s.name || '').trim().toLowerCase();
  const dept = (s.department_id || '').trim().toLowerCase();
  const cycle = (s.cycle || '').trim().toLowerCase();
  const cycles = Array.isArray(s.cycles) ? s.cycles.map((c: any) => String(c).trim().toLowerCase()) : [];

  // Direct cycle metadata from backend/Firestore
  if (cycle === 'physics' || cycles.includes('physics') || cycle === 'both') return true;
  if (cycle === 'chemistry' && !cycles.includes('physics')) return false;

  // Department-level scope
  if (dept === 'dept_physics') return true;
  if (dept === 'dept_chemistry') return false;

  // Exact VTU first-year course code patterns
  if (code.startsWith('25PH') || code.startsWith('PHY')) return true;
  if (code.startsWith('25CH') || code.startsWith('CHE')) return false;

  // Subject title or specific curriculum course mappings
  if (name.includes('physics')) return true;
  if (code.startsWith('25MECC') || name.includes('engineering drawing') || name.includes('caed')) return true;
  if (code === '25CSPC151' || code === '25CSPL171' || name.includes('programming in c') || name.includes('c programming')) return true;
  if (code === '25MEES143' || code.startsWith('25MEPC') || code.startsWith('25MEPL') || name.includes('mechanical engineering') || name.includes('elements of mechanical')) return true;
  if (code === '25ECPC152' || code === '25ECPL172') return true;
  if (code === '25HUNC160' || name.includes('soft skills')) return true;
  if (code.includes('25HUAE198') || code.includes('25HUAE199') || name.includes('kannada')) return true;
  if (code === '25MESD020' || name.includes('makerspace')) return true;

  // Shared foundational courses taken across cycles (Math, IDT)
  if (
    code.startsWith('25MACC') ||
    (dept === 'dept_math' && (s.semester === 1 || s.semester === 2 || !s.semester)) ||
    (name.includes('mathematics') && (s.semester === 1 || s.semester === 2))
  ) {
    return true;
  }
  if (code === '25HUSE180' || name.includes('design thinking') || name.includes('innovation and design')) {
    return true;
  }

  // Live allotment cycle associations
  const hasPhysicsAllotment = liveAllotments.some(
    (a: any) =>
      (a.subject_id === s.id || (code && a.subject_code?.trim().toUpperCase() === code)) &&
      (a.cycle?.toLowerCase() === 'physics' || a.department_id === 'dept_physics' || ['D', 'E', 'F'].includes(a.section))
  );
  if (hasPhysicsAllotment) return true;

  if ((dept === 'dept_basic_science' || dept === 'dept_bsc') && (s.semester === 1 || !s.semester)) {
    return !name.includes('chemistry') && !code.startsWith('25CH') && !name.includes('python');
  }

  return false;
}

/**
 * Returns true if the subject belongs to Chemistry Cycle.
 * Strictly respects cycle metadata, course codes, and curriculum specifications.
 * Upper semester subjects (semester > 2) are never classified as first-year cycle subjects.
 */
export function isChemistryCycleSubject(s: any, liveAllotments: any[] = []): boolean {
  if (!s) return false;
  if (s.semester && s.semester > 2) return false;

  const code = (s.code || s.course_code || '').trim().toUpperCase();
  const name = (s.course_name || s.title || s.name || '').trim().toLowerCase();
  const dept = (s.department_id || '').trim().toLowerCase();
  const cycle = (s.cycle || '').trim().toLowerCase();
  const cycles = Array.isArray(s.cycles) ? s.cycles.map((c: any) => String(c).trim().toLowerCase()) : [];

  // Direct cycle metadata from backend/Firestore
  if (cycle === 'chemistry' || cycles.includes('chemistry') || cycle === 'both') return true;
  if (cycle === 'physics' && !cycles.includes('chemistry')) return false;

  // Department-level scope
  if (dept === 'dept_chemistry') return true;
  if (dept === 'dept_physics') return false;

  // Exact VTU first-year course code patterns
  if (code.startsWith('25CH') || code.startsWith('CHE')) return true;
  if (code.startsWith('25PH') || code.startsWith('PHY')) return false;

  // Subject title or specific curriculum course mappings
  if (name.includes('chemistry')) return true;
  if (code === '25CSPC155' || name.includes('python')) return true;
  if (code === '25CSET130' || name.includes('ai and applications') || name.includes('introduction to ai') || name.includes('artificial intelligence')) return true;
  if (code === '25ECES142' || name.includes('introduction to electronics')) return true;
  if (code === '25HUAE160' || name.includes('communication skills')) return true;
  if (code === '25HUNC170' || name.includes('indian constitution') || name.includes('constitution and engineering')) return true;
  if (code === '25ECSD010' || name.includes('electrohub')) return true;

  // Shared foundational courses taken across cycles (Math, IDT)
  if (
    code.startsWith('25MACC') ||
    (dept === 'dept_math' && (s.semester === 1 || s.semester === 2 || !s.semester)) ||
    (name.includes('mathematics') && (s.semester === 1 || s.semester === 2))
  ) {
    return true;
  }
  if (code === '25HUSE180' || name.includes('design thinking') || name.includes('innovation and design')) {
    return true;
  }

  // Live allotment cycle associations
  const hasChemistryAllotment = liveAllotments.some(
    (a: any) =>
      (a.subject_id === s.id || (code && a.subject_code?.trim().toUpperCase() === code)) &&
      (a.cycle?.toLowerCase() === 'chemistry' || a.department_id === 'dept_chemistry' || ['A', 'B', 'C'].includes(a.section))
  );
  if (hasChemistryAllotment) return true;

  if ((dept === 'dept_basic_science' || dept === 'dept_bsc') && s.semester === 2) {
    return !name.includes('physics') && !code.startsWith('25PH') && !name.includes('drawing');
  }

  return false;
}

/**
 * Maps raw backend subject and live allotment records to frontend BasicScienceSubject format.
 */
export function mapToBasicScienceSubject(
  s: any,
  cycle: 'Physics' | 'Chemistry',
  liveAllotments: any[] = []
): BasicScienceSubject {
  const code = (s.code || s.course_code || '').trim().toUpperCase();
  const matchedAllots = liveAllotments.filter(
    (a: any) => a.subject_id === s.id || (code && a.subject_code && a.subject_code.trim().toUpperCase() === code)
  );
  const facultyNames = Array.from(
    new Set(matchedAllots.map((a: any) => a.faculty_name || a.faculty_id).filter(Boolean))
  ) as string[];

  const isIntegrated = Boolean(
    s.is_ipcc ||
    s.course_type?.includes('IC') ||
    s.course_type === 'Integrated' ||
    (s.is_lab && s.lecture_hours > 0)
  );
  const mappedType = isIntegrated ? 'Integrated' : s.is_lab ? 'Practical' : 'Theory';

  return {
    id: s.id,
    cycle,
    name: s.course_name || s.title || s.name || '',
    code: s.code || s.course_code || '',
    ltp: s.l_t_p || (s.is_lab ? '0:0:2' : '3:0:0'),
    type: mappedType,
    credits: s.credits !== undefined && s.credits !== null ? s.credits : (s.is_lab ? 1.5 : 4),
    numFaculty: facultyNames.length || 1,
    facultyNames,
    semesterNumber: s.semester || (cycle === 'Physics' ? 1 : 2),
  };
}
