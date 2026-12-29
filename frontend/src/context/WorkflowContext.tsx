import React, { createContext, useContext, useState, useEffect, useRef } from 'react';
import { aqsApi, TimetableDraftPayload, invalidateClientCache } from '../services/api';
import { realtimeStream } from '../services/realtime';
import { useAuth } from './AuthContext';
import {
  BackendSyncStatus,
  DraftSaveCoordinator,
  SyncRequestTracker,
  buildCycleTimetableId,
  buildDeptTimetableId,
  evaluateSyncOutcome,
  resolveCoordinatorDepartment,
  mergeConsecutiveLabPlacements,
} from '../utils/syncIntegrity';
import {
  isPhysicsCycleSubject,
  isChemistryCycleSubject,
  mapToBasicScienceSubject,
} from '../utils/cycleSubjects';
import {
  InstitutionalSlot,
  FirstYearSection,
  DepartmentInfo,
  FacultyWorkloadRecord,
  FacultyPreferenceRecord,
  SubjectAllocationItem,
  TimetableCellEntry,
  AuditLogEntry,
  DeanSubject,
  DeanSectionTimetable,
  BasicScienceSubject,
  CycleSectionTimetable,
  DepartmentFaculty,
  DeptSubjectItem,
  DeptSectionTimetable,
  FinalizedPreferenceItem,
  FacultyPreferenceItem,
  FacultyLeaveApplication,
  FacultyAdditionalDuty,
  SectionProgressItem,
} from '../types/workflow';

export type WorkflowStageStatus = 'DRAFT' | 'FINALIZED' | 'PUBLISHED';

export interface InstitutionalAcademicConfig {
  academicYear: string;
  currentSemester: 'Odd Semester' | 'Even Semester';
  termStartDate: string;
  termEndDate: string;
  workingDaysPerWeek: number;
  periodsPerDay: number;
  vtuRegulation: string;
  isLocked: boolean;
}

interface WorkflowContextType {
  // Principal Institutional Management
  institutionalConfig: InstitutionalAcademicConfig;
  updateInstitutionalConfig: (updates: Partial<InstitutionalAcademicConfig>) => void;
  updateDepartmentLeadership: (deptId: string, updates: { hod?: string; coordinator?: string }) => void;

  // Institutional Master Reference Stage
  deanStatus: 'DRAFT' | 'FINALIZED';
  deanVersion: string;
  deanFinalizedTimestamp: string;
  deanFinalizedBy: string;
  institutionalSlots: InstitutionalSlot[];
  addInstitutionalSlot: (slot: Omit<InstitutionalSlot, 'id' | 'locked'>) => void;
  updateInstitutionalSlot: (id: string, slot: Partial<InstitutionalSlot>) => void;
  removeInstitutionalSlot: (id: string) => void;
  finalizeInstitutionalSchedule: (remarks: string) => void;
  reopenDeanSchedule: (reason: string) => void;

  // Dean Redesign: Subject & Timetable State (disabled for Dean)
  deanSubjects: DeanSubject[];
  addDeanSubject: (sub: Omit<DeanSubject, 'id'>) => Promise<void>;
  updateDeanSubject: (id: string, sub: Partial<DeanSubject>) => Promise<void>;
  deleteDeanSubject: (id: string) => Promise<void>;

  deanTimetables: Record<string, DeanSectionTimetable>;
  saveDeanSectionTimetable: (key: string, data: DeanSectionTimetable) => Promise<void>;

  // Basic Science Stage
  basicScienceStatus: WorkflowStageStatus;
  basicScienceVersion: string;
  basicScienceFinalizedTimestamp: string;
  firstYearSections: FirstYearSection[];
  updateFirstYearSection: (id: string, updates: Partial<FirstYearSection>) => void;
  finalizeBasicScienceSchedule: (remarks: string) => void;
  reopenBasicScienceSchedule: (reason: string) => void;

  // Basic Science Redesign: Subjects, Soft Constraints, Dynamic Sections & Cycle Timetables
  physicsSubjects: BasicScienceSubject[];
  chemistrySubjects: BasicScienceSubject[];
  addBasicScienceSubject: (sub: Omit<BasicScienceSubject, 'id'>) => void;
  updateBasicScienceSubject: (id: string, updates: Partial<BasicScienceSubject>) => void;
  deleteBasicScienceSubject: (id: string) => void;

  physicsSoftConstraints: string;
  setPhysicsSoftConstraints: (val: string) => void;
  chemistrySoftConstraints: string;
  setChemistrySoftConstraints: (val: string) => void;

  physicsSections: string[];
  chemistrySections: string[];
  addCycleSection: (cycle: 'Physics' | 'Chemistry', sectionName: string) => void;
  removeCycleSection: (cycle: 'Physics' | 'Chemistry', sectionName: string) => void;

  cycleTimetables: Record<string, CycleSectionTimetable>;
  saveCycleTimetable: (key: string, data: CycleSectionTimetable) => Promise<void>;
  finalizeCycleTimetable: (key: string) => void;
  reopenCycleTimetable: (key: string) => void;
  basicScienceFaculty: DepartmentFaculty[];
  addBasicScienceFaculty: (fac: Omit<DepartmentFaculty, 'id'>) => Promise<void>;
  updateBasicScienceFaculty: (id: string, updates: Partial<DepartmentFaculty>) => Promise<void>;
  deleteBasicScienceFaculty: (id: string) => Promise<void>;
  provisionFacultyLogin: (facultyId: string, enableLogin: boolean, password?: string) => Promise<any>;
  updateBasicScienceFacultyFinalizedPreferences: (id: string, finalized: FinalizedPreferenceItem[]) => void;

  // Department Stage
  departmentStatus: WorkflowStageStatus;
  departments: DepartmentInfo[];
  facultyWorkload: FacultyWorkloadRecord[];
  facultyPreferences: FacultyPreferenceRecord[];
  updatePreferenceStatus: (
    prefId: string,
    status: 'Reviewed' | 'Accepted' | 'Rejected',
    remarks?: string
  ) => void;
  subjectAllocations: SubjectAllocationItem[];
  addSubjectAllocation: (item: Omit<SubjectAllocationItem, 'id'>) => void;
  removeSubjectAllocation: (id: string) => void;
  timetableEntries: TimetableCellEntry[];
  addTimetableEntry: (entry: TimetableCellEntry) => void;
  removeTimetableEntry: (day: string, period: number, section: string) => void;
  finalizeDepartmentTimetable: (deptCode: string) => void;
  publishDepartmentTimetable: (deptCode: string) => void;
  reopenDepartmentTimetable: (deptCode: string, reason: string) => void;

  // Department Redesign State
  departmentFaculty: DepartmentFaculty[];
  crossDepartmentFaculty: DepartmentFaculty[];
  addDepartmentFaculty: (fac: Omit<DepartmentFaculty, 'id'>) => void;
  updateDepartmentFaculty: (id: string, updates: Partial<DepartmentFaculty>) => void;
  deleteDepartmentFaculty: (id: string) => void;
  toggleFacultyAccountStatus: (id: string) => void;
  toggleFacultyLoginAccess: (id: string) => void;
  updateDepartmentFacultyFinalizedPreferences: (id: string, finalized: FinalizedPreferenceItem[]) => void;

  activeDepartmentId: string | null;
  activeDepartmentCode: string | null;
  activeDepartmentName: string | null;

  deptSubjects: DeptSubjectItem[];
  addDeptSubject: (sub: Omit<DeptSubjectItem, 'id'>, scope?: { academicYear?: string; section?: string }) => Promise<void>;
  updateDeptSubject: (id: string, updates: Partial<DeptSubjectItem>, scope?: { academicYear?: string; section?: string }) => Promise<void>;
  deleteDeptSubject: (id: string) => Promise<void>;
  updateDeptSubjectAllocation: (
    id: string,
    assignedFaculty: string,
    matchType?: DeptSubjectItem['preferenceMatch'],
    scope?: { academicYear?: string; semester?: string; studentYear?: string; section?: string }
  ) => Promise<void>;
  autoAllocateDeptSubjects: (academicYear: string, semester: string, studentYear: string, section?: string) => Promise<void>;

  deptTimetables: Record<string, DeptSectionTimetable>;
  saveDeptSectionTimetable: (key: string, data: DeptSectionTimetable) => Promise<void>;
  publishDeptSectionTimetable: (key: string) => void;
  unpublishDeptSectionTimetable: (key: string) => void;

  // Faculty Module State
  facultyLeaves: FacultyLeaveApplication[];
  applyFacultyLeave: (leave: Omit<FacultyLeaveApplication, 'id' | 'status' | 'appliedDate'>) => void;
  cancelFacultyLeave: (id: string) => void;
  submitFacultyPreferences: (facultyId: string, prefs: FacultyPreferenceItem[]) => void;

  // HOD Module State
  sectionProgressList: SectionProgressItem[];
  approveSectionTimetable: (sectionKey: string, remarks?: string) => void;
  returnSectionTimetableForCorrection: (sectionKey: string, reason: string) => void;
  updateFacultyDuties: (facultyId: string, duties: FacultyAdditionalDuty[]) => void;

  // Downstream validation warnings & audit trail
  requiresRevalidation: boolean;
  auditLogs: AuditLogEntry[];

  // Live Backend & Synchronization Status
  syncStatus: BackendSyncStatus;
  isBackendLoading: boolean;
  isSavingDraft: boolean;
  isBackendConnected: boolean | null;
  backendSyncError: string | null;
  isUsingFallbackData: boolean;
  refreshBackendData: () => Promise<void>;
  fixedClassrooms: any[];
  labs: any[];
  rooms: any[];
  sections: any[];
  liveTimetables: any[];
  liveTimetableSlots: any[];
}

const WorkflowContext = createContext<WorkflowContextType | undefined>(undefined);

