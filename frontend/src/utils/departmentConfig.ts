
/** Canonical SMVITM engineering department names, codes and ordering. */
export const INSTITUTION_DEPARTMENTS = [
  { code: 'CSE', id: 'dept_cse', name: 'Computer Science and Engineering' },
  { code: 'AIDS', id: 'dept_aids', name: 'Artificial Intelligence and Data Science' },
  { code: 'AIML', id: 'dept_aiml', name: 'Artificial Intelligence and Machine Learning' },
  { code: 'ECE', id: 'dept_ece', name: 'Electronics and Communication Engineering' },
  { code: 'MECH', id: 'dept_mech', name: 'Mechanical Engineering' },
] as const;

const DEPARTMENT_CODE_ALIASES: Record<string, string> = {
  DS: 'AIDS', 'AI & DS': 'AIDS', 'AI AND DS': 'AIDS',
  ML: 'AIML', 'AI & ML': 'AIML', 'AI AND ML': 'AIML',
  EC: 'ECE',
};

export function normalizeDepartmentCode(value?: string | null): string {
  const raw = String(value || '').trim().toUpperCase().replace(/^DEPT_/, '');
  return DEPARTMENT_CODE_ALIASES[raw] || raw;
}

export function normalizeDepartmentName(codeOrName?: string | null, fallback = ''): string {
  const raw = String(codeOrName || '').trim();
  const code = normalizeDepartmentCode(raw);
  const known = INSTITUTION_DEPARTMENTS.find((department) => department.code === code);
  if (known) return known.name;
  const byName = INSTITUTION_DEPARTMENTS.find((department) => department.name.toLowerCase() === raw.toLowerCase());
  return byName?.name || raw || fallback;
}

export function sortInstitutionDepartments<T extends { code?: string; id?: string }>(items: T[]): T[] {
  const order = new Map<string, number>(INSTITUTION_DEPARTMENTS.map((department, index) => [department.code, index]));
  return [...items].sort((a, b) => {
    const aCode = normalizeDepartmentCode(a.code || a.id);
    const bCode = normalizeDepartmentCode(b.code || b.id);
    return (order.get(aCode) ?? 999) - (order.get(bCode) ?? 999);
  });
}

/** Default departmental section counts for Years 2–4. First Year is managed centrally. */
export function getDepartmentSectionNames(departmentCode?: string | null, studentYear?: string): string[] {
  if (!studentYear || studentYear === 'First Year') return [];
  const code = normalizeDepartmentCode(departmentCode);
  const counts: Record<string, number> = { CSE: 3, AIDS: 1, AIML: 1, ECE: 2, MECH: 1 };
  const count = counts[code] || 0;
  return Array.from({ length: count }, (_, index) => `Section ${String.fromCharCode(65 + index)}`);
}