export const WorkflowProvider: React.FC<{ children: React.ReactNode }> = ({ children }) => {
  // Principal Institutional Configuration State
  const [institutionalConfig, setInstitutionalConfig] = useState<InstitutionalAcademicConfig>({
    academicYear: '2026–2027',
    currentSemester: 'Odd Semester',
    termStartDate: '2026-09-01',
    termEndDate: '2027-01-15',
    workingDaysPerWeek: 6,
    periodsPerDay: 7,
    vtuRegulation: 'VTU 2021/2022 Scheme (Autonomous Regulations)',
    isLocked: true,
  });

  // 1. Institutional Master Reference State
  const [deanStatus, setDeanStatus] = useState<'DRAFT' | 'FINALIZED'>('FINALIZED');
  const [deanVersion, setDeanVersion] = useState<string>('v1.0');
  const [deanFinalizedTimestamp, setDeanFinalizedTimestamp] = useState<string>('2026-11-01 10:30 AM');
  const [deanFinalizedBy] = useState<string>('Dr. Sudarshan Rao (Dean Academics)');
  const [institutionalSlots, setInstitutionalSlots] = useState<InstitutionalSlot[]>([]);

  // Dean Redesign State: Page 1 Subjects & Page 2 Timetables
  const [deanSubjects, setDeanSubjects] = useState<DeanSubject[]>([]);
  const [deanTimetables, setDeanTimetables] = useState<Record<string, DeanSectionTimetable>>({});

  // 2. Basic Science State
  const [basicScienceManualStatus, setBasicScienceManualStatus] = useState<WorkflowStageStatus>('FINALIZED');
  const [basicScienceVersion, setBasicScienceVersion] = useState<string>('v1.0');
  const [basicScienceFinalizedTimestamp, setBasicScienceFinalizedTimestamp] = useState<string>('2026-11-02 02:45 PM');
  const [firstYearSections, setFirstYearSections] = useState<FirstYearSection[]>([]);

  // Basic Science Redesign State: Page 1 Subjects, Constraints, Dynamic Sections & Page 2/3 Timetables
  const [physicsSubjects, setPhysicsSubjects] = useState<BasicScienceSubject[]>([]);
  const [chemistrySubjects, setChemistrySubjects] = useState<BasicScienceSubject[]>([]);
  const [physicsSoftConstraints, setPhysicsSoftConstraints] = useState<string>('');
  const [chemistrySoftConstraints, setChemistrySoftConstraints] = useState<string>('');
  const [physicsSections, setPhysicsSections] = useState<string[]>(['Section A', 'Section B']);
  const [chemistrySections, setChemistrySections] = useState<string[]>(['Section C', 'Section D']);
  const [cycleTimetables, setCycleTimetables] = useState<Record<string, CycleSectionTimetable>>({});
  const explicitEmptyKeysRef = useRef<Set<string>>(new Set());
  const [basicScienceFaculty, setBasicScienceFaculty] = useState<DepartmentFaculty[]>([]);

  // Basic Science originates the timetable workflow independently (no Dean gating)
  const basicScienceStatus: WorkflowStageStatus = basicScienceManualStatus;

  // 3. Department State
  const { currentUser, isAuthenticated, isAuthLoading } = useAuth();
  const [departmentManualStatus, setDepartmentManualStatus] = useState<WorkflowStageStatus>('PUBLISHED');
  const [departments, setDepartments] = useState<DepartmentInfo[]>([]);

  const explicitCoordinatorDeptId =
    currentUser?.departmentId ??
    (typeof window !== 'undefined' ? window.localStorage.getItem('aqs_user_department_id') : null);
  const {
    departmentId: activeDepartmentId,
    departmentCode: activeDepartmentCode,
    departmentName: activeDepartmentName,
  } = resolveCoordinatorDepartment({
    explicitDepartmentId: explicitCoordinatorDeptId,
    departments,
  });
  const [facultyWorkload, setFacultyWorkload] = useState<FacultyWorkloadRecord[]>([]);
  const [facultyPreferences, setFacultyPreferences] = useState<FacultyPreferenceRecord[]>([]);
  const [subjectAllocations, setSubjectAllocations] = useState<SubjectAllocationItem[]>([]);
  const [timetableEntries, setTimetableEntries] = useState<TimetableCellEntry[]>([]);

  // Department Redesign State
  const [departmentFaculty, setDepartmentFaculty] = useState<DepartmentFaculty[]>([]);
  const [crossDepartmentFaculty, setCrossDepartmentFaculty] = useState<DepartmentFaculty[]>([]);
  const [deptSubjects, setDeptSubjects] = useState<DeptSubjectItem[]>([]);
  const [deptTimetables, setDeptTimetables] = useState<Record<string, DeptSectionTimetable>>({});

  // Live Collection State (Direct from Firestore)
  const [fixedClassrooms, setFixedClassrooms] = useState<any[]>([]);
  const [labs, setLabs] = useState<any[]>([]);
  const [rooms, setRooms] = useState<any[]>([]);
  const [sections, setSections] = useState<any[]>([]);
  const [liveTimetables, setLiveTimetables] = useState<any[]>([]);
  const [liveTimetableSlots, setLiveTimetableSlots] = useState<any[]>([]);

  // Faculty Module State
  const [facultyLeaves, setFacultyLeaves] = useState<FacultyLeaveApplication[]>([]);

  // HOD Module State
  const [sectionProgressList, setSectionProgressList] = useState<SectionProgressItem[]>([]);

  // Department stage operates independently without waiting on Basic Science locking
  const departmentStatus: WorkflowStageStatus = departmentManualStatus;

  // Downstream revalidation flag & audit logs
  const [requiresRevalidation, setRequiresRevalidation] = useState<boolean>(false);
  const [auditLogs, setAuditLogs] = useState<AuditLogEntry[]>([]);

  // Live Backend & Synchronization Status
  const [syncStatus, setSyncStatus] = useState<BackendSyncStatus>('loading');
  const [activeSaveCount, setActiveSaveCount] = useState<number>(0);
  const [isBackendConnected, setIsBackendConnected] = useState<boolean | null>(null);
  const [backendSyncError, setBackendSyncError] = useState<string | null>(null);
  const [isUsingFallbackData, setIsUsingFallbackData] = useState<boolean>(false);

  const isMountedRef = useRef<boolean>(true);
  const syncTrackerRef = useRef(new SyncRequestTracker());
  const saveCoordinatorRef = useRef(new DraftSaveCoordinator());

  // Synchronize live backend data from FastAPI & Firestore on initialization
  const syncBackendData = async () => {
    const requestId = syncTrackerRef.current.nextRequestId();
    setSyncStatus('loading');
    try {
      const isDeanOnlyRole =
        currentUser?.backendRole === 'DEAN' ||
        (currentUser?.role === 'Dean' &&
          currentUser?.backendRole !== 'ADMIN' &&
          currentUser?.backendRole !== 'CHIEF_COORDINATOR');

      const [
        facRes,
        subRes,
        deptRes,
        labRes,
        roomRes,
        fcrRes,
        secRes,
        altRes,
        prefRes,
        wlRes,
        ttRes,
        slotRes,
        crossFacRes,
      ] = isDeanOnlyRole
        ? await Promise.allSettled([
            Promise.resolve([]),
            Promise.resolve([]),
            aqsApi.getDepartments(),
            aqsApi.getLabs(),
            aqsApi.getRooms(),
            Promise.resolve([]),
            Promise.resolve([]),
            Promise.resolve([]),
            Promise.resolve([]),
            Promise.resolve([]),
            Promise.resolve([]),
            Promise.resolve([]),
            Promise.resolve([]),
          ])
        : await Promise.allSettled([
            aqsApi.getFaculty(),
            aqsApi.getSubjects(),
            aqsApi.getDepartments(),
            aqsApi.getLabs(),
            aqsApi.getRooms(),
            aqsApi.getFixedClassrooms(),
            aqsApi.getSections(),
            aqsApi.getAllotments(),
            aqsApi.getPreferences(),
            aqsApi.getWorkloadRecords(),
            aqsApi.getTimetables(),
            aqsApi.getTimetableSlots({ limit: 500 }),
            aqsApi.getFaculty(undefined, 500, true),
          ]);

      // Ignore stale responses if unmounted or a newer sync request was initiated
      if (!isMountedRef.current || !syncTrackerRef.current.isLatest(requestId)) {
        return;
      }

      const criticalResults = isDeanOnlyRole
        ? [deptRes, roomRes, labRes]
        : [ttRes, slotRes, deptRes, facRes, subRes];
      const firstRejected = criticalResults.find((r) => r.status === 'rejected') as PromiseRejectedResult | undefined;
      const syncOutcome = isDeanOnlyRole
        ? evaluateSyncOutcome({
            timetablesOk: roomRes.status === 'fulfilled' && Array.isArray(roomRes.value),
            slotsOk: labRes.status === 'fulfilled' && Array.isArray(labRes.value),
            departmentsOk: deptRes.status === 'fulfilled' && Array.isArray(deptRes.value),
            facultyOk: true,
            subjectsOk: true,
            firstError: firstRejected?.reason?.message || null,
          })
        : evaluateSyncOutcome({
            timetablesOk: ttRes.status === 'fulfilled' && Array.isArray(ttRes.value),
            slotsOk: slotRes.status === 'fulfilled' && Array.isArray(slotRes.value),
            departmentsOk: deptRes.status === 'fulfilled' && Array.isArray(deptRes.value),
            facultyOk: facRes.status === 'fulfilled' && Array.isArray(facRes.value),
            subjectsOk: subRes.status === 'fulfilled' && Array.isArray(subRes.value),
            firstError: firstRejected?.reason?.message || null,
          });

      // 1. Allotments (Institutional & Subject Allocations)
      let liveAllotments: any[] = [];
      if (altRes.status === 'fulfilled' && Array.isArray(altRes.value)) {
        liveAllotments = altRes.value;
        const liveAllocations: SubjectAllocationItem[] = altRes.value.map((a: any) => ({
          id: a.id,
          subjectId: a.subject_id,
          facultyId: a.faculty_id,
          departmentId: a.department_id ?? null,
          academicYear: (a.academic_year || '2026-2027').replace('-', '–'),
          studentYear:
            a.student_year ||
            (a.semester <= 2
              ? 'First Year'
              : a.semester <= 4
              ? 'Second Year'
              : a.semester <= 6
              ? 'Third Year'
              : 'Fourth Year'),
          semesterNum: a.semester,
          courseCode: a.subject_code || a.subject_id || '',
          courseTitle: a.subject_name || a.subject_id || '',
          semester: a.semester ? (a.semester % 2 !== 0 ? 'Odd Semester' : 'Even Semester') : '',
          section: a.section ? `Section ${String(a.section).replace(/Section\s*/i, '').trim().toUpperCase()}` : '',
          facultyName: a.faculty_name || a.faculty_id || '',
          hoursPerWeek: a.weekly_hours_allocated || a.allocated_hours || 0,
          type: a.is_practical ? 'Laboratory' : 'Theory',
          venue: '',
        }));
        setSubjectAllocations(liveAllocations);
      }

      // 2. Preferences (Faculty & HOD Review)
      let livePrefsList: any[] = [];
      if (prefRes.status === 'fulfilled' && Array.isArray(prefRes.value)) {
        livePrefsList = prefRes.value;
        const livePrefs: FacultyPreferenceRecord[] = prefRes.value.map((p: any) => ({
          id: p.id,
          facultyName: p.faculty_name || p.faculty_id || '',
          empId: p.faculty_id || '',
          department: p.department_id || '',
          subjectCode: p.preferences?.[0]?.subject_code || '',
          subjectTitle: p.preferences?.[0]?.subject_name || '',
          category: 'Department Core',
          priority: (p.preferences?.[0]?.preference_rank === 1 ? '1st Choice' : (p.preferences?.[0]?.preference_rank === 2 ? '2nd Choice' : '3rd Choice')) as any,
          justification: p.hod_comments || p.preferences?.[0]?.notes || '',
          status: p.status === 'FINALIZED' ? 'Accepted' : 'Pending',
          submittedDate: p.created_at ? p.created_at.substring(0, 10) : '',
          remarks: p.hod_comments,
        }));
        setFacultyPreferences(livePrefs);
      }

      // 3. Departments
      if (deptRes.status === 'fulfilled' && Array.isArray(deptRes.value)) {
        const liveDepts: DepartmentInfo[] = deptRes.value.map((d: any) => ({
          id: d.id,
          code: d.code,
          name: d.name,
          category: d.category || '',
          hod: d.hod_faculty_id || '',
          coordinator: d.coordinator_faculty_id || '',
          facultyCount: 0,
          studentCount: 0,
          status: 'Not Started',
          oddSemCompletion: 0,
          evenSemCompletion: 0,
        }));
        setDepartments(liveDepts);
      }

      // 4. Faculty (Department & Basic Science)
      if (facRes.status === 'fulfilled' && Array.isArray(facRes.value)) {
        const liveWorkloadRaw: any[] | null =
          wlRes.status === 'fulfilled' && Array.isArray(wlRes.value) ? wlRes.value : null;
        const liveTtList: any[] =
          ttRes.status === 'fulfilled' && Array.isArray(ttRes.value) ? ttRes.value : [];

        const explicitCoordinatorDeptIdForWl =
          currentUser?.departmentId ??
          (typeof window !== 'undefined' ? window.localStorage.getItem('aqs_user_department_id') : null);
        const wlDeptList =
          deptRes.status === 'fulfilled' && Array.isArray(deptRes.value)
            ? deptRes.value.map((d: any) => ({ id: d.id, code: d.code, name: d.name }))
            : departments;
        const resolvedDeptForWl = resolveCoordinatorDepartment({
          explicitDepartmentId: explicitCoordinatorDeptIdForWl,
          departments: wlDeptList,
        });

        const selectWorkloadRecord = (facId: string, isBasicScience: boolean): any | null => {
          if (!liveWorkloadRaw) return null;
          const candidates = liveWorkloadRaw.filter((w: any) => w.faculty_id === facId);
          if (candidates.length === 0) return null;
          if (candidates.length === 1) return candidates[0];

          const scopedTts = liveTtList.filter((t: any) => {
            const semN = Number(t.semester || 0);
            return isBasicScience
              ? !t.department_id || semN === 1 || semN === 2
              : t.department_id === resolvedDeptForWl.departmentId;
          });
          const targetAy =
            scopedTts.find((t: any) => t.academic_year)?.academic_year ||
            liveAllotments.find((a: any) => a.academic_year)?.academic_year ||
            null;
          const targetSem =
            scopedTts.find((t: any) => t.semester != null)?.semester ??
            (isBasicScience ? 1 : null);

          let pool = targetAy
            ? candidates.filter((w: any) => w.academic_year === targetAy)
            : candidates;
          if (pool.length === 0) pool = candidates;

          if (targetSem != null) {
            const semMatches = pool.filter((w: any) => Number(w.semester) === Number(targetSem));
            if (semMatches.length > 0) pool = semMatches;
          }

          return [...pool].sort((a: any, b: any) =>
            String(b.updated_at || '').localeCompare(String(a.updated_at || ''))
          )[0];
        };

        const mapDutiesFromRecord = (wlRec: any): FacultyAdditionalDuty[] => {
          const details = Array.isArray(wlRec?.duty_details) ? wlRec.duty_details : [];
          if (details.length > 0) {
            return details.map((d: any, dIdx: number) => ({
              id: d.id || `duty-${dIdx}`,
              role: d.role_name || d.role || 'Institutional Duty',
              hours: Number(d.duty_hours ?? d.hours ?? 0),
            }));
          }
          const dutyTotal = Number(wlRec?.institutional_duty_workload ?? 0);
          return dutyTotal > 0
            ? [{ id: 'duty-summary', role: 'Institutional Duties', hours: dutyTotal }]
            : [];
        };

        const liveFacultyBase: DepartmentFaculty[] = facRes.value.map((f: any, i: number) => {
          const facultyPrefDoc = livePrefsList.find(
            (p: any) => p.faculty_id === f.id || p.faculty_name?.toLowerCase() === f.name?.toLowerCase()
          );
          const mappedPrefs: any[] = facultyPrefDoc?.preferences ? facultyPrefDoc.preferences.map((p: any) => ({
            id: `pref-${p.preference_rank || 1}`,
            priority: p.preference_rank || 1,
            subjectCode: p.subject_code,
            subjectTitle: p.subject_name,
            justification: p.notes || ''
          })) : [];
          const mappedFinalized: any[] = facultyPrefDoc?.status === 'FINALIZED' ? mappedPrefs.map((p: any) => ({
            subjectCode: p.subjectCode,
            subjectTitle: p.subjectTitle,
            status: 'Accepted'
          })) : [];

          const assigned = liveAllotments
            .filter((a: any) => a.faculty_id === f.id || a.faculty_name?.toLowerCase() === f.name?.toLowerCase())
            .map((a: any) => a.subject_code || a.subject_name);

          const wlRec = selectWorkloadRecord(f.id, false);
          return {
            id: f.id,
            name: f.name,
            empId: f.emp_id || `EMP${String(i + 1).padStart(3, '0')}`,
            email: f.email || '',
            department: f.department_id || '',
            designation: (f.designation === 'HOD' ? 'Head of Department' : (f.designation || 'Assistant Professor')) as any,
            hasLoginAccess: f.has_login_access !== undefined ? Boolean(f.has_login_access) : (f.is_active ?? true),
            accountStatus: f.is_active ? 'Active' : 'Inactive',
            eligibleYears: ['Second Year', 'Third Year', 'Fourth Year'],
            normHours: Number(wlRec?.max_allowed_hours ?? f.max_weekly_hours ?? 16),
            minHours: Number(wlRec?.min_target_hours ?? f.min_weekly_hours ?? 12),
            maxHours: Number(wlRec?.max_allowed_hours ?? f.max_weekly_hours ?? 16),
            theoryHours: wlRec ? Number(wlRec.total_theory_hours ?? 0) : 0,
            labHours: wlRec ? Number(wlRec.total_lab_hours ?? 0) : 0,
            basicScienceHours: 0,
            hasWorkloadRecord: wlRec !== null,
            additionalDuties: wlRec ? mapDutiesFromRecord(wlRec) : [],
            preferences: mappedPrefs,
            finalizedPreferences: mappedFinalized,
            assignedCourses: assigned,
          };
        });
        setDepartmentFaculty((prev) => {
          if (liveWorkloadRaw !== null) return liveFacultyBase;
          const prevById = new Map(prev.map((item) => [item.id, item]));
          return liveFacultyBase.map((item) => {
            const old = prevById.get(item.id);
            return old
              ? {
                  ...item,
                  normHours: old.normHours,
                  minHours: old.minHours,
                  maxHours: old.maxHours,
                  theoryHours: old.theoryHours,
                  labHours: old.labHours,
                  basicScienceHours: old.basicScienceHours,
                  hasWorkloadRecord: old.hasWorkloadRecord,
                  additionalDuties: old.additionalDuties,
                }
              : item;
          });
        });

        const bsDeptIds = new Set(
          (deptRes.status === 'fulfilled' && Array.isArray(deptRes.value) ? deptRes.value : [])
            .filter((d: any) => d.category?.toUpperCase() === 'BASIC_SCIENCE')
            .map((d: any) => d.id)
        );
        ['dept_math', 'dept_physics', 'dept_chemistry', 'dept_basic_science'].forEach((id) => bsDeptIds.add(id));

        const bsFacultyBase: DepartmentFaculty[] = facRes.value
          .filter((f: any) => bsDeptIds.has(f.department_id))
          .map((f: any, i: number) => {
            const wlRec = selectWorkloadRecord(f.id, true);
            return {
              id: f.id,
              name: f.name,
              empId: f.emp_id || `BS${String(i + 1).padStart(3, '0')}`,
              email: f.email || '',
              department: f.department_id === 'dept_math' ? 'Mathematics' : (f.department_id === 'dept_physics' ? 'Physics' : (f.department_id === 'dept_chemistry' ? 'Chemistry' : f.department_id)),
              designation: (f.designation === 'HOD' ? 'Head of Department' : (f.designation || 'Assistant Professor')) as any,
              hasLoginAccess: f.has_login_access !== undefined ? Boolean(f.has_login_access) : (f.is_active ?? true),
              accountStatus: f.is_active ? 'Active' : 'Inactive',
              eligibleYears: ['First Year'],
              normHours: Number(wlRec?.max_allowed_hours ?? f.max_weekly_hours ?? 16),
              minHours: Number(wlRec?.min_target_hours ?? f.min_weekly_hours ?? 12),
              maxHours: Number(wlRec?.max_allowed_hours ?? f.max_weekly_hours ?? 16),
              theoryHours: wlRec ? Number(wlRec.total_theory_hours ?? 0) : 0,
              labHours: wlRec ? Number(wlRec.total_lab_hours ?? 0) : 0,
              basicScienceHours: 0,
              hasWorkloadRecord: wlRec !== null,
              additionalDuties: wlRec ? mapDutiesFromRecord(wlRec) : [],
              preferences: [],
              finalizedPreferences: [],
              assignedCourses: liveAllotments
                .filter((a: any) => a.faculty_id === f.id)
                .map((a: any) => a.subject_code || a.subject_name),
            };
          });
        setBasicScienceFaculty((prev) => {
          if (liveWorkloadRaw !== null) return bsFacultyBase;
          const prevById = new Map(prev.map((item) => [item.id, item]));
          return bsFacultyBase.map((item) => {
            const old = prevById.get(item.id);
            return old
              ? {
                  ...item,
                  normHours: old.normHours,
                  minHours: old.minHours,
                  maxHours: old.maxHours,
                  theoryHours: old.theoryHours,
                  labHours: old.labHours,
                  basicScienceHours: old.basicScienceHours,
                  hasWorkloadRecord: old.hasWorkloadRecord,
                  additionalDuties: old.additionalDuties,
                }
              : item;
          });
        });

        const crossFacSource =
          crossFacRes.status === 'fulfilled' && Array.isArray(crossFacRes.value) && crossFacRes.value.length > 0
            ? crossFacRes.value
            : facRes.value;
        const crossFacultyList: DepartmentFaculty[] = crossFacSource.map((f: any, i: number) => ({
          id: f.id,
          name: f.name,
          empId: f.emp_id || `EMP${String(i + 1).padStart(3, '0')}`,
          email: f.email || '',
          department: f.department_id || '',
          designation: (f.designation === 'HOD' ? 'Head of Department' : (f.designation || 'Assistant Professor')) as any,
          hasLoginAccess: f.has_login_access !== undefined ? Boolean(f.has_login_access) : (f.is_active ?? true),
          accountStatus: f.is_active ? 'Active' : 'Inactive',
          eligibleYears: ['Second Year', 'Third Year', 'Fourth Year'],
          normHours: Number(f.max_weekly_hours ?? 16),
          minHours: Number(f.min_weekly_hours ?? 12),
          maxHours: Number(f.max_weekly_hours ?? 16),
          theoryHours: 0,
          labHours: 0,
          basicScienceHours: 0,
          hasWorkloadRecord: false,
          additionalDuties: [],
          preferences: [],
          finalizedPreferences: [],
          assignedCourses: [],
        }));
        setCrossDepartmentFaculty(crossFacultyList);
      }

      // 5. Subjects (Department Courses & Basic Science Cycles)
      if (subRes.status === 'fulfilled' && Array.isArray(subRes.value)) {
        const explicitCoordinatorDeptId =
          currentUser?.departmentId ??
          (typeof window !== 'undefined' ? window.localStorage.getItem('aqs_user_department_id') : null);
        const syncDeptList =
          deptRes.status === 'fulfilled' && Array.isArray(deptRes.value)
            ? deptRes.value.map((d: any) => ({ id: d.id, code: d.code, name: d.name }))
            : departments;
        const resolvedDeptForSync = resolveCoordinatorDepartment({
          explicitDepartmentId: explicitCoordinatorDeptId,
          departments: syncDeptList,
        });
        const deptAllotmentSubjectIds = new Set(
          liveAllotments
            .filter((a: any) => a.department_id === resolvedDeptForSync.departmentId)
            .map((a: any) => a.subject_id)
            .filter(Boolean)
        );
        const scopedDeptSubjects = resolvedDeptForSync.departmentId
          ? subRes.value.filter(
              (s: any) =>
                s.department_id === resolvedDeptForSync.departmentId ||
                deptAllotmentSubjectIds.has(s.id) ||
                (s.code && Array.from(deptAllotmentSubjectIds).some((id) => String(id).toLowerCase().includes(s.code.toLowerCase()))) ||
                (s.department_id && ['dept_math', 'dept_humanities', 'dept_basic_science'].includes(s.department_id) && s.semester >= 3)
            )
          : subRes.value;
        const liveSubjects: DeptSubjectItem[] = scopedDeptSubjects.map((s: any) => {
          const semNum = s.semester || 3;
          const ctUpper = String(s.course_type || '').trim().toUpperCase();
          const ecUpper = String(s.event_category || '').trim().toUpperCase();
          const codeUpper = String(s.code || s.subject_code || '').trim().toUpperCase();
          const nameLower = String(s.course_name || s.title || '').trim().toLowerCase();
          const isOpenElective = Boolean(s.is_open_elective) || ecUpper === 'OPEN_ELECTIVE' || ['OEC', 'POEC', 'OE', 'OPEN_ELECTIVE'].includes(ctUpper);
          const isPlacement = Boolean(s.is_placement) || ecUpper === 'PLACEMENT' || ctUpper === 'PLACEMENT' || (!codeUpper && nameLower === 'placement');
          return {
            id: s.id,
            courseCode: s.code || '',
            courseTitle: s.course_name || s.title || '',
            ltp: s.l_t_p || '3:0:0',
            credits: s.credits || 3,
            studentYear: (semNum <= 4 ? 'Second Year' : (semNum <= 6 ? 'Third Year' : 'Fourth Year')) as any,
            semester: (semNum % 2 !== 0 ? 'Odd Semester' : 'Even Semester') as any,
            semNumber: `${semNum}th Sem`,
            semesterNumber: semNum,
            departmentId: s.department_id || null,
            type: s.course_type || (s.is_lab ? 'Laboratory' : 'Theory'),
            hoursPerWeek: s.weekly_hours || 3,
            venue: '',
            assignedFaculty: '',
            eventCategory: s.event_category || undefined,
            isOpenElective,
            isPlacement,
            preferenceMatch: undefined,
          };
        });
        setDeptSubjects(liveSubjects);

        const liveDeanSubjects: DeanSubject[] = subRes.value.map((s: any) => {
          const semNum = s.semester || 3;
          const isFY = !s.department_id || semNum <= 2;
          const matchedAllots = liveAllotments.filter(
            (a: any) => a.subject_id === s.id || (s.code && a.subject_code === s.code)
          );
          const facultyNames = Array.from(
            new Set(matchedAllots.map((a: any) => a.faculty_name || a.faculty_id).filter(Boolean))
          );
          const allotDept = matchedAllots[0]?.department_id;
          const resolvedDept = isFY
            ? null
            : s.department_id
            ? s.department_id.replace('dept_', '').toUpperCase()
            : allotDept
            ? allotDept.replace('dept_', '').toUpperCase()
            : null;
          return {
            id: s.id,
            name: s.course_name || s.title || '',
            code: s.code || '',
            ltp: s.l_t_p || '3:0:0',
            type: s.course_type || (s.is_lab ? 'Laboratory (PCCL)' : 'Theory (PCC/BSC)'),
            credits: s.credits ?? 3,
            numFaculty: facultyNames.length,
            facultyNames,
            academicYear: (matchedAllots[0]?.academic_year || '2026-2027').replace('-', '–'),
            studentYear: isFY
              ? 'First Year'
              : semNum <= 4
              ? 'Second Year'
              : semNum <= 6
              ? 'Third Year'
              : 'Fourth Year',
            semester: semNum % 2 !== 0 ? 'Odd Semester' : 'Even Semester',
            semesterNumber: semNum,
            department: resolvedDept,
            departmentId: s.department_id || null,
            allottedDepartmentIds: matchedAllots.map((a: any) => a.department_id).filter(Boolean),
            section: matchedAllots[0]?.section ? `Section ${matchedAllots[0].section}` : 'Section A',
          };
        });
        setDeanSubjects(liveDeanSubjects);

        const phySeen = new Set<string>();
        const phySubs: BasicScienceSubject[] = [];

        subRes.value.forEach((s: any) => {
          if (isPhysicsCycleSubject(s, liveAllotments)) {
            const code = (s.code || '').trim().toUpperCase();
            const key = code || s.id || s.course_name;
            if (!phySeen.has(key) && !phySeen.has(code) && !phySeen.has(s.id)) {
              if (key) phySeen.add(key);
              if (code) phySeen.add(code);
              if (s.id) phySeen.add(s.id);
              if (s.course_name) phySeen.add(String(s.course_name).toLowerCase().trim());
              phySubs.push(mapToBasicScienceSubject(s, 'Physics', liveAllotments));
            }
          }
        });

        const chemSeen = new Set<string>();
        const chemSubs: BasicScienceSubject[] = [];

        subRes.value.forEach((s: any) => {
          if (isChemistryCycleSubject(s, liveAllotments)) {
            const code = (s.code || '').trim().toUpperCase();
            const key = code || s.id || s.course_name;
            if (!chemSeen.has(key) && !chemSeen.has(code) && !chemSeen.has(s.id)) {
              if (key) chemSeen.add(key);
              if (code) chemSeen.add(code);
              if (s.id) chemSeen.add(s.id);
              if (s.course_name) chemSeen.add(String(s.course_name).toLowerCase().trim());
              chemSubs.push(mapToBasicScienceSubject(s, 'Chemistry', liveAllotments));
            }
          }
        });

        // Scan live allotments for any first-year subjects not present in subRes.value
        liveAllotments.forEach((a: any) => {
          const code = (a.subject_code || '').trim().toUpperCase();
          const name = a.subject_name || '';
          const isPhyAllot = a.cycle?.toLowerCase() === 'physics' || a.department_id === 'dept_physics' || ['D', 'E', 'F'].includes(a.section) || name.toLowerCase().includes('physics') || code.startsWith('25PH');
          const isChemAllot = a.cycle?.toLowerCase() === 'chemistry' || a.department_id === 'dept_chemistry' || ['A', 'B', 'C'].includes(a.section) || name.toLowerCase().includes('chemistry') || code.startsWith('25CH');

          if (isPhyAllot) {
            const key = code || a.subject_id || name;
            if (key && !phySeen.has(key) && !phySeen.has(code) && !phySeen.has(a.subject_id)) {
              phySeen.add(key);
              if (code) phySeen.add(code);
              if (a.subject_id) phySeen.add(a.subject_id);
              const fName = a.faculty_name || a.faculty_id;
              phySubs.push({
                id: a.subject_id || `sub_phy_${code.toLowerCase().replace(/[^a-z0-9]/g, '_')}`,
                cycle: 'Physics',
                name: name || code,
                code: code,
                ltp: a.is_practical ? '0:0:2' : '3:0:0',
                type: a.is_practical ? 'Practical' : 'Theory',
                credits: a.is_practical ? 1.5 : 4,
                numFaculty: fName ? 1 : 1,
                facultyNames: fName ? [fName] : [],
                semesterNumber: a.semester || 1,
              });
            }
          }

          if (isChemAllot) {
            const key = code || a.subject_id || name;
            if (key && !chemSeen.has(key) && !chemSeen.has(code) && !chemSeen.has(a.subject_id)) {
              chemSeen.add(key);
              if (code) chemSeen.add(code);
              if (a.subject_id) chemSeen.add(a.subject_id);
              const fName = a.faculty_name || a.faculty_id;
              chemSubs.push({
                id: a.subject_id || `sub_chem_${code.toLowerCase().replace(/[^a-z0-9]/g, '_')}`,
                cycle: 'Chemistry',
                name: name || code,
                code: code,
                ltp: a.is_practical ? '0:0:2' : '3:0:0',
                type: a.is_practical ? 'Practical' : 'Theory',
                credits: a.is_practical ? 1.5 : 4,
                numFaculty: fName ? 1 : 1,
                facultyNames: fName ? [fName] : [],
                semesterNumber: a.semester || 1,
              });
            }
          }
        });

        setPhysicsSubjects(phySubs);
        setChemistrySubjects(chemSubs);
      }

      // 6. Workload Records
      if (wlRes.status === 'fulfilled' && Array.isArray(wlRes.value)) {
        const liveWorkload: FacultyWorkloadRecord[] = wlRes.value.map((w: any) => ({
          id: w.id,
          name: w.faculty_name || w.faculty_id || '',
          empId: w.faculty_id || '',
          department: w.department_id || '',
          designation: w.designation || '',
          theoryHours: w.total_theory_hours || 0,
          labHours: w.total_lab_hours || 0,
          otherHours: 0,
          maxHours: w.max_allowed_hours || 16,
          assignedHours: w.total_hours || 0,
          status: w.is_overloaded ? 'Overallocated' : 'Normal',
          assignedCourses: w.allotment_ids || [],
          preferenceStatus: w.preference_status || '',
        }));
        setFacultyWorkload(liveWorkload);
      }

      // 7. Timetable Slots & Timetables - Scoped strictly per class/section
      // Only update timetable maps when BOTH timetables and slots succeeded so partial failures never corrupt state
      if (
        ttRes.status === 'fulfilled' &&
        Array.isArray(ttRes.value) &&
        slotRes.status === 'fulfilled' &&
        Array.isArray(slotRes.value)
      ) {
        setLiveTimetableSlots(slotRes.value);
        const liveEntries: TimetableCellEntry[] = slotRes.value.map((s: any) => ({
          day: (s.day.charAt(0).toUpperCase() + s.day.slice(1).toLowerCase()) as any,
          period: s.period || s.slot_number || 1,
          courseCode: s.subject_code || s.subject_id,
          courseTitle: s.subject_name || s.subject_id,
          facultyName: s.faculty_name || s.faculty_id,
          room: (s.room_name && !s.room_name.toLowerCase().includes('provisional') && s.room_name !== 'Lecture Hall AB04' && s.room_name !== 'LH-201') ? s.room_name : '',
          section: s.section ? `Section ${s.section}` : 'Section A',
          isLockedSlot: s.is_locked || false,
          lockedStage: 'Institutional (Dean)',
          lockedReason: s.lock_reason,
        }));
        setTimetableEntries(liveEntries);

        const normalizeDeptKey = (rawDept?: string | null): string => {
          const cleaned = String(rawDept || '').trim().replace(/^dept_/i, '').replace(/[^a-z0-9]/gi, '').toUpperCase();
          return cleaned || 'AIDS';
        };

        const sectionCycleMap = new Map<string, 'Physics' | 'Chemistry'>();
        if (secRes.status === 'fulfilled' && Array.isArray(secRes.value)) {
          secRes.value.forEach((secDoc: any) => {
            const secCycleRaw = String(secDoc.cycle || '').trim().toUpperCase();
            if (secCycleRaw !== 'PHYSICS' && secCycleRaw !== 'CHEMISTRY') return;
            const secAy = String(secDoc.academic_year || '2026-2027').replace('-', '–');
            const secSem = Number(secDoc.semester || 1);
            const secLetter = String(secDoc.section || secDoc.name || '').replace(/Section\s*/i, '').trim().toUpperCase();
            if (secLetter) {
              sectionCycleMap.set(`${secAy}_${secSem}_${secLetter}`, secCycleRaw === 'CHEMISTRY' ? 'Chemistry' : 'Physics');
            }
          });
        }

        const ttCycleById = new Map<string, 'Physics' | 'Chemistry'>();
        const resolveFirstYearCycle = (params: {
          ttId?: string | null;
          explicitCycle?: string | null;
          ayStr: string;
          semNum: number;
          cleanSec: string;
          subCode?: string;
          subTitle?: string;
        }): 'Physics' | 'Chemistry' => {
          const exp = String(params.explicitCycle || '').trim().toUpperCase();
          if (exp === 'CHEMISTRY') return 'Chemistry';
          if (exp === 'PHYSICS') return 'Physics';
          const tid = String(params.ttId || '').toLowerCase();
          if (tid.includes('chem')) return 'Chemistry';
          if (tid.includes('phys')) return 'Physics';
          if (tid && ttCycleById.has(tid)) return ttCycleById.get(tid)!;
          const mapped = sectionCycleMap.get(`${params.ayStr}_${params.semNum}_${params.cleanSec}`);
          if (mapped) return mapped;
          if ((params.subCode && params.subCode.toUpperCase().includes('CHE')) || (params.subTitle && params.subTitle.toLowerCase().includes('chemistry'))) {
            return 'Chemistry';
          }
          return 'Physics';
        };

        ttRes.value.forEach((t: any) => {
          const isFY = !t.department_id || t.semester === 1 || t.semester === 2;
          if (!isFY || !t.id) return;
          const tAy = (t.academic_year || '2026-2027').replace('-', '–');
          const tSem = Number(t.semester || 1);
          const tSec = String(t.section || 'A').replace(/Section\s*/i, '').trim().toUpperCase();
          const resolved = resolveFirstYearCycle({
            ttId: t.id,
            explicitCycle: t.cycle,
            ayStr: tAy,
            semNum: tSem,
            cleanSec: tSec,
          });
          ttCycleById.set(String(t.id).toLowerCase(), resolved);
        });

        const slotsByTtId = new Map<string, any[]>();
        slotRes.value.forEach((s: any) => {
          const tid = String(s.timetable_id || '').trim();
          if (!tid) return;
          if (!slotsByTtId.has(tid)) slotsByTtId.set(tid, []);
          slotsByTtId.get(tid)!.push(s);
        });

        const mapSlotToDeptPlacement = (s: any) => {
          const day = (s.day.charAt(0).toUpperCase() + s.day.slice(1).toLowerCase()) as any;
          const startPeriod = s.period || s.slot_number || 1;
          const duration = s.duration_slots || 1;
          const subCode = s.subject_code || s.subject_id;
          const subTitle = s.subject_name || s.subject_id;
          const facName = s.faculty_name || s.faculty_id;
          const rawRoom = (s.room_name || s.room_id || '').trim();
          const isPlaceholder = !rawRoom || rawRoom === 'LH-201' || rawRoom === 'Lecture Hall AB04' || rawRoom === 'room_default' || rawRoom.toLowerCase().includes('provisional');
          const roomName = isPlaceholder ? '' : rawRoom;
          return {
            id: s.id,
            day,
            startPeriod,
            duration,
            subjectId: s.subject_id ?? undefined,
            subjectCode: subCode,
            subjectTitle: subTitle,
            facultyId: s.faculty_id && s.faculty_id !== 'fac_unassigned' ? s.faculty_id : undefined,
            coFacultyIds: Array.isArray(s.co_faculty_ids) ? s.co_faculty_ids : undefined,
            facultyName: facName,
            room: roomName,
            roomId: s.room_id && s.room_id !== 'room_default' ? s.room_id : undefined,
            labId: s.lab_id || undefined,
            isLockedSlot: s.is_locked || false,
            batch: s.batch ?? null,
            is_practical: Boolean(s.is_practical),
            is_lab: Boolean(s.is_lab),
            practicalSessionId: s.practical_session_id ?? undefined,
          } as any;
        };

        const mapSlotToDeanPlacement = (s: any) => {
          const day = (s.day.charAt(0).toUpperCase() + s.day.slice(1).toLowerCase()) as any;
          const startPeriod = s.period || s.slot_number || 1;
          const duration = s.duration_slots || 1;
          const subCode = s.subject_code || s.subject_id;
          const subTitle = s.subject_name || s.subject_id;
          const facName = s.faculty_name || s.faculty_id;
          const rawRoom = (s.room_name || s.room_id || '').trim();
          const isPlaceholder = !rawRoom || rawRoom === 'LH-201' || rawRoom === 'Lecture Hall AB04' || rawRoom === 'room_default' || rawRoom.toLowerCase().includes('provisional');
          const roomName = isPlaceholder ? '' : rawRoom;
          return {
            id: s.id,
            day,
            startPeriod,
            duration,
            subjectCode: subCode,
            subjectName: subTitle,
            facultyName: facName,
            room: roomName || undefined,
            subjectId: s.subject_id,
          };
        };

        const mapSlotToCyclePlacement = (s: any) => {
          const day = (s.day.charAt(0).toUpperCase() + s.day.slice(1).toLowerCase()) as any;
          const startPeriod = s.period || s.slot_number || 1;
          const duration = s.duration_slots || 1;
          const subCode = s.subject_code || s.subject_id;
          const subTitle = s.subject_name || s.subject_id;
          const facName = s.faculty_name || s.faculty_id;
          const rawRoom = (s.room_name || s.room_id || '').trim();
          const isPlaceholder = !rawRoom || rawRoom === 'LH-201' || rawRoom === 'Lecture Hall AB04' || rawRoom === 'room_default' || rawRoom.toLowerCase().includes('provisional');
          const roomName = isPlaceholder ? '' : rawRoom;
          return {
            id: s.id,
            day,
            startPeriod,
            duration,
            subjectId: s.subject_id ?? undefined,
            subjectCode: subCode,
            subjectName: subTitle,
            facultyId: s.faculty_id && s.faculty_id !== 'fac_unassigned' ? s.faculty_id : undefined,
            coFacultyIds: Array.isArray(s.co_faculty_ids) ? s.co_faculty_ids : undefined,
            facultyName: facName,
            room: roomName,
            roomId: s.room_id && s.room_id !== 'room_default' ? s.room_id : undefined,
            labId: s.lab_id || undefined,
            isDeanLocked: s.is_locked || false,
            lockedReason: s.lock_reason,
            batch: s.batch ?? null,
            is_practical: Boolean(s.is_practical),
            is_lab: Boolean(s.is_lab),
            practicalSessionId: s.practical_session_id ?? undefined,
          } as any;
        };

        const nextDeptTimetables: Record<string, DeptSectionTimetable> = {};
        const nextDeanTimetables: Record<string, DeanSectionTimetable> = {};
        const nextCycleTimetables: Record<string, CycleSectionTimetable> = {};
        const deptCanonicalWinner = new Set<string>();
        const cycleCanonicalWinner = new Set<string>();

        setLiveTimetables(ttRes.value);
        ttRes.value.forEach((t: any) => {
          const semNum = Number(t.semester || (t.semester_type === 'EVEN' ? 2 : 1));
          const isFY = !t.department_id || semNum === 1 || semNum === 2;
          const sy = isFY ? 'First Year' : (semNum <= 4 ? 'Second Year' : (semNum <= 6 ? 'Third Year' : 'Fourth Year'));
          const sem = t.semester_type === 'EVEN' ? 'Even Semester' : 'Odd Semester';
          const cleanSec = (t.section || 'A').replace(/Section\s*/i, '').trim().toUpperCase();
          const sec = `Section ${cleanSec}`;
          const dept = isFY ? null : normalizeDeptKey(t.department_id);
          const ay = (t.academic_year || '2026-2027').replace('-', '–');
          const ayUnderscore = (t.academic_year || '2026-2027').replace('–', '-').replace('-', '_');
          const ttSlots = slotsByTtId.get(String(t.id || '').trim()) || [];
          const k = isFY
            ? `${ay}_First Year_${sem}_${sec}`
            : `${ay}_${sy}_${sem}_${dept}_${sec}`;

          const isFinal = t.status === 'FINALIZED' || t.status === 'PUBLISHED';
          if (!nextDeanTimetables[k] || ttSlots.length > 0) {
            nextDeanTimetables[k] = {
              academicYear: ay,
              studentYear: sy,
              semester: sem,
              department: dept,
              section: sec,
              status: isFinal ? (t.status as any) : 'DRAFT',
              isFinalized: isFinal,
              placements: ttSlots.map(mapSlotToDeanPlacement),
            };
          }

          if (!isFY && dept) {
            const deptKey = `${ay}_${sy}_${sem}_${dept}_${sec}`;
            const canonicalDeptId = `tt_${ayUnderscore}_${dept.toLowerCase()}_sem${semNum}_sec${cleanSec.toLowerCase()}`;
            const isCanonical = t.id === canonicalDeptId;
            if (isCanonical || (!deptCanonicalWinner.has(deptKey) && (!nextDeptTimetables[deptKey] || ttSlots.length > 0))) {
              if (isCanonical) deptCanonicalWinner.add(deptKey);
              nextDeptTimetables[deptKey] = {
                academicYear: ay,
                studentYear: sy as any,
                semester: sem as any,
                department: dept,
                section: sec,
                isDraft: t.status !== 'FINALIZED' && t.status !== 'PUBLISHED',
                isPublished: t.status === 'PUBLISHED',
                lastSaved: t.updated_at || new Date().toISOString(),
                placements: mergeConsecutiveLabPlacements(ttSlots.map(mapSlotToDeptPlacement)),
              };
            }
          }

          if (isFY) {
            const cyc = resolveFirstYearCycle({
              ttId: t.id,
              explicitCycle: t.cycle,
              ayStr: ay,
              semNum,
              cleanSec,
            });
            const cycKey = `${cyc}_${ay}_${sem}_${sec}`;
            const canonicalFyId = `tt_${ayUnderscore}_firstyear_sem${semNum}_sec${cleanSec.toLowerCase()}`;
            const isCanonical = t.id === canonicalFyId;
            if (isCanonical || (!cycleCanonicalWinner.has(cycKey) && (!nextCycleTimetables[cycKey] || ttSlots.length > 0))) {
              if (isCanonical) cycleCanonicalWinner.add(cycKey);
              nextCycleTimetables[cycKey] = {
                cycle: cyc as any,
                academicYear: ay,
                studentYear: 'First Year',
                semester: sem,
                section: sec,
                status: isFinal ? (t.status as any) : 'DRAFT',
                isFinalized: isFinal,
                placements: mergeConsecutiveLabPlacements(ttSlots.map(mapSlotToCyclePlacement)),
              };
            }
          }
        });

        setDeptTimetables((prev) => {
          const merged: Record<string, DeptSectionTimetable> = { ...prev, ...nextDeptTimetables };
          Object.keys(merged).forEach((k) => {
            const inNext = Object.prototype.hasOwnProperty.call(nextDeptTimetables, k);
            if (!inNext) {
              if (explicitEmptyKeysRef.current.has(k)) {
                explicitEmptyKeysRef.current.delete(k);
                merged[k] = { ...merged[k], placements: [] };
              }
              return;
            }
            if (merged[k].placements.length === 0) {
              if (explicitEmptyKeysRef.current.has(k)) {
                explicitEmptyKeysRef.current.delete(k);
              } else if (prev[k]?.placements?.length) {
                merged[k] = { ...merged[k], placements: prev[k].placements };
              }
            } else {
              explicitEmptyKeysRef.current.delete(k);
            }
          });
          return merged;
        });
        setDeanTimetables(nextDeanTimetables);
        setCycleTimetables((prev) => {
          const merged: Record<string, CycleSectionTimetable> = { ...prev, ...nextCycleTimetables };
          Object.keys(merged).forEach((k) => {
            const inNext = Object.prototype.hasOwnProperty.call(nextCycleTimetables, k);
            if (!inNext) {
              if (explicitEmptyKeysRef.current.has(k)) {
                explicitEmptyKeysRef.current.delete(k);
                merged[k] = { ...merged[k], placements: [] };
              }
              return;
            }
            if (merged[k].placements.length === 0) {
              if (explicitEmptyKeysRef.current.has(k)) {
                explicitEmptyKeysRef.current.delete(k);
              } else if (prev[k]?.placements?.length) {
                merged[k] = { ...merged[k], placements: prev[k].placements };
              }
            } else {
              explicitEmptyKeysRef.current.delete(k);
            }
          });
          return merged;
        });
      }

      // 8. Fixed Classrooms, Labs, Rooms, Sections
      if (fcrRes.status === 'fulfilled' && Array.isArray(fcrRes.value)) {
        setFixedClassrooms(fcrRes.value);
      }
      if (labRes.status === 'fulfilled' && Array.isArray(labRes.value)) {
        setLabs(labRes.value);
      }
      if (roomRes.status === 'fulfilled' && Array.isArray(roomRes.value)) {
        setRooms(roomRes.value);
      }
      if (secRes.status === 'fulfilled' && Array.isArray(secRes.value)) {
        setSections(secRes.value);
      }

      setSyncStatus(syncOutcome.syncStatus);
      setIsBackendConnected(syncOutcome.isBackendConnected);
      setBackendSyncError(syncOutcome.backendSyncError);
      setIsUsingFallbackData(syncOutcome.isUsingFallbackData);
      if (!syncOutcome.isBackendConnected) {
        console.warn('[AQS Backend Warning] Synchronization failed:', syncOutcome.backendSyncError);
      }
    } catch (err: any) {
      if (!isMountedRef.current || !syncTrackerRef.current.isLatest(requestId)) {
        return;
      }
      setSyncStatus('error');
      setIsBackendConnected(false);
      setIsUsingFallbackData(false);
      setBackendSyncError(`FastAPI connection error: ${err?.message || err}`);
      console.warn('Live backend data fetch failed:', err);
    }
  };

  useEffect(() => {
    isMountedRef.current = true;
    let active = true;
    if (isAuthLoading) {
      return () => {
        active = false;
      };
    }

    syncBackendData();

    // Subscribe to live backend mutation events via SSE when authenticated
    if (isAuthenticated) {
      realtimeStream.connect();
    }
    const unsubscribe = realtimeStream.subscribe((event) => {
      if (active) {
        const evtType = String(event?.type || '').toUpperCase();
        const evtTtId = String((event as any)?.entity_id || (event as any)?.data?.timetable_id || '').trim();
        if (evtType === 'POLL_REFRESH') {
          invalidateClientCache('/timetables');
          invalidateClientCache('/timetable-slots');
          invalidateClientCache('/workload-records');
          syncBackendData();
          return;
        }
        if (evtType === 'TIMETABLE_SAVED' && evtTtId && saveCoordinatorRef.current.isSaving(evtTtId)) {
          return;
        }
        if (event && event.type) {
          const t = event.type.toUpperCase();
          if (t.startsWith('FACULTY_')) {
            invalidateClientCache('/faculty');
            invalidateClientCache('/workload-records');
          } else if (t.startsWith('ALLOTMENT_')) {
            invalidateClientCache('/allotments');
            invalidateClientCache('/workload-records');
            invalidateClientCache('/timetables');
          } else if (t.startsWith('TIMETABLE_')) {
            invalidateClientCache('/timetables');
            invalidateClientCache('/timetable-slots');
            invalidateClientCache('/workload-records');
          } else if (t.startsWith('FIXED_CLASSROOM_')) {
            invalidateClientCache('/fixed-classrooms');
          } else if (t.startsWith('ROOM_') || t.startsWith('FACILITIES_')) {
            invalidateClientCache('/rooms');
            invalidateClientCache('/labs');
          } else {
            invalidateClientCache();
          }
        } else {
          invalidateClientCache();
        }
        syncBackendData();
      }
    });

    return () => {
      active = false;
      isMountedRef.current = false;
      unsubscribe();
      realtimeStream.disconnect();
    };
  }, [isAuthLoading, isAuthenticated, currentUser?.uid]);

  // Helper to add audit log
  const pushAudit = (
    role: string,
    user: string,
    action: string,
    stage: 'Institutional' | 'Basic Science' | 'Department' | 'Publication',
    version: string,
    remarks: string
  ) => {
    const newEntry: AuditLogEntry = {
      id: `log-${Date.now()}`,
      timestamp: new Date().toLocaleString('en-US', {
        year: 'numeric',
        month: 'short',
        day: '2-digit',
        hour: '2-digit',
        minute: '2-digit',
      }),
      role,
      user,
      action,
      stage,
      version,
      remarks,
    };
    setAuditLogs((prev) => [newEntry, ...prev]);
  };

  // Institutional Handlers (Dean)
  const addInstitutionalSlot = (slot: Omit<InstitutionalSlot, 'id' | 'locked'>) => {
    const newSlot: InstitutionalSlot = {
      ...slot,
      id: `inst-${Date.now()}`,
      locked: false,
    };
    setInstitutionalSlots((prev) => [...prev, newSlot]);
  };

  const updateInstitutionalSlot = (id: string, updates: Partial<InstitutionalSlot>) => {
    setInstitutionalSlots((prev) =>
      prev.map((s) => (s.id === id ? { ...s, ...updates } : s))
    );
  };

  const removeInstitutionalSlot = (id: string) => {
    setInstitutionalSlots((prev) => prev.filter((s) => s.id !== id));
  };

  const finalizeInstitutionalSchedule = (remarks: string) => {
    setDeanStatus('FINALIZED');
    setDeanVersion('v1.0');
    const now = new Date().toLocaleString('en-US', {
      year: 'numeric',
      month: 'short',
      day: '2-digit',
      hour: '2-digit',
      minute: '2-digit',
    });
    setDeanFinalizedTimestamp(now);
    setRequiresRevalidation(false);
    pushAudit(
      'Principal',
      'Institutional Administration',
      'FINALIZED_INSTITUTIONAL_SCHEDULE',
      'Institutional',
      'v1.0-finalized',
      remarks || 'Institutional fixed slots and activities finalized.'
    );
  };

  const reopenDeanSchedule = (reason: string) => {
    setDeanStatus('DRAFT');
    setDeanVersion('v1.1-draft');
    setRequiresRevalidation(true);
    pushAudit(
      'Principal',
      'Institutional Administration',
      'REOPENED_INSTITUTIONAL_SCHEDULE',
      'Institutional',
      'v1.1-draft',
      reason || 'Reopened institutional schedule for amendments.'
    );
  };

  const assertBackendConnectedForMutation = () => {
    if (!isBackendConnected || syncStatus === 'loading' || syncStatus === 'error') {
      throw new Error('Backend synchronization is not ready. Please wait or retry sync.');
    }
  };

  const resolveSemesterNumber = (studentYear?: string, semesterLabel?: string, fallback: number = 3): number => {
    const isEven = (semesterLabel || '').toLowerCase().includes('even');
    if (studentYear === 'First Year') return isEven ? 2 : 1;
    if (studentYear === 'Second Year') return isEven ? 4 : 3;
    if (studentYear === 'Third Year') return isEven ? 6 : 5;
    if (studentYear === 'Fourth Year') return isEven ? 8 : 7;
    return fallback;
  };

  const resolveFacultyRecord = (facultyNameOrId: string) => {
    const clean = (facultyNameOrId || '').trim().toLowerCase();
    const allFac = [...departmentFaculty, ...basicScienceFaculty, ...crossDepartmentFaculty];
    return allFac.find(
      (f) => f.id.toLowerCase() === clean || f.name.trim().toLowerCase() === clean
    );
  };

  const upsertAllocationRecord = async (params: {
    subjectId: string;
    subjectCode?: string;
    subjectName: string;
    facultyNameOrId: string;
    academicYear?: string;
    studentYear?: string;
    semesterNum: number;
    departmentId: string | null;
    section?: string;
    weeklyHours?: number;
    isPractical?: boolean;
    role?: string;
  }) => {
    const fac = resolveFacultyRecord(params.facultyNameOrId);
    if (!fac) {
      throw new Error(`Faculty "${params.facultyNameOrId}" was not found in backend faculty records.`);
    }
    const cleanAy = (params.academicYear || institutionalConfig.academicYear || '2026-2027').replace('–', '-').trim();
    const cleanSec = (params.section || 'A').replace(/Section\s*/i, '').trim().toUpperCase();
    const effectiveDept = params.semesterNum <= 2 ? null : params.departmentId;

    const saved = await aqsApi.upsertAllotment(
      {
        academic_year: cleanAy,
        semester: params.semesterNum,
        student_year: params.studentYear,
        department_id: effectiveDept,
        subject_id: params.subjectId,
        faculty_id: fac.id,
        subject_code: params.subjectCode,
        subject_name: params.subjectName,
        faculty_name: fac.name,
        section: cleanSec,
        weekly_hours_allocated: params.weeklyHours || 3,
        is_practical: Boolean(params.isPractical),
      },
      params.role || 'coordinator'
    );

    if (isMountedRef.current) {
      const mapped: SubjectAllocationItem = {
        id: saved.id,
        subjectId: saved.subject_id,
        facultyId: saved.faculty_id,
        departmentId: saved.department_id ?? null,
        academicYear: cleanAy.replace('-', '–'),
        studentYear: params.studentYear,
        semesterNum: params.semesterNum,
        courseCode: saved.subject_code || params.subjectCode || '',
        courseTitle: saved.subject_name || params.subjectName,
        semester: params.semesterNum % 2 !== 0 ? 'Odd Semester' : 'Even Semester',
        section: `Section ${cleanSec}`,
        facultyName: saved.faculty_name || fac.name,
        hoursPerWeek: saved.weekly_hours_allocated || params.weeklyHours || 3,
        type: saved.is_practical ? 'Laboratory' : 'Theory',
        venue: '',
      };
      setSubjectAllocations((prev) => {
        const idx = prev.findIndex((item) => item.id === mapped.id);
        if (idx >= 0) {
          const next = [...prev];
          next[idx] = mapped;
          return next;
        }
        return [mapped, ...prev];
      });
    }
    return saved;
  };

  // Dean Subject & Timetable Actions are disabled in the restructured workflow.
  // Dean role is restricted strictly to Institutional Classrooms & Laboratories management.
  const DEAN_RESTRICTED_ERROR =
    'Access denied: Dean responsibilities are restricted to Institutional Classrooms & Laboratories management.';

  const addDeanSubject = async (_sub: Omit<DeanSubject, 'id'>): Promise<void> => {
    throw new Error(DEAN_RESTRICTED_ERROR);
  };

  const updateDeanSubject = async (_id: string, _updates: Partial<DeanSubject>): Promise<void> => {
    throw new Error(DEAN_RESTRICTED_ERROR);
  };

  const deleteDeanSubject = async (_id: string): Promise<void> => {
    throw new Error(DEAN_RESTRICTED_ERROR);
  };

  const saveDeanSectionTimetable = async (_key: string, _data: DeanSectionTimetable): Promise<void> => {
    throw new Error(DEAN_RESTRICTED_ERROR);
  };

  // Basic Science Handlers
  const updateFirstYearSection = (id: string, updates: Partial<FirstYearSection>) => {
    setFirstYearSections((prev) =>
      prev.map((sec) => (sec.id === id ? { ...sec, ...updates } : sec))
    );
  };

  const finalizeBasicScienceSchedule = (remarks: string) => {
    setBasicScienceManualStatus('FINALIZED');
    setBasicScienceVersion('v1.0');
    const now = new Date().toLocaleString('en-US', {
      year: 'numeric',
      month: 'short',
      day: '2-digit',
      hour: '2-digit',
      minute: '2-digit',
    });
    setBasicScienceFinalizedTimestamp(now);
    pushAudit(
      'Basic Science Coordinator',
      'Dr. Ravindra',
      'FINALIZED_BASIC_SCIENCE_SCHEDULE',
      'Basic Science',
      'v1.0-finalized',
      remarks || 'First-year Physics and Chemistry cycle allocations finalized.'
    );
  };

  const reopenBasicScienceSchedule = (reason: string) => {
    setBasicScienceManualStatus('DRAFT');
    setBasicScienceVersion('v1.1-draft');
    setRequiresRevalidation(true);
    pushAudit(
      'Basic Science Coordinator',
      'Dr. Ravindra',
      'REOPENED_BASIC_SCIENCE_SCHEDULE',
      'Basic Science',
      'v1.1-draft',
      reason || 'Reopened basic science schedule for revision.'
    );
  };

  // Basic Science Redesign Handlers
  const addBasicScienceSubject = (sub: Omit<BasicScienceSubject, 'id'>) => {
    const semNumber = sub.cycle === 'Physics' ? 1 : 2;
    const newId = `sub_${sub.code ? sub.code.toLowerCase().replace(/[^a-z0-9]/g, '_') : `bs_${Date.now()}`}`;
    const newSubject: BasicScienceSubject = {
      ...sub,
      id: newId,
    };
    if (sub.cycle === 'Physics') {
      setPhysicsSubjects((prev) => [newSubject, ...prev]);
    } else {
      setChemistrySubjects((prev) => [newSubject, ...prev]);
    }

    const parsedCredits = typeof sub.credits === 'number' ? sub.credits : (parseInt(String(sub.credits || '3'), 10) || 3);
    aqsApi.createSubject({
      id: newId,
      code: sub.code,
      course_name: sub.name,
      title: sub.name,
      department_id: 'dept_basic_science',
      semester: semNumber,
      credits: parsedCredits,
      l_t_p: sub.ltp || (sub.type?.toLowerCase().includes('lab') ? '0:0:2' : '3:0:0'),
      course_type: sub.type || 'Theory',
      weekly_hours: parsedCredits,
      is_lab: sub.type?.toLowerCase().includes('lab') || false,
    }).then(async () => {
      if (sub.facultyNames && sub.facultyNames.length > 0) {
        try {
          await upsertAllocationRecord({
            subjectId: newId,
            subjectCode: sub.code,
            subjectName: sub.name,
            facultyNameOrId: sub.facultyNames[0],
            semesterNum: semNumber,
            departmentId: null,
            section: 'A',
            weeklyHours: parsedCredits,
            isPractical: sub.type?.toLowerCase().includes('lab') || false,
            role: 'basic_science_coordinator',
          });
        } catch (allotErr) {
          console.warn('Basic Science allocation save warning:', allotErr);
        }
      }
    }).catch((err) => {
      console.warn('Basic Science subject creation offline / sync warning:', err);
    });
  };

  const updateBasicScienceSubject = (id: string, updates: Partial<BasicScienceSubject>) => {
    setPhysicsSubjects((prev) =>
      prev.map((s) => (s.id === id ? { ...s, ...updates } : s))
    );
    setChemistrySubjects((prev) =>
      prev.map((s) => (s.id === id ? { ...s, ...updates } : s))
    );

    const payload: any = {};
    if (updates.name) {
      payload.course_name = updates.name;
      payload.title = updates.name;
    }
    if (updates.code) payload.code = updates.code;
    if (updates.credits !== undefined) {
      payload.credits = typeof updates.credits === 'number' ? updates.credits : (parseInt(String(updates.credits || '3'), 10) || 3);
    }
    if (updates.ltp) payload.l_t_p = updates.ltp;
    if (updates.type) payload.course_type = updates.type;

    if (Object.keys(payload).length > 0) {
      aqsApi.updateSubject(id, payload).catch((err) => {
        console.warn('Basic Science subject update offline / sync warning:', err);
      });
    }

    if (updates.facultyNames && updates.facultyNames.length > 0) {
      const existing = [...physicsSubjects, ...chemistrySubjects].find((s) => s.id === id);
      const semNum = existing?.cycle === 'Physics' ? 1 : 2;
      upsertAllocationRecord({
        subjectId: id,
        subjectCode: updates.code || existing?.code,
        subjectName: updates.name || existing?.name || '',
        facultyNameOrId: updates.facultyNames[0],
        semesterNum: semNum,
        departmentId: null,
        section: 'A',
        weeklyHours: typeof updates.credits === 'number' ? updates.credits : (existing?.credits as number || 3),
        isPractical: updates.type === 'Practical' || existing?.type === 'Practical',
        role: 'basic_science_coordinator',
      }).catch((allotErr) => {
        console.warn('Basic Science allotment update warning:', allotErr);
      });
    } else if (updates.facultyNames && updates.facultyNames.length === 0) {
      const existingAlloc = subjectAllocations.find((a) => a.subjectId === id);
      if (existingAlloc?.id && !existingAlloc.id.startsWith('alloc-')) {
        aqsApi.deleteAllotment(existingAlloc.id, 'basic_science_coordinator').catch((err) => {
          console.warn('Could not persist Basic Science allotment deletion:', err);
        });
      }
      setSubjectAllocations((prev) => prev.filter((a) => a.id !== existingAlloc?.id && a.subjectId !== id));
    }
  };

  const deleteBasicScienceSubject = (id: string) => {
    setPhysicsSubjects((prev) => prev.filter((s) => s.id !== id));
    setChemistrySubjects((prev) => prev.filter((s) => s.id !== id));
    aqsApi.deleteSubject(id).catch((err) => {
      console.warn('Basic Science subject deletion offline / sync warning:', err);
    });
  };

  const addCycleSection = (cycle: 'Physics' | 'Chemistry', sectionName: string) => {
    const trimmed = sectionName.trim();
    if (!trimmed) return;
    if (cycle === 'Physics') {
      setPhysicsSections((prev) => (prev.includes(trimmed) ? prev : [...prev, trimmed]));
    } else {
      setChemistrySections((prev) => (prev.includes(trimmed) ? prev : [...prev, trimmed]));
    }
  };

  const removeCycleSection = (cycle: 'Physics' | 'Chemistry', sectionName: string) => {
    if (cycle === 'Physics') {
      setPhysicsSections((prev) => (prev.length > 1 ? prev.filter((s) => s !== sectionName) : prev));
    } else {
      setChemistrySections((prev) => (prev.length > 1 ? prev.filter((s) => s !== sectionName) : prev));
    }
  };

  const saveCycleTimetable = async (key: string, data: CycleSectionTimetable): Promise<void> => {
    const { ttId, semesterNum, departmentId, cleanAy, cleanSection } = buildCycleTimetableId({
      cycle: data.cycle,
      academicYear: data.academicYear,
      semester: data.semester,
      section: data.section,
    });

    saveCoordinatorRef.current.assertCanSave({
      syncStatus,
      isBackendConnected,
      isUsingFallbackData,
      timetableId: ttId,
      scopeKey: key,
      academicYear: cleanAy,
      semester: semesterNum,
      section: cleanSection,
    });

    saveCoordinatorRef.current.beginSave(ttId);
    setActiveSaveCount((c) => c + 1);
    try {
      const draftPayload: TimetableDraftPayload = {
        timetable_id: ttId,
        academic_year: cleanAy,
        semester: semesterNum,
        semester_type: semesterNum % 2 !== 0 ? 'ODD' : 'EVEN',
        department_id: departmentId, // null: First Year must NOT receive an engineering department ID
        section: cleanSection,
        cycle: data.cycle,
        status: data.status || (data.isFinalized ? 'FINALIZED' : 'DRAFT'),
        placements: (data.placements || []).map((p) => {
          const rawFacId = (p as any).facultyId ?? (p as any).faculty_id;
          const cleanFacId = rawFacId && rawFacId !== 'fac_unassigned' && rawFacId !== 'Unassigned' ? rawFacId : undefined;
          const rawRoomId = (p as any).roomId ?? (p as any).room_id;
          const cleanRoomId = rawRoomId && rawRoomId !== 'room_default' ? rawRoomId : undefined;
          const rawLabId = (p as any).labId ?? (p as any).lab_id;
          const cleanLabId = rawLabId || undefined;
          const rawCoFacs = (p as any).coFacultyIds ?? (p as any).co_faculty_ids;
          return {
            id: p.id || undefined,
            day: p.day,
            start_period: p.startPeriod,
            duration: p.duration || 1,
            subject_id: (p as any).subjectId ?? (p as any).subject_id ?? undefined,
            subject_code: p.subjectCode,
            subject_name: p.subjectName,
            faculty_id: cleanFacId,
            co_faculty_ids: Array.isArray(rawCoFacs) ? rawCoFacs : undefined,
            faculty_name: p.facultyName,
            room: p.room,
            room_id: cleanRoomId,
            lab_id: cleanLabId,
            is_locked: false,
            lock_reason: undefined,
            is_practical: Boolean((p as any).is_practical ?? (p as any).isPractical ?? false),
            is_lab: Boolean((p as any).is_lab ?? (p as any).isLab ?? false),
            batch: (p as any).batch ?? undefined,
          };
        }),
      };

      const saveRes = await aqsApi.saveTimetableDraft(draftPayload);
      if ((saveRes?.slot_count ?? draftPayload.placements.length) === 0) {
        explicitEmptyKeysRef.current.add(key);
      } else {
        explicitEmptyKeysRef.current.delete(key);
      }
      if (isMountedRef.current) {
        setCycleTimetables((prev) => ({
          ...prev,
          [key]: data,
        }));
      }
      invalidateClientCache('/workload-records');
      try {
        const refreshedWl = await aqsApi.getWorkloadRecords(cleanAy);
        if (isMountedRef.current && Array.isArray(refreshedWl)) {
          const pickWl = (facId: string) => {
            const matches = refreshedWl.filter((w: any) => w.faculty_id === facId);
            if (matches.length === 0) return null;
            return (
              matches.find((w: any) => w.academic_year === cleanAy && Number(w.semester) === semesterNum) ||
              matches.find((w: any) => w.academic_year === cleanAy) ||
              matches[0]
            );
          };
          const mapDuties = (wlRec: any): FacultyAdditionalDuty[] => {
            const details = Array.isArray(wlRec?.duty_details) ? wlRec.duty_details : [];
            if (details.length > 0) {
              return details.map((d: any, dIdx: number) => ({
                id: d.id || `duty-${dIdx}`,
                role: d.role_name || d.role || 'Institutional Duty',
                hours: Number(d.duty_hours ?? d.hours ?? 0),
              }));
            }
            const dutyTotal = Number(wlRec?.institutional_duty_workload ?? 0);
            return dutyTotal > 0 ? [{ id: 'duty-summary', role: 'Institutional Duties', hours: dutyTotal }] : [];
          };
          const hydrateList = (list: DepartmentFaculty[]) =>
            list.map((fac) => {
              const wlRec = pickWl(fac.id);
              if (!wlRec) return fac;
              return {
                ...fac,
                normHours: Number(wlRec.max_allowed_hours ?? fac.normHours),
                minHours: Number(wlRec.min_target_hours ?? fac.minHours),
                maxHours: Number(wlRec.max_allowed_hours ?? fac.maxHours),
                theoryHours: Number(wlRec.total_theory_hours ?? 0),
                labHours: Number(wlRec.total_lab_hours ?? 0),
                basicScienceHours: 0,
                hasWorkloadRecord: true,
                additionalDuties: mapDuties(wlRec),
              };
            });
          setBasicScienceFaculty(hydrateList);
          setDepartmentFaculty(hydrateList);
        }
      } catch (wlErr) {
        console.warn('Workload refresh after cycle draft save skipped:', wlErr);
      }
    } finally {
      saveCoordinatorRef.current.endSave(ttId);
      if (isMountedRef.current) {
        setActiveSaveCount((c) => Math.max(0, c - 1));
      }
    }
  };

  const finalizeCycleTimetable = (key: string) => {
    const now = new Date().toLocaleString('en-US', {
      year: 'numeric',
      month: 'short',
      day: '2-digit',
      hour: '2-digit',
      minute: '2-digit',
    });
    setCycleTimetables((prev) => {
      const existing = prev[key];
      if (!existing) return prev;
      return {
        ...prev,
        [key]: {
          ...existing,
          status: 'FINALIZED',
          isFinalized: true,
          finalizedAt: now,
          finalizedBy: 'Dr. Ravindra (Basic Science Coordinator)',
        },
      };
    });
    pushAudit(
      'Basic Science Coordinator',
      'Dr. Ravindra',
      'FINALIZED_CYCLE_TIMETABLE',
      'Basic Science',
      'v1.0-finalized',
      `Finalized timetable allocation for ${key} and made available for verification.`
    );
  };

  const reopenCycleTimetable = (key: string) => {
    setCycleTimetables((prev) => {
      const existing = prev[key];
      if (!existing) return prev;
      return {
        ...prev,
        [key]: {
          ...existing,
          status: 'DRAFT',
          isFinalized: false,
        },
      };
    });
    pushAudit(
      'Basic Science Coordinator',
      'Dr. Ravindra',
      'REOPENED_CYCLE_TIMETABLE',
      'Basic Science',
      'v1.1-draft',
      `Reopened draft allocation for ${key} for revisions.`
    );
  };

  const updateBasicScienceFacultyFinalizedPreferences = (
    id: string,
    finalized: FinalizedPreferenceItem[]
  ) => {
    setBasicScienceFaculty((prev) =>
      prev.map((f) => (f.id === id ? { ...f, finalizedPreferences: finalized } : f))
    );
  };

  // Department Handlers
  const updatePreferenceStatus = (
    prefId: string,
    status: 'Reviewed' | 'Accepted' | 'Rejected',
    remarks?: string
  ) => {
    setFacultyPreferences((prev) =>
      prev.map((pref) =>
        pref.id === prefId ? { ...pref, status, remarks: remarks || pref.remarks } : pref
      )
    );
    const apiStatus = status === 'Accepted' ? 'ACCEPTED' : (status === 'Rejected' ? 'REJECTED' : 'UNDER_REVIEW');
    aqsApi.reviewPreference(prefId, { status: apiStatus, hod_comments: remarks }).catch((err) => {
      console.warn('Could not persist preference status to backend:', err);
    });
  };

  const addSubjectAllocation = (item: Omit<SubjectAllocationItem, 'id'>) => {
    const newItem: SubjectAllocationItem = {
      ...item,
      id: `alloc-${Date.now()}`,
    };
    setSubjectAllocations((prev) => [...prev, newItem]);
    aqsApi.createAllotment({
      academic_year: '2026-2027',
      semester: parseInt(item.semester.replace(/\D/g, '')) || 3,
      department_id: 'dept_aids',
      subject_id: item.courseCode.toLowerCase().startsWith('sub_') ? item.courseCode : `sub_${item.courseCode.toLowerCase()}`,
      faculty_id: 'fac_dept_aids_dr_ananya_rao',
      section: item.section.replace(/Section /i, '').trim(),
      weekly_hours_allocated: item.hoursPerWeek,
      is_practical: item.type === 'Laboratory',
    }).catch((err) => {
      console.warn('Could not persist allotment creation to backend:', err);
    });
  };

  const removeSubjectAllocation = (id: string) => {
    setSubjectAllocations((prev) => prev.filter((a) => a.id !== id));
    if (id && !id.startsWith('alloc-')) {
      aqsApi.deleteAllotment(id).catch((err) => {
        console.warn('Could not persist allotment deletion to backend:', err);
      });
    }
  };

  const addTimetableEntry = (entry: TimetableCellEntry) => {
    // Replace any existing entry on that section, day, period (except locked institutional slots)
    setTimetableEntries((prev) => [
      ...prev.filter(
        (e) =>
          !(e.day === entry.day && e.period === entry.period && e.section === entry.section)
      ),
      entry,
    ]);
  };

  const removeTimetableEntry = (day: string, period: number, section: string) => {
    setTimetableEntries((prev) =>
      prev.filter(
        (e) => !(e.day === day && e.period === period && e.section === section && !e.isLockedSlot)
      )
    );
  };

  const finalizeDepartmentTimetable = (deptCode: string) => {
    setDepartmentManualStatus('FINALIZED');
    setDepartments((prev) =>
      prev.map((d) => (d.code === deptCode ? { ...d, status: 'Finalized' } : d))
    );
    pushAudit(
      'Department Coordinator',
      'Prof. Rajesh Shetty',
      'FINALIZED_DEPARTMENT_TIMETABLE',
      'Department',
      'v1.0-final',
      `${deptCode} Department timetable finalized with zero clashes.`
    );
  };

  const publishDepartmentTimetable = (deptCode: string) => {
    setDepartmentManualStatus('PUBLISHED');
    setDepartments((prev) =>
      prev.map((d) => (d.code === deptCode ? { ...d, status: 'Published' } : d))
    );
    pushAudit(
      'Department Coordinator',
      'Prof. Rajesh Shetty',
      'PUBLISHED_DEPARTMENT_TIMETABLE',
      'Publication',
      'v1.0-official',
      `${deptCode} Timetable published officially for students and faculty.`
    );
  };

  const reopenDepartmentTimetable = (deptCode: string, reason: string) => {
    setDepartmentManualStatus('DRAFT');
    setDepartments((prev) =>
      prev.map((d) => (d.code === deptCode ? { ...d, status: 'In Progress' } : d))
    );
    pushAudit(
      'Department Coordinator',
      'Prof. Rajesh Shetty',
      'REOPENED_DEPARTMENT_TIMETABLE',
      'Department',
      'v1.1-draft',
      reason || 'Department timetable reopened for adjustment.'
    );
  };

  // Department Redesign Faculty Actions
  const addDepartmentFaculty = (fac: Omit<DepartmentFaculty, 'id'>) => {
    const cleanName = fac.name.toLowerCase().replace(/[^a-z0-9]/g, '_').replace(/^_+|_+$/g, '');
    const targetDeptId =
      activeDepartmentId ||
      (fac.department ? `dept_${fac.department.toLowerCase().replace(/[^a-z0-9]/g, '_')}` : 'dept_aids');
    const deptSlug = targetDeptId.replace(/^dept_/, '');
    const newId = `fac_dept_${deptSlug}_${cleanName || Date.now()}`;
    const newFaculty: DepartmentFaculty = {
      ...fac,
      id: newId,
    };
    setDepartmentFaculty((prev) => [newFaculty, ...prev]);

    aqsApi
      .createFaculty({
        id: newId,
        name: fac.name,
        email: fac.email || `${cleanName || 'faculty'}@sode-edu.in`,
        department_id: targetDeptId,
        designation: fac.designation,
        max_weekly_hours: fac.maxHours || 16,
        min_weekly_hours: fac.minHours || 12,
        is_active: fac.accountStatus !== 'Inactive',
      })
      .catch((err) => {
        console.warn('Faculty creation offline / sync warning:', err);
      });
  };

  const updateDepartmentFaculty = (id: string, updates: Partial<DepartmentFaculty>) => {
    setDepartmentFaculty((prev) =>
      prev.map((f) => (f.id === id ? { ...f, ...updates } : f))
    );

    const payload: any = {};
    if (updates.name) payload.name = updates.name;
    if (updates.email) payload.email = updates.email;
    if (updates.designation) payload.designation = updates.designation;
    if (updates.maxHours !== undefined) payload.max_weekly_hours = updates.maxHours;
    if (updates.minHours !== undefined) payload.min_weekly_hours = updates.minHours;
    if (updates.accountStatus !== undefined) payload.is_active = updates.accountStatus === 'Active';

    if (Object.keys(payload).length > 0) {
      aqsApi.updateFaculty(id, payload).catch((err) => {
        console.warn('Faculty update offline / sync warning:', err);
      });
    }
  };

  const deleteDepartmentFaculty = (id: string) => {
    setDepartmentFaculty((prev) => prev.filter((f) => f.id !== id));
    aqsApi.deleteFaculty(id).catch((err) => {
      console.warn('Faculty deletion offline / sync warning:', err);
    });
  };

  const toggleFacultyAccountStatus = (id: string) => {
    let nextStatus: 'Active' | 'Inactive' = 'Active';
    const updateFn = (prev: DepartmentFaculty[]) =>
      prev.map((f) => {
        if (f.id === id) {
          nextStatus = f.accountStatus === 'Active' ? 'Inactive' : 'Active';
          return { ...f, accountStatus: nextStatus };
        }
        return f;
      });

    setDepartmentFaculty(updateFn);
    setBasicScienceFaculty(updateFn);

    aqsApi.updateFaculty(id, { is_active: nextStatus === 'Active' }).catch((err) => {
      console.warn('Faculty account status toggle offline / sync warning:', err);
    });
  };

  const toggleFacultyLoginAccess = async (id: string) => {
    const target = departmentFaculty.find((f) => f.id === id) || basicScienceFaculty.find((f) => f.id === id);
    const nextAccess = target ? !target.hasLoginAccess : true;

    setDepartmentFaculty((prev) =>
      prev.map((f) => (f.id === id ? { ...f, hasLoginAccess: nextAccess } : f))
    );
    setBasicScienceFaculty((prev) =>
      prev.map((f) => (f.id === id ? { ...f, hasLoginAccess: nextAccess } : f))
    );

    try {
      await aqsApi.provisionFacultyLogin(id, nextAccess);
    } catch (err) {
      console.warn('Faculty login access toggle warning:', err);
    }
  };

  const provisionFacultyLogin = async (facultyId: string, enableLogin: boolean = true, password?: string) => {
    const res = await aqsApi.provisionFacultyLogin(facultyId, enableLogin, password);
    if (isMountedRef.current) {
      setDepartmentFaculty((prev) =>
        prev.map((f) => (f.id === facultyId ? { ...f, hasLoginAccess: enableLogin } : f))
      );
      setBasicScienceFaculty((prev) =>
        prev.map((f) => (f.id === facultyId ? { ...f, hasLoginAccess: enableLogin } : f))
      );
    }
    return res;
  };

  const addBasicScienceFaculty = async (fac: Omit<DepartmentFaculty, 'id'>) => {
    const rawDept = fac.department || 'dept_math';
    const deptId = rawDept.startsWith('dept_')
      ? rawDept
      : rawDept.toLowerCase().includes('phys')
      ? 'dept_physics'
      : rawDept.toLowerCase().includes('chem')
      ? 'dept_chemistry'
      : 'dept_math';
    const deptSlug = deptId.replace('dept_', '');
    const cleanName = fac.name.toLowerCase().replace(/[^a-z0-9]/g, '_').replace(/^_+|_+$/g, '');
    const newId = `fac_${deptSlug}_${cleanName || Date.now()}`;
    const newFaculty: DepartmentFaculty = {
      ...fac,
      id: newId,
      department: deptId === 'dept_math' ? 'Mathematics' : (deptId === 'dept_physics' ? 'Physics' : (deptId === 'dept_chemistry' ? 'Chemistry' : deptId)),
    };

    const created = await aqsApi.createFaculty({
      id: newId,
      name: fac.name,
      email: fac.email,
      department_id: deptId,
      designation: fac.designation,
      max_weekly_hours: fac.maxHours || 16,
      min_weekly_hours: fac.minHours || 12,
      is_active: fac.accountStatus !== 'Inactive',
      has_login_access: fac.hasLoginAccess ?? true,
    });

    const savedId = created?.id || newId;
    newFaculty.id = savedId;

    if (fac.hasLoginAccess) {
      try {
        await aqsApi.provisionFacultyLogin(savedId, true);
      } catch (provErr) {
        console.warn('Initial login provisioning error for new faculty:', provErr);
      }
    }

    if (isMountedRef.current) {
      setBasicScienceFaculty((prev) => [newFaculty, ...prev]);
      setDepartmentFaculty((prev) => [newFaculty, ...prev]);
    }
  };

  const updateBasicScienceFaculty = async (id: string, updates: Partial<DepartmentFaculty>) => {
    let targetDeptId: string | undefined = undefined;
    if (updates.department) {
      const rawDept = updates.department;
      targetDeptId = rawDept.startsWith('dept_')
        ? rawDept
        : rawDept.toLowerCase().includes('phys')
        ? 'dept_physics'
        : rawDept.toLowerCase().includes('chem')
        ? 'dept_chemistry'
        : 'dept_math';
    }

    const payload: any = {};
    if (updates.name) payload.name = updates.name;
    if (updates.email) payload.email = updates.email;
    if (targetDeptId) payload.department_id = targetDeptId;
    if (updates.designation) payload.designation = updates.designation;
    if (updates.maxHours !== undefined) payload.max_weekly_hours = updates.maxHours;
    if (updates.minHours !== undefined) payload.min_weekly_hours = updates.minHours;
    if (updates.accountStatus !== undefined) payload.is_active = updates.accountStatus === 'Active';
    if (updates.hasLoginAccess !== undefined) payload.has_login_access = updates.hasLoginAccess;

    if (Object.keys(payload).length > 0) {
      await aqsApi.updateFaculty(id, payload);
    }

    if (updates.hasLoginAccess !== undefined) {
      try {
        await aqsApi.provisionFacultyLogin(id, updates.hasLoginAccess);
      } catch (provErr) {
        console.warn('Login provisioning synchronization warning:', provErr);
      }
    }

    if (isMountedRef.current) {
      const displayDept = targetDeptId
        ? (targetDeptId === 'dept_math' ? 'Mathematics' : (targetDeptId === 'dept_physics' ? 'Physics' : (targetDeptId === 'dept_chemistry' ? 'Chemistry' : targetDeptId)))
        : updates.department;

      setBasicScienceFaculty((prev) =>
        prev.map((f) => (f.id === id ? { ...f, ...updates, ...(displayDept ? { department: displayDept } : {}) } : f))
      );
      setDepartmentFaculty((prev) =>
        prev.map((f) => (f.id === id ? { ...f, ...updates, ...(displayDept ? { department: displayDept } : {}) } : f))
      );
    }
  };

  const deleteBasicScienceFaculty = async (id: string) => {
    await aqsApi.deleteFaculty(id);
    if (isMountedRef.current) {
      setBasicScienceFaculty((prev) => prev.filter((f) => f.id !== id));
      setDepartmentFaculty((prev) => prev.filter((f) => f.id !== id));
    }
  };

  const updateDepartmentFacultyFinalizedPreferences = (id: string, finalized: FinalizedPreferenceItem[]) => {
    setDepartmentFaculty((prev) =>
      prev.map((f) => (f.id === id ? { ...f, finalizedPreferences: finalized } : f))
    );
  };

  const addDeptSubject = async (
    sub: Omit<DeptSubjectItem, 'id'>,
    scope?: { academicYear?: string; section?: string }
  ): Promise<void> => {
    assertBackendConnectedForMutation();
    if (!activeDepartmentId) {
      throw new Error('Active coordinator department is not resolved. Cannot add department subject.');
    }
    const semNumber = parseInt(sub.semNumber?.replace(/\D/g, '') || '3', 10);
    const newId = `sub_${sub.courseCode ? sub.courseCode.toLowerCase().replace(/[^a-z0-9]/g, '_') : `dsub_${Date.now()}`}`;
    const isLab = sub.type?.toLowerCase().includes('lab') || false;

    const created = await aqsApi.createSubject({
      id: newId,
      code: sub.courseCode,
      course_name: sub.courseTitle,
      title: sub.courseTitle,
      department_id: activeDepartmentId,
      semester: semNumber,
      credits: typeof sub.credits === 'number' ? sub.credits : parseInt(String(sub.credits || '3'), 10) || 3,
      l_t_p: sub.ltp || '3:0:0',
      course_type: sub.type || 'Theory',
      weekly_hours: sub.hoursPerWeek || 3,
      is_lab: isLab,
    });

    const savedId = created?.id || newId;
    if (sub.assignedFaculty) {
      await upsertAllocationRecord({
        subjectId: savedId,
        subjectCode: sub.courseCode,
        subjectName: sub.courseTitle,
        facultyNameOrId: sub.assignedFaculty,
        academicYear: scope?.academicYear,
        studentYear: sub.studentYear,
        semesterNum: semNumber,
        departmentId: activeDepartmentId,
        section: scope?.section || 'Section A',
        weeklyHours: sub.hoursPerWeek || 3,
        isPractical: isLab,
        role: 'coordinator',
      });
    }

    if (isMountedRef.current) {
      const newSub: DeptSubjectItem = {
        ...sub,
        assignedFaculty: '',
        id: savedId,
      };
      setDeptSubjects((prev) => [newSub, ...prev]);
    }
  };

  const updateDeptSubject = async (
    id: string,
    updates: Partial<DeptSubjectItem>,
    scope?: { academicYear?: string; section?: string }
  ): Promise<void> => {
    assertBackendConnectedForMutation();
    if (!activeDepartmentId) {
      throw new Error('Active coordinator department is not resolved. Cannot update department subject.');
    }
    const existingSub = deptSubjects.find((s) => s.id === id);
    const merged = { ...existingSub, ...updates } as DeptSubjectItem;
    const semNumber = parseInt(merged.semNumber?.replace(/\D/g, '') || '3', 10) || resolveSemesterNumber(merged.studentYear, merged.semester, 3);
    const isLab = merged.type?.toLowerCase().includes('lab') || false;

    const payload: any = {};
    if (updates.courseTitle) {
      payload.course_name = updates.courseTitle;
      payload.title = updates.courseTitle;
    }
    if (updates.courseCode !== undefined) payload.code = updates.courseCode || null;
    if (updates.credits !== undefined) {
      payload.credits = typeof updates.credits === 'number' ? updates.credits : parseInt(String(updates.credits || '3'), 10);
    }
    if (updates.ltp) payload.l_t_p = updates.ltp;
    if (updates.hoursPerWeek !== undefined) payload.weekly_hours = updates.hoursPerWeek;
    if (updates.type) payload.course_type = updates.type;

    if (Object.keys(payload).length > 0) {
      await aqsApi.updateSubject(id, payload);
    }

    if (updates.assignedFaculty) {
      await upsertAllocationRecord({
        subjectId: id,
        subjectCode: merged.courseCode,
        subjectName: merged.courseTitle,
        facultyNameOrId: updates.assignedFaculty,
        academicYear: scope?.academicYear,
        studentYear: merged.studentYear,
        semesterNum: semNumber,
        departmentId: activeDepartmentId,
        section: scope?.section || 'Section A',
        weeklyHours: merged.hoursPerWeek || 3,
        isPractical: isLab,
        role: 'coordinator',
      });
    }

    if (isMountedRef.current) {
      const { assignedFaculty: _ignoredAssignedFaculty, ...masterUpdates } = updates;
      setDeptSubjects((prev) =>
        prev.map((s) => (s.id === id ? { ...s, ...masterUpdates } : s))
      );
    }
  };

  const deleteDeptSubject = async (id: string): Promise<void> => {
    assertBackendConnectedForMutation();
    await aqsApi.deleteSubject(id);
    if (isMountedRef.current) {
      setDeptSubjects((prev) => prev.filter((s) => s.id !== id));
    }
  };

  const updateDeptSubjectAllocation = async (
    id: string,
    assignedFaculty: string,
    matchType?: DeptSubjectItem['preferenceMatch'],
    scope?: { academicYear?: string; semester?: string; studentYear?: string; section?: string; semesterNumber?: number }
  ): Promise<void> => {
    assertBackendConnectedForMutation();
    if (!activeDepartmentId) {
      throw new Error('Active coordinator department is not resolved. Cannot update subject allocation.');
    }
    const sub = deptSubjects.find((s) => s.id === id);
    if (!sub) {
      throw new Error(`Subject "${id}" not found.`);
    }

    const semNumber = scope?.semesterNumber || parseInt(sub.semNumber?.replace(/\D/g, '') || '', 10) || resolveSemesterNumber(scope?.studentYear || sub.studentYear, scope?.semester || sub.semester, 3);
    const isLab = sub.type?.toLowerCase().includes('lab') || false;
    const cleanAy = (scope?.academicYear || '2026-2027').replace('–', '-').trim();
    const cleanSec = (scope?.section || 'Section A').replace(/Section\s*/i, '').trim().toUpperCase();

    const existingAlloc = subjectAllocations.find(
      (a) =>
        (a.subjectId === sub.id || (sub.courseCode && a.courseCode === sub.courseCode)) &&
        (!scope?.academicYear || a.academicYear?.replace('–', '-') === cleanAy) &&
        (!scope?.section || a.section.replace(/Section\s*/i, '').trim().toUpperCase() === cleanSec) &&
        (a.semesterNum === semNumber || a.semester === (scope?.semester || sub.semester))
    );

    if (assignedFaculty && assignedFaculty.trim() && assignedFaculty !== 'Unassigned') {
      await upsertAllocationRecord({
        subjectId: sub.id,
        subjectCode: sub.courseCode,
        subjectName: sub.courseTitle,
        facultyNameOrId: assignedFaculty,
        academicYear: scope?.academicYear,
        studentYear: scope?.studentYear || sub.studentYear,
        semesterNum: semNumber,
        departmentId: activeDepartmentId,
        section: scope?.section || 'Section A',
        weeklyHours: sub.hoursPerWeek || 3,
        isPractical: isLab,
        role: 'coordinator',
      });
    } else {
      // Deallocate: Remove allotment from Firestore and local subjectAllocations, returning to tray
      if (existingAlloc?.id && !existingAlloc.id.startsWith('alloc-')) {
        try {
          await aqsApi.deleteAllotment(existingAlloc.id, 'coordinator');
        } catch (err) {
          console.warn('Could not persist allotment deletion to backend:', err);
        }
      }
      if (isMountedRef.current) {
        setSubjectAllocations((prev) =>
          prev.filter((a) => a.id !== existingAlloc?.id && !(a.subjectId === sub.id && a.section.replace(/Section\s*/i, '').trim().toUpperCase() === cleanSec))
        );
      }
    }

    if (isMountedRef.current) {
      setDeptSubjects((prev) =>
        prev.map((s) => (s.id === id ? { ...s, assignedFaculty: assignedFaculty === 'Unassigned' ? '' : assignedFaculty, preferenceMatch: matchType } : s))
      );
    }
  };

  const autoAllocateDeptSubjects = async (
    academicYear: string,
    semester: string,
    studentYear: string,
    section: string = 'Section A'
  ): Promise<void> => {
    assertBackendConnectedForMutation();
    if (!activeDepartmentId) {
      throw new Error('Active coordinator department is not resolved. Cannot auto-allocate subjects.');
    }
    const targetSubjects = deptSubjects.filter(
      (sub) => sub.studentYear === studentYear && sub.semester === semester
    );

    const updatesMap = new Map<string, { assignedFaculty: string; matchType: DeptSubjectItem['preferenceMatch'] }>();
    for (const sub of targetSubjects) {
      let candidate = departmentFaculty.find(
        (f) =>
          f.accountStatus === 'Active' &&
          f.eligibleYears.includes(studentYear) &&
          f.preferences.some((p) => p.priority === 1 && p.subjectCode === sub.courseCode)
      );
      let matchType: DeptSubjectItem['preferenceMatch'] = 'Priority 1';

      if (!candidate) {
        candidate = departmentFaculty.find(
          (f) =>
            f.accountStatus === 'Active' &&
            f.eligibleYears.includes(studentYear) &&
            f.preferences.some((p) => p.priority === 2 && p.subjectCode === sub.courseCode)
        );
        matchType = 'Priority 2';
      }

      if (!candidate) {
        candidate = departmentFaculty.find(
          (f) =>
            f.accountStatus === 'Active' &&
            f.eligibleYears.includes(studentYear) &&
            f.preferences.some((p) => p.priority === 3 && p.subjectCode === sub.courseCode)
        );
        matchType = 'Priority 3';
      }

      if (!candidate) {
        candidate = departmentFaculty.find(
          (f) => f.accountStatus === 'Active' && f.eligibleYears.includes(studentYear)
        );
        matchType = 'Administrative Allocation';
      }

      if (candidate) {
        const semNumber = parseInt(sub.semNumber?.replace(/\D/g, '') || '', 10) || resolveSemesterNumber(studentYear, semester, 3);
        const isLab = sub.type?.toLowerCase().includes('lab') || false;
        await upsertAllocationRecord({
          subjectId: sub.id,
          subjectCode: sub.courseCode,
          subjectName: sub.courseTitle,
          facultyNameOrId: candidate.name,
          academicYear,
          studentYear,
          semesterNum: semNumber,
          departmentId: activeDepartmentId,
          section,
          weeklyHours: sub.hoursPerWeek || 3,
          isPractical: isLab,
          role: 'coordinator',
        });
        updatesMap.set(sub.id, { assignedFaculty: candidate.name, matchType });
      }
    }

    if (isMountedRef.current && updatesMap.size > 0) {
      setDeptSubjects((prev) =>
        prev.map((sub) => {
          const upd = updatesMap.get(sub.id);
          return upd ? { ...sub, preferenceMatch: upd.matchType } : sub;
        })
      );
    }
  };

  const saveDeptSectionTimetable = async (key: string, data: DeptSectionTimetable): Promise<void> => {
    const { ttId, semesterNum, departmentId, cleanAy, cleanSection } = buildDeptTimetableId({
      academicYear: data.academicYear,
      studentYear: data.studentYear,
      semester: data.semester,
      department: data.department || 'AIDS',
      section: data.section,
    });

    saveCoordinatorRef.current.assertCanSave({
      syncStatus,
      isBackendConnected,
      isUsingFallbackData,
      timetableId: ttId,
      scopeKey: key,
      academicYear: cleanAy,
      semester: semesterNum,
      section: cleanSection,
    });

    saveCoordinatorRef.current.beginSave(ttId);
    setActiveSaveCount((c) => c + 1);
    try {
      const draftPayload: TimetableDraftPayload = {
        timetable_id: ttId,
        academic_year: cleanAy,
        semester: semesterNum,
        semester_type: semesterNum % 2 !== 0 ? 'ODD' : 'EVEN',
        department_id: departmentId,
        section: cleanSection,
        status: data.isPublished ? 'PUBLISHED' : 'DRAFT',
        placements: (data.placements || []).map((p) => {
          const rawFacId = (p as any).facultyId ?? (p as any).faculty_id;
          const cleanFacId = rawFacId && rawFacId !== 'fac_unassigned' && rawFacId !== 'Unassigned' ? rawFacId : undefined;
          const rawRoomId = (p as any).roomId ?? (p as any).room_id;
          const cleanRoomId = rawRoomId && rawRoomId !== 'room_default' ? rawRoomId : undefined;
          const rawLabId = (p as any).labId ?? (p as any).lab_id;
          const cleanLabId = rawLabId || undefined;
          const rawCoFacs = (p as any).coFacultyIds ?? (p as any).co_faculty_ids;
          return {
            id: p.id || undefined,
            day: p.day,
            start_period: p.startPeriod,
            duration: p.duration || 1,
            subject_id: (p as any).subjectId ?? (p as any).subject_id ?? undefined,
            subject_code: p.subjectCode,
            subject_name: p.subjectTitle,
            faculty_id: cleanFacId,
            co_faculty_ids: Array.isArray(rawCoFacs) ? rawCoFacs : undefined,
            faculty_name: p.facultyName,
            room: p.room,
            room_id: cleanRoomId,
            lab_id: cleanLabId,
            is_locked: false,
            lock_reason: undefined,
            is_practical: Boolean((p as any).is_practical ?? (p as any).isPractical ?? false),
            is_lab: Boolean((p as any).is_lab ?? (p as any).isLab ?? false),
            batch: (p as any).batch ?? undefined,
          };
        }),
      };

      const saveRes = await aqsApi.saveTimetableDraft(draftPayload);
      if ((saveRes?.slot_count ?? draftPayload.placements.length) === 0) {
        explicitEmptyKeysRef.current.add(key);
      } else {
        explicitEmptyKeysRef.current.delete(key);
      }
      if (isMountedRef.current) {
        setDeptTimetables((prev) => ({
          ...prev,
          [key]: data,
        }));
      }
      invalidateClientCache('/workload-records');
      try {
        const refreshedWl = await aqsApi.getWorkloadRecords(cleanAy);
        if (isMountedRef.current && Array.isArray(refreshedWl)) {
          const pickWl = (facId: string) => {
            const matches = refreshedWl.filter((w: any) => w.faculty_id === facId);
            if (matches.length === 0) return null;
            return (
              matches.find((w: any) => w.academic_year === cleanAy && Number(w.semester) === semesterNum) ||
              matches.find((w: any) => w.academic_year === cleanAy) ||
              matches[0]
            );
          };
          const mapDuties = (wlRec: any): FacultyAdditionalDuty[] => {
            const details = Array.isArray(wlRec?.duty_details) ? wlRec.duty_details : [];
            if (details.length > 0) {
              return details.map((d: any, dIdx: number) => ({
                id: d.id || `duty-${dIdx}`,
                role: d.role_name || d.role || 'Institutional Duty',
                hours: Number(d.duty_hours ?? d.hours ?? 0),
              }));
            }
            const dutyTotal = Number(wlRec?.institutional_duty_workload ?? 0);
            return dutyTotal > 0 ? [{ id: 'duty-summary', role: 'Institutional Duties', hours: dutyTotal }] : [];
          };
          const hydrateList = (list: DepartmentFaculty[]) =>
            list.map((fac) => {
              const wlRec = pickWl(fac.id);
              if (!wlRec) return fac;
              return {
                ...fac,
                normHours: Number(wlRec.max_allowed_hours ?? fac.normHours),
                minHours: Number(wlRec.min_target_hours ?? fac.minHours),
                maxHours: Number(wlRec.max_allowed_hours ?? fac.maxHours),
                theoryHours: Number(wlRec.total_theory_hours ?? 0),
                labHours: Number(wlRec.total_lab_hours ?? 0),
                basicScienceHours: 0,
                hasWorkloadRecord: true,
                additionalDuties: mapDuties(wlRec),
              };
            });
          setDepartmentFaculty(hydrateList);
          setBasicScienceFaculty(hydrateList);
        }
      } catch (wlErr) {
        console.warn('Workload refresh after department draft save skipped:', wlErr);
      }
    } finally {
      saveCoordinatorRef.current.endSave(ttId);
      if (isMountedRef.current) {
        setActiveSaveCount((c) => Math.max(0, c - 1));
      }
    }
  };

  const publishDeptSectionTimetable = (key: string) => {
    const now = new Date().toLocaleString('en-US', {
      year: 'numeric',
      month: 'short',
      day: '2-digit',
      hour: '2-digit',
      minute: '2-digit',
    });
    let targetTtId = '';
    setDeptTimetables((prev) => {
      const existing = prev[key];
      if (!existing) return prev;
      const updated = {
        ...existing,
        isDraft: false,
        isPublished: true,
        publishedAt: now,
        lastSaved: now,
      };

      // Persist published status
      const semNum = updated.semester.toLowerCase().includes('odd') ? 3 : 4;
      const cleanSec = updated.section.replace(/Section\s*/i, '').trim();
      const deptCode = (updated.department || activeDepartmentCode || 'AIDS').toLowerCase();
      targetTtId = `tt_${updated.academicYear.replace('–', '_')}_${deptCode}_sem${semNum}_sec${cleanSec.toLowerCase()}`;

      return {
        ...prev,
        [key]: updated,
      };
    });

    if (targetTtId) {
      aqsApi.publishTimetable(targetTtId).catch((err) => {
        console.warn('Could not persist timetable publication to backend:', err);
      });
    }
    pushAudit(
      'Department Coordinator',
      'Prof. Rajesh Shetty',
      'PUBLISHED_SECTION_TIMETABLE',
      'Department',
      'v1.0-official',
      `Published official section schedule for ${key}. Verified 0 clashes.`
    );
  };

  const unpublishDeptSectionTimetable = (key: string) => {
    let targetTtId = '';
    setDeptTimetables((prev) => {
      const existing = prev[key];
      if (!existing) return prev;
      const semNum = existing.semester.toLowerCase().includes('odd') ? 3 : 4;
      const cleanSec = existing.section.replace(/Section\s*/i, '').trim();
      const deptCode = (existing.department || activeDepartmentCode || 'AIDS').toLowerCase();
      targetTtId = `tt_${existing.academicYear.replace('–', '_')}_${deptCode}_sem${semNum}_sec${cleanSec.toLowerCase()}`;
      return {
        ...prev,
        [key]: {
          ...existing,
          isPublished: false,
          isDraft: true,
        },
      };
    });

    if (targetTtId) {
      aqsApi.updateTimetable(targetTtId, { status: 'DRAFT' }).catch((err) => {
        console.warn('Could not persist timetable unpublication to backend:', err);
      });
    }
  };

  // Faculty Module Actions
  const applyFacultyLeave = (leave: Omit<FacultyLeaveApplication, 'id' | 'status' | 'appliedDate'>) => {
    const newLeave: FacultyLeaveApplication = {
      ...leave,
      id: `leave-fac-${Date.now()}`,
      status: 'Pending',
      appliedDate: new Date().toISOString().split('T')[0],
      approverRemarks: 'Application submitted. Under review by Coordinator & HOD.',
    };
    setFacultyLeaves((prev) => [newLeave, ...prev]);
    pushAudit(
      'Faculty',
      leave.facultyName,
      'APPLIED_LEAVE_REQUEST',
      'Department',
      'v1.0',
      `Applied for ${leave.leaveType} from ${leave.fromDate} to ${leave.toDate} (${leave.daysCount} day(s)).`
    );
  };

  const cancelFacultyLeave = (id: string) => {
    setFacultyLeaves((prev) =>
      prev.map((l) => (l.id === id ? { ...l, status: 'Cancelled' as const } : l))
    );
  };

  const submitFacultyPreferences = (facultyId: string, prefs: FacultyPreferenceItem[]) => {
    setDepartmentFaculty((prev) =>
      prev.map((f) => (f.id === facultyId ? { ...f, preferences: prefs } : f))
    );
  };

  // HOD Module Actions
  const approveSectionTimetable = (sectionKey: string, remarks?: string) => {
    const now = new Date().toLocaleString('en-US', {
      year: 'numeric',
      month: 'short',
      day: '2-digit',
      hour: '2-digit',
      minute: '2-digit',
    });
    setSectionProgressList((prev) =>
      prev.map((item) =>
        item.id === sectionKey || item.section === sectionKey || `${item.year}_${item.section}` === sectionKey
          ? {
              ...item,
              hodReviewStatus: 'Approved' as const,
              overallStatus: 'Approved' as const,
              hodRemarks: remarks || 'Approved by HOD. Ready for final verification and official publication.',
            }
          : item
      )
    );
    setDeptTimetables((prev) => {
      const matchedKey = Object.keys(prev).find((k) => k === sectionKey || k.includes(sectionKey));
      if (!matchedKey) return prev;
      return {
        ...prev,
        [matchedKey]: {
          ...prev[matchedKey],
          lastSaved: now,
        },
      };
    });
    pushAudit(
      'HOD',
      'Dr. Vasudeva',
      'APPROVED_SECTION_TIMETABLE',
      'Department',
      'v1.0-approved',
      remarks ? `Approved timetable for ${sectionKey}. Remarks: ${remarks}` : `Approved timetable for ${sectionKey} without remarks.`
    );
  };

  const returnSectionTimetableForCorrection = (sectionKey: string, reason: string) => {
    setSectionProgressList((prev) =>
      prev.map((item) =>
        item.id === sectionKey || item.section === sectionKey || `${item.year}_${item.section}` === sectionKey
          ? {
              ...item,
              hodReviewStatus: 'Returned for Correction' as const,
              overallStatus: 'Returned for Correction' as const,
              hodRemarks: reason,
            }
          : item
      )
    );
    setDeptTimetables((prev) => {
      const matchedKey = Object.keys(prev).find((k) => k === sectionKey || k.includes(sectionKey));
      if (!matchedKey) return prev;
      return {
        ...prev,
        [matchedKey]: {
          ...prev[matchedKey],
          isDraft: true,
          isPublished: false,
        },
      };
    });
    pushAudit(
      'HOD',
      'Dr. Vasudeva',
      'RETURNED_SECTION_TIMETABLE',
      'Department',
      'v1.1-revision',
      `Returned ${sectionKey} for correction. Reason: ${reason}`
    );
  };

  const updateFacultyDuties = (facultyId: string, duties: FacultyAdditionalDuty[]) => {
    setDepartmentFaculty((prev) =>
      prev.map((f) => {
        if (f.id !== facultyId) return f;
        return {
          ...f,
          additionalDuties: duties,
        };
      })
    );
    pushAudit(
      'HOD',
      'Dr. Vasudeva',
      'UPDATED_FACULTY_DUTIES',
      'Department',
      'v1.0',
      `Updated institutional & departmental duties for faculty ID ${facultyId}.`
    );
  };

  const updateInstitutionalConfig = (updates: Partial<InstitutionalAcademicConfig>) => {
    setInstitutionalConfig((prev) => ({ ...prev, ...updates }));
    pushAudit(
      'Principal',
      'Dr. Thirumaleshwara Bhat',
      'UPDATED_INSTITUTIONAL_CONFIG',
      'Institutional',
      'v1.0',
      'Updated institutional academic calendar and structure settings.'
    );
  };

  const updateDepartmentLeadership = (deptId: string, updates: { hod?: string; coordinator?: string }) => {
    setDepartments((prev) =>
      prev.map((d) => (d.id === deptId ? { ...d, ...updates } : d))
    );
    pushAudit(
      'Principal',
      'Dr. Thirumaleshwara Bhat',
      'UPDATED_DEPARTMENT_LEADERSHIP',
      'Institutional',
      'v1.0',
      `Updated department leadership for ${deptId}: ${updates.hod ? 'HOD: ' + updates.hod + '; ' : ''}${updates.coordinator ? 'Coordinator: ' + updates.coordinator : ''}`
    );
  };

  return (
    <WorkflowContext.Provider
      value={{
        institutionalConfig,
        updateInstitutionalConfig,
        updateDepartmentLeadership,

        deanStatus,
        deanVersion,
        deanFinalizedTimestamp,
        deanFinalizedBy,
        institutionalSlots,
        addInstitutionalSlot,
        updateInstitutionalSlot,
        removeInstitutionalSlot,
        finalizeInstitutionalSchedule,
        reopenDeanSchedule,

        deanSubjects,
        addDeanSubject,
        updateDeanSubject,
        deleteDeanSubject,

        deanTimetables,
        saveDeanSectionTimetable,

        basicScienceStatus,
        basicScienceVersion,
        basicScienceFinalizedTimestamp,
        firstYearSections,
        updateFirstYearSection,
        finalizeBasicScienceSchedule,
        reopenBasicScienceSchedule,

        physicsSubjects,
        chemistrySubjects,
        addBasicScienceSubject,
        updateBasicScienceSubject,
        deleteBasicScienceSubject,

        physicsSoftConstraints,
        setPhysicsSoftConstraints,
        chemistrySoftConstraints,
        setChemistrySoftConstraints,

        physicsSections,
        chemistrySections,
        addCycleSection,
        removeCycleSection,

        cycleTimetables,
        saveCycleTimetable,
        finalizeCycleTimetable,
        reopenCycleTimetable,
        basicScienceFaculty,
        addBasicScienceFaculty,
        updateBasicScienceFaculty,
        deleteBasicScienceFaculty,
        provisionFacultyLogin,
        updateBasicScienceFacultyFinalizedPreferences,

        departmentStatus,
        departments,
        facultyWorkload,
        facultyPreferences,
        updatePreferenceStatus,
        subjectAllocations,
        addSubjectAllocation,
        removeSubjectAllocation,
        timetableEntries,
        addTimetableEntry,
        removeTimetableEntry,
        finalizeDepartmentTimetable,
        publishDepartmentTimetable,
        reopenDepartmentTimetable,

        departmentFaculty,
        crossDepartmentFaculty,
        addDepartmentFaculty,
        updateDepartmentFaculty,
        deleteDepartmentFaculty,
        toggleFacultyAccountStatus,
        toggleFacultyLoginAccess,
        updateDepartmentFacultyFinalizedPreferences,

        activeDepartmentId,
        activeDepartmentCode,
        activeDepartmentName,

        deptSubjects,
        addDeptSubject,
        updateDeptSubject,
        deleteDeptSubject,
        updateDeptSubjectAllocation,
        autoAllocateDeptSubjects,

        deptTimetables,
        saveDeptSectionTimetable,
        publishDeptSectionTimetable,
        unpublishDeptSectionTimetable,

        facultyLeaves,
        applyFacultyLeave,
        cancelFacultyLeave,
        submitFacultyPreferences,

        // HOD Module State
        sectionProgressList,
        approveSectionTimetable,
        returnSectionTimetableForCorrection,
        updateFacultyDuties,

        requiresRevalidation,
        auditLogs,

        syncStatus,
        isBackendLoading: syncStatus === 'loading',
        isSavingDraft: activeSaveCount > 0,
        isBackendConnected,
        backendSyncError,
        isUsingFallbackData,
        refreshBackendData: syncBackendData,
        fixedClassrooms,
        labs,
        rooms,
        sections,
        liveTimetables,
        liveTimetableSlots,
      }}
    >
      {children}
    </WorkflowContext.Provider>
  );
};

export const useWorkflow = () => {
  const context = useContext(WorkflowContext);
  if (!context) {
    throw new Error('useWorkflow must be used within a WorkflowProvider');
  }
  return context;
};
