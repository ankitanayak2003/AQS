import React, { useCallback, useEffect, useMemo, useRef, useState } from 'react';
import {
  AlertTriangle,
  Building2,
  CalendarCheck,
  CheckCircle2,
  ClipboardCheck,
  RefreshCw,
  Search,
  ShieldAlert,
  Users,
} from 'lucide-react';
import {
  aqsApi,
  type DeanVerificationFacilityUtilization,
  type DeanVerificationFacultySchedule,
  type DeanVerificationSlot,
  type DeanVerificationSnapshot,
  type DeanVerificationTimetable,
} from '../../services/api';
import { DownloadPdfButton } from '../common/DownloadPdfButton';
import { TimetableDocumentHeader } from '../common/TimetableDocumentHeader';
import { getTimetablePdfFilename } from '../../utils/timetablePdfExport';
import {
  filterFacilityUtilization,
  filterFacultySchedules,
  filterFinalizedTimetables,
  getContiguousColSpan,
  getSlotsAtDayPeriod,
  VTU_DAYS,
  VTU_PERIODS,
} from '../../utils/deanVerificationHelpers';

type VerificationTab = 'class-wise' | 'faculty-wise' | 'facility-utilization' | 'verification-report';

function formatTimestamp(iso?: string | null): string {
  if (!iso) return 'Not recorded';
  const parsed = new Date(iso);
  if (Number.isNaN(parsed.getTime())) return iso;
  return parsed.toLocaleString('en-IN', {
    dateStyle: 'medium',
    timeStyle: 'short',
  });
}

function getStudentYearLabel(semester?: number | null): string {
  if (!semester) return 'Institutional';
  if (semester <= 2) return 'First Year';
  if (semester <= 4) return 'Second Year';
  if (semester <= 6) return 'Third Year';
  return 'Final Year';
}

export const FinalTimetableVerification: React.FC = () => {
  const [snapshot, setSnapshot] = useState<DeanVerificationSnapshot | null>(null);
  const [loading, setLoading] = useState<boolean>(true);
  const [error, setError] = useState<string | null>(null);
  const [activeTab, setActiveTab] = useState<VerificationTab>('class-wise');

  // Class-wise filters
  const [academicYearFilter, setAcademicYearFilter] = useState<string>('');
  const [semesterFilter, setSemesterFilter] = useState<string>('');
  const [departmentFilter, setDepartmentFilter] = useState<string>('');
  const [sectionFilter, setSectionFilter] = useState<string>('');
  const [selectedTimetableId, setSelectedTimetableId] = useState<string>('');

  // Faculty-wise state
  const [facultyDeptFilter, setFacultyDeptFilter] = useState<string>('');
  const [facultySearch, setFacultySearch] = useState<string>('');
  const [selectedFacultyId, setSelectedFacultyId] = useState<string>('');

  // Facility utilization state
  const [facilityTypeFilter, setFacilityTypeFilter] = useState<string>('');
  const [facilityDeptFilter, setFacilityDeptFilter] = useState<string>('');
  const [facilitySearch, setFacilitySearch] = useState<string>('');
  const [selectedFacilityId, setSelectedFacilityId] = useState<string>('');

  // Verification Report filter
  const [reportFilter, setReportFilter] = useState<'all' | 'conflicts' | 'consistency'>('all');

  const classPrintRef = useRef<HTMLDivElement>(null);
  const facultyPrintRef = useRef<HTMLDivElement>(null);
  const reportPrintRef = useRef<HTMLDivElement>(null);

  const loadSnapshot = useCallback(async () => {
    setLoading(true);
    setError(null);
    try {
      const data = await aqsApi.getDeanVerificationSnapshot();
      setSnapshot(data);
    } catch (err: any) {
      setError(err?.message || 'Failed to load finalized institutional timetable verification data.');
    } finally {
      setLoading(false);
    }
  }, []);

  useEffect(() => {
    loadSnapshot();
  }, [loadSnapshot]);

  // Filtered finalized timetables
  const filteredTimetables = useMemo(() => {
    if (!snapshot) return [];
    return filterFinalizedTimetables(snapshot.timetables, {
      academicYear: academicYearFilter,
      semester: semesterFilter,
      departmentId: departmentFilter,
      section: sectionFilter,
    });
  }, [snapshot, academicYearFilter, semesterFilter, departmentFilter, sectionFilter]);

  useEffect(() => {
    if (filteredTimetables.length === 0) {
      setSelectedTimetableId('');
      return;
    }
    if (!filteredTimetables.some((t) => t.id === selectedTimetableId)) {
      setSelectedTimetableId(filteredTimetables[0].id);
    }
  }, [filteredTimetables, selectedTimetableId]);

  const activeTimetable: DeanVerificationTimetable | null = useMemo(() => {
    return filteredTimetables.find((t) => t.id === selectedTimetableId) || filteredTimetables[0] || null;
  }, [filteredTimetables, selectedTimetableId]);

  // Faculty list & selection
  const facultyDepartments = useMemo(() => {
    if (!snapshot) return [];
    const map = new Map<string, string>();
    snapshot.faculty_schedules.forEach((f) => {
      if (f.department_id) {
        map.set(f.department_id, f.department_name || f.department_id);
      }
    });
    return Array.from(map.entries())
      .map(([id, name]) => ({ id, name }))
      .sort((a, b) => a.name.localeCompare(b.name));
  }, [snapshot]);

  const filteredFacultyList = useMemo(() => {
    if (!snapshot) return [];
    return filterFacultySchedules(snapshot.faculty_schedules, facultyDeptFilter, facultySearch);
  }, [snapshot, facultyDeptFilter, facultySearch]);

  useEffect(() => {
    if (filteredFacultyList.length === 0) {
      setSelectedFacultyId('');
      return;
    }
    if (!filteredFacultyList.some((f) => f.faculty_id === selectedFacultyId)) {
      setSelectedFacultyId(filteredFacultyList[0].faculty_id);
    }
  }, [filteredFacultyList, selectedFacultyId]);

  const activeFaculty: DeanVerificationFacultySchedule | null = useMemo(() => {
    return (
      filteredFacultyList.find((f) => f.faculty_id === selectedFacultyId) ||
      filteredFacultyList[0] ||
      null
    );
  }, [filteredFacultyList, selectedFacultyId]);

  // Facility utilization list & selection
  const facilityDepartments = useMemo(() => {
    if (!snapshot) return [];
    const map = new Map<string, string>();
    snapshot.facility_utilization.forEach((r) => {
      if (r.department_id) {
        map.set(r.department_id, r.department_name || r.department_id);
      }
    });
    return Array.from(map.entries())
      .map(([id, name]) => ({ id, name }))
      .sort((a, b) => a.name.localeCompare(b.name));
  }, [snapshot]);

  const filteredFacilities = useMemo(() => {
    if (!snapshot) return [];
    return filterFacilityUtilization(
      snapshot.facility_utilization,
      facilityTypeFilter,
      facilityDeptFilter,
      facilitySearch
    );
  }, [snapshot, facilityTypeFilter, facilityDeptFilter, facilitySearch]);

  useEffect(() => {
    if (filteredFacilities.length === 0) {
      setSelectedFacilityId('');
      return;
    }
    if (!filteredFacilities.some((r) => r.facility_id === selectedFacilityId)) {
      setSelectedFacilityId(filteredFacilities[0].facility_id);
    }
  }, [filteredFacilities, selectedFacilityId]);

  const activeFacility: DeanVerificationFacilityUtilization | null = useMemo(() => {
    return (
      filteredFacilities.find((r) => r.facility_id === selectedFacilityId) ||
      filteredFacilities[0] ||
      null
    );
  }, [filteredFacilities, selectedFacilityId]);

  if (loading && !snapshot) {
    return (
      <div className="p-8 bg-surface rounded-card border border-border-beige shadow-crisp text-center space-y-2">
        <RefreshCw className="w-6 h-6 text-primary animate-spin mx-auto" />
        <p className="text-sm font-medium text-ink">
          Loading finalized institutional timetables and running verification checks...
        </p>
      </div>
    );
  }

  if (error && !snapshot) {
    return (
      <div className="p-6 bg-surface rounded-card border border-error/40 shadow-crisp space-y-3">
        <div className="flex items-center gap-2 text-error font-semibold text-sm">
          <ShieldAlert className="w-5 h-5" />
          <span>Unable to Load Final Timetable Verification</span>
        </div>
        <p className="text-xs text-ink-muted">{error}</p>
        <button
          type="button"
          onClick={loadSnapshot}
          className="inline-flex items-center gap-1.5 px-3 py-1.5 rounded bg-primary text-white text-xs font-semibold hover:bg-primary-dark"
        >
          <RefreshCw className="w-3.5 h-3.5" />
          Retry
        </button>
      </div>
    );
  }

  const summary = snapshot?.summary;
  const filters = snapshot?.filters;
  const report = snapshot?.verification_report;

  return (
    <div className="space-y-4 text-ink">
      {/* Top Header & Read-Only Scope Banner (hidden when printing) */}
      <div className="p-4 bg-surface rounded-card border border-border-beige shadow-crisp space-y-3 print:hidden">
        <div className="flex flex-col sm:flex-row sm:items-center justify-between gap-3 pb-3 border-b border-border-beige">
          <div>
            <div className="flex flex-wrap items-center gap-2 mb-1">
              <span className="text-[10px] font-mono uppercase tracking-wider text-ink-light font-semibold">
                Institution-Wide Read-Only Audit
              </span>
              <span className="px-2 py-0.5 rounded text-[10px] font-mono font-semibold uppercase tracking-wider bg-primary/10 text-primary border border-primary/25">
                Finalized &amp; Published Only
              </span>
              {report && (
                <span
                  className={`px-2 py-0.5 rounded text-[10px] font-mono font-semibold uppercase tracking-wider border ${
                    report.overall_status === 'VERIFIED_CLEAN'
                      ? 'bg-emerald-50 text-emerald-800 border-emerald-300'
                      : report.overall_status === 'WARNINGS_ONLY'
                      ? 'bg-amber-50 text-amber-800 border-amber-300'
                      : 'bg-red-50 text-red-800 border-red-300'
                  }`}
                >
                  {report.overall_status === 'VERIFIED_CLEAN'
                    ? '0 Conflicts Verified'
                    : report.overall_status === 'WARNINGS_ONLY'
                    ? `0 Conflicts · ${report.summary.total_consistency_issues} Data Notice(s)`
                    : `${report.summary.total_conflicts} Conflict(s) Detected`}
                </span>
              )}
            </div>
            <h2 className="font-headline text-xl font-semibold text-primary">
              Final Timetable Verification
            </h2>
            <p className="text-xs text-ink-muted mt-0.5">
              Inspect finalized department and Basic Science timetables, cross-department faculty workloads, classroom/laboratory utilization, and verification diagnostics without modifying schedules.
            </p>
          </div>

          <button
            type="button"
            onClick={loadSnapshot}
            disabled={loading}
            className="inline-flex items-center gap-1.5 px-3 py-1.5 rounded-card border border-border-beige bg-canvas text-xs font-semibold text-ink hover:border-primary hover:text-primary transition-colors self-start sm:self-center disabled:opacity-60"
          >
            <RefreshCw className={`w-3.5 h-3.5 ${loading ? 'animate-spin' : ''}`} />
            Refresh Data
          </button>
        </div>

        {/* Institutional Verification Summary Strip */}
        {summary && (
          <div className="grid grid-cols-2 sm:grid-cols-3 lg:grid-cols-5 gap-2.5">
            <SummaryStat
              label="Finalized Timetables"
              value={summary.finalized_timetables_count}
              sub={`${summary.departments_represented_count} dept(s)/units`}
            />
            <SummaryStat
              label="Faculty Represented"
              value={summary.faculty_represented_count}
              sub="Across finalized slots"
            />
            <SummaryStat
              label="Classrooms Utilized"
              value={summary.classrooms_utilized_count}
              sub="Active teaching rooms"
            />
            <SummaryStat
              label="Laboratories Utilized"
              value={summary.labs_utilized_count}
              sub="Active lab venues"
            />
            <SummaryStat
              label="Scheduled Periods"
              value={summary.total_scheduled_periods}
              sub={`${summary.total_slot_records} slot record(s)`}
            />
          </div>
        )}

        {/* 4 Navigation Tabs */}
        <div className="flex flex-wrap gap-1.5 pt-1 border-t border-border-subtle">
          <TabButton
            active={activeTab === 'class-wise'}
            onClick={() => setActiveTab('class-wise')}
            icon={<CalendarCheck className="w-3.5 h-3.5" />}
            label="Class-wise Timetable"
          />
          <TabButton
            active={activeTab === 'faculty-wise'}
            onClick={() => setActiveTab('faculty-wise')}
            icon={<Users className="w-3.5 h-3.5" />}
            label="Faculty Timetable"
          />
          <TabButton
            active={activeTab === 'facility-utilization'}
            onClick={() => setActiveTab('facility-utilization')}
            icon={<Building2 className="w-3.5 h-3.5" />}
            label="Classroom & Laboratory Utilization"
          />
          <TabButton
            active={activeTab === 'verification-report'}
            onClick={() => setActiveTab('verification-report')}
            icon={<ClipboardCheck className="w-3.5 h-3.5" />}
            label="Verification Report"
          />
        </div>
      </div>

      {/* ===================================================================== */}
      {/* TAB 1: CLASS-WISE TIMETABLE                                           */}
      {/* ===================================================================== */}
      {activeTab === 'class-wise' && (
        <div className="space-y-4">
          {/* Filters */}
          <div className="p-3.5 bg-surface rounded-card border border-border-beige shadow-crisp space-y-3 print:hidden">
            <div className="grid grid-cols-1 sm:grid-cols-2 lg:grid-cols-5 gap-2.5">
              <FilterSelect
                label="Academic Year"
                value={academicYearFilter}
                onChange={setAcademicYearFilter}
                allLabel="All Academic Years"
                options={(filters?.academic_years || []).map((ay) => ({ value: ay, label: ay }))}
              />
              <FilterSelect
                label="Semester"
                value={semesterFilter}
                onChange={setSemesterFilter}
                allLabel="All Semesters"
                options={(filters?.semesters || []).map((s) => ({
                  value: String(s),
                  label: `Semester ${s}`,
                }))}
              />
              <FilterSelect
                label="Department"
                value={departmentFilter}
                onChange={setDepartmentFilter}
                allLabel="All Departments"
                options={(filters?.departments || []).map((d) => ({
                  value: d.id,
                  label: d.name,
                }))}
              />
              <FilterSelect
                label="Section"
                value={sectionFilter}
                onChange={setSectionFilter}
                allLabel="All Sections"
                options={(filters?.sections || []).map((sec) => ({
                  value: sec,
                  label: `Section ${sec}`,
                }))}
              />
              <div>
                <label className="block text-[10px] font-mono uppercase tracking-wider text-ink-muted mb-1 font-semibold">
                  Finalized Timetable
                </label>
                <select
                  value={activeTimetable?.id || ''}
                  onChange={(e) => setSelectedTimetableId(e.target.value)}
                  className="w-full px-2.5 py-1.5 text-xs bg-canvas rounded border border-border-beige text-ink font-semibold focus:outline-none focus:border-primary"
                >
                  {filteredTimetables.length === 0 ? (
                    <option value="">No finalized timetables match filters</option>
                  ) : (
                    filteredTimetables.map((tt) => (
                      <option key={tt.id} value={tt.id}>
                        {tt.department_code} {tt.cycle ? `(${tt.cycle}) ` : ''}— Sem {tt.semester ?? '?'} Sec {tt.section} [{tt.status}]
                      </option>
                    ))
                  )}
                </select>
              </div>
            </div>

            {activeTimetable && (
              <div className="flex flex-wrap items-center justify-between gap-2 pt-2 border-t border-border-subtle text-xs">
                <div className="flex flex-wrap items-center gap-x-4 gap-y-1 text-ink-muted font-mono">
                  <span>
                    Academic Year: <strong className="text-ink">{activeTimetable.academic_year}</strong>
                  </span>
                  <span>
                    Semester: <strong className="text-ink">{activeTimetable.semester ?? 'N/A'} ({activeTimetable.semester_type})</strong>
                  </span>
                  <span>
                    Department: <strong className="text-ink">{activeTimetable.department_name}</strong>
                    {activeTimetable.cycle ? ` (${activeTimetable.cycle})` : ''}
                  </span>
                  <span>
                    Section: <strong className="text-ink">{activeTimetable.section}</strong>
                  </span>
                  <span>
                    Status:{' '}
                    <span className="px-1.5 py-0.5 rounded bg-emerald-50 text-emerald-800 border border-emerald-300 font-semibold text-[10px]">
                      {activeTimetable.status}
                    </span>
                  </span>
                  <span>
                    Last Updated: <strong className="text-ink">{formatTimestamp(activeTimetable.updated_at)}</strong>
                  </span>
                </div>

                <DownloadPdfButton
                  targetRef={classPrintRef}
                  filename={() =>
                    getTimetablePdfFilename({
                      department: activeTimetable.department_name,
                      studentYear: getStudentYearLabel(activeTimetable.semester),
                      semester: activeTimetable.semester ?? undefined,
                      section: activeTimetable.section,
                      cycle: activeTimetable.cycle ?? undefined,
                    })
                  }
                  label="Export Timetable PDF"
                />
              </div>
            )}
          </div>

          {!activeTimetable ? (
            <EmptyPanel
              title="No Finalized Timetables Found"
              message="No FINALIZED or PUBLISHED timetables match your current filters. Draft and Locked timetables are intentionally excluded from official verification."
            />
          ) : (
            <div
              ref={classPrintRef}
              className="bg-white p-4 sm:p-6 rounded-card border border-border-beige shadow-crisp space-y-4 print:p-0 print:border-none print:shadow-none"
            >
              <TimetableDocumentHeader
                department={
                  activeTimetable.cycle
                    ? `${activeTimetable.department_name} (${activeTimetable.cycle})`
                    : activeTimetable.department_name
                }
                academicYear={activeTimetable.academic_year}
                semesterText={`${activeTimetable.semester_type} SEMESTER${activeTimetable.semester ? ` · SEM ${activeTimetable.semester}` : ''}`}
                studentYear={getStudentYearLabel(activeTimetable.semester)}
                section={activeTimetable.section}
                room={activeTimetable.fixed_classroom_id || undefined}
                approvalBadge={
                  <span className="text-emerald-700 font-semibold">
                    Status: {activeTimetable.status} · Read-Only Verification
                  </span>
                }
              />

              {activeTimetable.slot_count === 0 ? (
                <div className="p-4 bg-amber-50 border border-amber-300 rounded text-xs text-amber-900">
                  This finalized timetable currently has 0 scheduled slot records in Firestore.
                </div>
              ) : (
                <ClassWeeklyGrid slots={activeTimetable.slots} />
              )}
            </div>
          )}
        </div>
      )}

      {/* ===================================================================== */}
      {/* TAB 2: FACULTY TIMETABLE                                              */}
      {/* ===================================================================== */}
      {activeTab === 'faculty-wise' && (
        <div className="space-y-4">
          <div className="p-3.5 bg-surface rounded-card border border-border-beige shadow-crisp space-y-3 print:hidden">
            <div className="grid grid-cols-1 sm:grid-cols-3 gap-2.5">
              <FilterSelect
                label="Filter by Department"
                value={facultyDeptFilter}
                onChange={setFacultyDeptFilter}
                allLabel="All Departments"
                options={facultyDepartments.map((d) => ({ value: d.id, label: d.name }))}
              />
              <div>
                <label className="block text-[10px] font-mono uppercase tracking-wider text-ink-muted mb-1 font-semibold">
                  Search Faculty
                </label>
                <div className="relative">
                  <Search className="w-3.5 h-3.5 text-ink-muted absolute left-2.5 top-2" />
                  <input
                    type="text"
                    value={facultySearch}
                    onChange={(e) => setFacultySearch(e.target.value)}
                    placeholder="Name or designation..."
                    className="w-full pl-8 pr-2.5 py-1.5 text-xs bg-canvas rounded border border-border-beige text-ink focus:outline-none focus:border-primary"
                  />
                </div>
              </div>
              <div>
                <label className="block text-[10px] font-mono uppercase tracking-wider text-ink-muted mb-1 font-semibold">
                  Select Faculty Member ({filteredFacultyList.length})
                </label>
                <select
                  value={activeFaculty?.faculty_id || ''}
                  onChange={(e) => setSelectedFacultyId(e.target.value)}
                  className="w-full px-2.5 py-1.5 text-xs bg-canvas rounded border border-border-beige text-ink font-semibold focus:outline-none focus:border-primary"
                >
                  {filteredFacultyList.length === 0 ? (
                    <option value="">No faculty match filter</option>
                  ) : (
                    filteredFacultyList.map((f) => (
                      <option key={f.faculty_id} value={f.faculty_id}>
                        {f.name} ({f.department_name}) — {f.scheduled_periods_count} hrs
                      </option>
                    ))
                  )}
                </select>
              </div>
            </div>
          </div>

          {!activeFaculty ? (
            <EmptyPanel
              title="No Faculty Selected"
              message="No institutional faculty records match the active filter criteria."
            />
          ) : (
            <div
              ref={facultyPrintRef}
              className="bg-surface p-4 sm:p-5 rounded-card border border-border-beige shadow-crisp space-y-4 print:bg-white print:border-none print:shadow-none"
            >
              <div className="flex flex-col sm:flex-row sm:items-center justify-between gap-3 pb-3 border-b border-border-beige">
                <div>
                  <h3 className="font-headline text-lg font-semibold text-primary">
                    {activeFaculty.name}
                  </h3>
                  <div className="text-xs font-mono text-ink-muted flex flex-wrap items-center gap-3 mt-0.5">
                    <span>{activeFaculty.designation}</span>
                    <span>•</span>
                    <span>{activeFaculty.department_name}</span>
                    {activeFaculty.email && (
                      <>
                        <span>•</span>
                        <span>{activeFaculty.email}</span>
                      </>
                    )}
                  </div>
                </div>

                <div className="flex items-center gap-2 print:hidden">
                  <DownloadPdfButton
                    targetRef={facultyPrintRef}
                    filename={() => `Faculty Schedule - ${activeFaculty.name}.pdf`}
                    label="Export Schedule PDF"
                  />
                </div>
              </div>

              {/* Workload Summary */}
              <div className="grid grid-cols-2 sm:grid-cols-5 gap-2.5">
                <SummaryStat
                  label="Teaching Workload"
                  value={`${activeFaculty.workload.teaching_workload} hrs`}
                  sub={`Theory ${activeFaculty.workload.total_theory_hours}h · Lab ${activeFaculty.workload.total_lab_hours}h`}
                />
                <SummaryStat
                  label="Duty Hours"
                  value={`${activeFaculty.workload.institutional_duty_workload} hrs`}
                  sub="Institutional duties"
                />
                <SummaryStat
                  label="Recognized Total"
                  value={`${activeFaculty.workload.total_recognized_workload} hrs`}
                  sub={`${activeFaculty.workload.timetable_occupied_periods} distinct period(s)`}
                />
                <SummaryStat
                  label="Statutory Max"
                  value={`${activeFaculty.workload.max_allowed_hours} hrs`}
                  sub={`Min target ${activeFaculty.workload.min_target_hours}h`}
                />
                <div className="p-2.5 rounded-card border border-border-beige bg-canvas flex flex-col justify-center">
                  <div className="text-[10px] font-mono uppercase tracking-wider text-ink-muted font-semibold">
                    Workload Status
                  </div>
                  <div className="mt-1">
                    {activeFaculty.workload.is_overloaded ? (
                      <span className="px-2 py-0.5 rounded text-[11px] font-semibold bg-red-50 text-red-800 border border-red-300">
                        Exceeds Statutory Max
                      </span>
                    ) : activeFaculty.workload.teaching_workload === 0 ? (
                      <span className="px-2 py-0.5 rounded text-[11px] font-semibold bg-canvas-muted text-ink-muted border border-border-beige">
                        No Finalized Slots
                      </span>
                    ) : (
                      <span className="px-2 py-0.5 rounded text-[11px] font-semibold bg-emerald-50 text-emerald-800 border border-emerald-300">
                        Within Limit
                      </span>
                    )}
                  </div>
                </div>
              </div>

              {activeFaculty.slots.length === 0 ? (
                <div className="p-4 bg-canvas rounded border border-border-subtle text-xs text-ink-muted">
                  No teaching sessions are assigned to {activeFaculty.name} across currently finalized timetables.
                </div>
              ) : (
                <div className="overflow-x-auto">
                  <table className="w-full border-collapse border border-border-beige text-xs">
                    <thead>
                      <tr className="bg-primary text-white font-mono text-[11px]">
                        <th className="py-2 px-3 text-left border border-primary/80">Day</th>
                        <th className="py-2 px-3 text-left border border-primary/80">Period</th>
                        <th className="py-2 px-3 text-left border border-primary/80">Subject</th>
                        <th className="py-2 px-3 text-left border border-primary/80">Department &amp; Section</th>
                        <th className="py-2 px-3 text-left border border-primary/80">Room / Laboratory</th>
                        <th className="py-2 px-3 text-left border border-primary/80">Batch / Type</th>
                      </tr>
                    </thead>
                    <tbody>
                      {activeFaculty.slots.map((s) => (
                        <tr key={s.id} className="hover:bg-canvas-muted/60">
                          <td className="py-2 px-3 border border-border-beige font-semibold">{s.day}</td>
                          <td className="py-2 px-3 border border-border-beige font-mono">
                            {s.duration > 1 && s.period != null
                              ? `P${s.period}–P${s.period + s.duration - 1}`
                              : `P${s.period}`}
                          </td>
                          <td className="py-2 px-3 border border-border-beige">
                            <span className="font-mono font-semibold text-primary">{s.subject_code}</span>{' '}
                            <span>{s.subject_name}</span>
                          </td>
                          <td className="py-2 px-3 border border-border-beige">
                            {s.department_name} · Sem {s.semester ?? '?'} · Sec {s.section}
                          </td>
                          <td className="py-2 px-3 border border-border-beige font-mono">
                            {s.facility_name}
                          </td>
                          <td className="py-2 px-3 border border-border-beige">
                            {s.is_lab ? (
                              <span className="px-1.5 py-0.5 rounded bg-blue-50 text-blue-800 border border-blue-200 font-mono text-[10px] font-semibold">
                                LAB{s.batch ? ` · ${s.batch}` : ''}
                              </span>
                            ) : (
                              <span className="px-1.5 py-0.5 rounded bg-canvas-muted text-ink-muted border border-border-beige font-mono text-[10px]">
                                THEORY
                              </span>
                            )}
                          </td>
                        </tr>
                      ))}
                    </tbody>
                  </table>
                </div>
              )}
            </div>
          )}
        </div>
      )}

      {/* ===================================================================== */}
      {/* TAB 3: CLASSROOM & LABORATORY UTILIZATION                             */}
      {/* ===================================================================== */}
      {activeTab === 'facility-utilization' && (
        <div className="space-y-4">
          <div className="p-3.5 bg-surface rounded-card border border-border-beige shadow-crisp space-y-3">
            <div className="grid grid-cols-1 sm:grid-cols-2 lg:grid-cols-4 gap-2.5">
              <FilterSelect
                label="Facility Type"
                value={facilityTypeFilter}
                onChange={setFacilityTypeFilter}
                allLabel="Classrooms & Laboratories"
                options={[
                  { value: 'CLASSROOM', label: 'Classrooms Only' },
                  { value: 'LABORATORY', label: 'Laboratories Only' },
                ]}
              />
              <FilterSelect
                label="Department Ownership"
                value={facilityDeptFilter}
                onChange={setFacilityDeptFilter}
                allLabel="All Departments"
                options={facilityDepartments.map((d) => ({ value: d.id, label: d.name }))}
              />
              <div>
                <label className="block text-[10px] font-mono uppercase tracking-wider text-ink-muted mb-1 font-semibold">
                  Search Room / Lab
                </label>
                <div className="relative">
                  <Search className="w-3.5 h-3.5 text-ink-muted absolute left-2.5 top-2" />
                  <input
                    type="text"
                    value={facilitySearch}
                    onChange={(e) => setFacilitySearch(e.target.value)}
                    placeholder="Room no, lab name..."
                    className="w-full pl-8 pr-2.5 py-1.5 text-xs bg-canvas rounded border border-border-beige text-ink focus:outline-none focus:border-primary"
                  />
                </div>
              </div>
              <div>
                <label className="block text-[10px] font-mono uppercase tracking-wider text-ink-muted mb-1 font-semibold">
                  Select Room / Laboratory ({filteredFacilities.length})
                </label>
                <select
                  value={activeFacility?.facility_id || ''}
                  onChange={(e) => setSelectedFacilityId(e.target.value)}
                  className="w-full px-2.5 py-1.5 text-xs bg-canvas rounded border border-border-beige text-ink font-semibold focus:outline-none focus:border-primary"
                >
                  {filteredFacilities.length === 0 ? (
                    <option value="">No rooms or labs match filter</option>
                  ) : (
                    filteredFacilities.map((r) => (
                      <option key={r.facility_id} value={r.facility_id}>
                        {r.name} [{r.facility_type}] — {r.occupied_period_count}/{r.total_weekly_periods} periods occupied
                      </option>
                    ))
                  )}
                </select>
              </div>
            </div>
          </div>

          {!activeFacility ? (
            <EmptyPanel
              title="No Facility Selected"
              message="No institutional classrooms or laboratories match your filter."
            />
          ) : (
            <div className="bg-surface p-4 sm:p-5 rounded-card border border-border-beige shadow-crisp space-y-4">
              <div className="flex flex-wrap items-center justify-between gap-3 pb-3 border-b border-border-beige">
                <div>
                  <div className="flex items-center gap-2">
                    <h3 className="font-headline text-lg font-semibold text-primary">
                      {activeFacility.name}
                    </h3>
                    <span
                      className={`px-2 py-0.5 rounded text-[10px] font-mono font-semibold border ${
                        activeFacility.facility_type === 'LABORATORY'
                          ? 'bg-blue-50 text-blue-800 border-blue-200'
                          : 'bg-canvas-muted text-ink border-border-beige'
                      }`}
                    >
                      {activeFacility.facility_type}
                    </span>
                  </div>
                  <div className="text-xs font-mono text-ink-muted flex flex-wrap items-center gap-3 mt-0.5">
                    <span>
                      Room/Lab No: <strong className="text-ink">{activeFacility.room_number}</strong>
                    </span>
                    <span>•</span>
                    <span>
                      Department: <strong className="text-ink">{activeFacility.department_name}</strong>
                    </span>
                    {activeFacility.capacity != null && (
                      <>
                        <span>•</span>
                        <span>
                          Capacity: <strong className="text-ink">{activeFacility.capacity}</strong>
                        </span>
                      </>
                    )}
                  </div>
                </div>

                <div className="flex items-center gap-3 text-xs font-mono">
                  <div className="px-3 py-1.5 rounded bg-canvas border border-border-beige">
                    Occupied:{' '}
                    <strong className="text-primary">{activeFacility.occupied_period_count}</strong> /{' '}
                    {activeFacility.total_weekly_periods} periods
                  </div>
                  <div className="px-3 py-1.5 rounded bg-emerald-50 text-emerald-900 border border-emerald-200">
                    Available:{' '}
                    <strong>
                      {activeFacility.total_weekly_periods - activeFacility.occupied_period_count}
                    </strong>{' '}
                    periods
                  </div>
                </div>
              </div>

              {/* Day-wise Occupied & Available Periods Matrix */}
              <div className="overflow-x-auto">
                <table className="w-full border-collapse border border-border-beige text-xs">
                  <thead>
                    <tr className="bg-primary text-white font-mono text-[11px]">
                      <th className="py-2 px-2.5 text-left border border-primary/80 w-[100px]">Day</th>
                      {VTU_PERIODS.map((p) => (
                        <th key={p.period} className="py-2 px-1.5 text-center border border-primary/80 min-w-[110px]">
                          <div>P{p.period} ({p.roman})</div>
                          <div className="text-[9px] opacity-85">{p.time}</div>
                        </th>
                      ))}
                    </tr>
                  </thead>
                  <tbody>
                    {VTU_DAYS.map((day) => {
                      const availList = activeFacility.available_periods_by_day[day] || [];
                      return (
                        <tr key={day}>
                          <td className="py-2 px-2.5 border border-border-beige font-semibold bg-canvas-muted">
                            <div>{day}</div>
                            <div className="text-[10px] font-mono text-ink-muted">
                              {availList.length} free
                            </div>
                          </td>
                          {VTU_PERIODS.map((p) => {
                            const { startingHere, continuingFromPrevious } = getSlotsAtDayPeriod(
                              activeFacility.occupied_slots,
                              day,
                              p.period
                            );
                            const entries = [...startingHere, ...continuingFromPrevious];
                            return (
                              <td
                                key={p.period}
                                className={`p-1.5 border border-border-beige align-top text-[11px] ${
                                  entries.length === 0
                                    ? 'bg-emerald-50/35 text-emerald-800'
                                    : entries.length > 1
                                    ? 'bg-red-50'
                                    : 'bg-white'
                                }`}
                              >
                                {entries.length === 0 ? (
                                  <span className="font-mono text-[10px]">Available</span>
                                ) : (
                                  <div className="space-y-1">
                                    {entries.map((entry) => (
                                      <div
                                        key={`${entry.id}-${p.period}`}
                                        className="p-1 rounded bg-canvas-muted border border-border-subtle"
                                      >
                                        <div className="font-semibold text-primary leading-tight">
                                          {entry.subject_code || entry.subject_name}
                                        </div>
                                        <div className="text-[10px] text-ink leading-tight">
                                          {entry.faculty_name}
                                        </div>
                                        <div className="text-[10px] font-mono text-ink-muted leading-tight">
                                          {entry.department_code} S{entry.semester ?? '?'} {entry.section}
                                          {entry.batch ? ` (${entry.batch})` : ''}
                                        </div>
                                      </div>
                                    ))}
                                  </div>
                                )}
                              </td>
                            );
                          })}
                        </tr>
                      );
                    })}
                  </tbody>
                </table>
              </div>
            </div>
          )}
        </div>
      )}

      {/* ===================================================================== */}
      {/* TAB 4: VERIFICATION REPORT                                            */}
      {/* ===================================================================== */}
      {activeTab === 'verification-report' && report && (
        <div
          ref={reportPrintRef}
          className="bg-surface p-4 sm:p-5 rounded-card border border-border-beige shadow-crisp space-y-4 print:bg-white print:border-none print:shadow-none"
        >
          <div className="flex flex-col sm:flex-row sm:items-center justify-between gap-3 pb-3 border-b border-border-beige">
            <div>
              <h3 className="font-headline text-lg font-semibold text-primary">
                Institutional Verification &amp; Conflict Report
              </h3>
              <p className="text-xs text-ink-muted mt-0.5">
                Read-only cross-department audit distinguishing actual scheduling conflicts from incomplete or missing reference data. No timetable records are modified.
              </p>
            </div>

            <div className="flex flex-wrap items-center gap-2 print:hidden">
              <div className="inline-flex rounded-card bg-canvas-muted p-1 border border-border-beige text-xs">
                <button
                  type="button"
                  onClick={() => setReportFilter('all')}
                  className={`px-2.5 py-1 rounded font-semibold ${
                    reportFilter === 'all' ? 'bg-primary text-white' : 'text-ink-muted hover:text-ink'
                  }`}
                >
                  All Findings ({report.summary.total_conflicts + report.summary.total_consistency_issues})
                </button>
                <button
                  type="button"
                  onClick={() => setReportFilter('conflicts')}
                  className={`px-2.5 py-1 rounded font-semibold ${
                    reportFilter === 'conflicts' ? 'bg-primary text-white' : 'text-ink-muted hover:text-ink'
                  }`}
                >
                  Conflicts ({report.summary.total_conflicts})
                </button>
                <button
                  type="button"
                  onClick={() => setReportFilter('consistency')}
                  className={`px-2.5 py-1 rounded font-semibold ${
                    reportFilter === 'consistency' ? 'bg-primary text-white' : 'text-ink-muted hover:text-ink'
                  }`}
                >
                  Consistency ({report.summary.total_consistency_issues})
                </button>
              </div>

              <DownloadPdfButton
                targetRef={reportPrintRef}
                filename={() => 'Institutional Timetable Verification Report.pdf'}
                label="Export Report PDF"
              />
            </div>
          </div>

          {/* Diagnostic Breakdown Counters */}
          <div className="grid grid-cols-2 sm:grid-cols-4 gap-2.5">
            <SummaryStat
              label="Faculty Conflicts"
              value={report.summary.faculty_conflicts}
              sub="Concurrent assignments / labs"
              tone={report.summary.faculty_conflicts > 0 ? 'error' : 'ok'}
            />
            <SummaryStat
              label="Classroom Conflicts"
              value={report.summary.classroom_conflicts}
              sub="Double-booked rooms"
              tone={report.summary.classroom_conflicts > 0 ? 'error' : 'ok'}
            />
            <SummaryStat
              label="Laboratory Conflicts"
              value={report.summary.laboratory_conflicts}
              sub="Simultaneous lab sessions"
              tone={report.summary.laboratory_conflicts > 0 ? 'error' : 'ok'}
            />
            <SummaryStat
              label="Data Consistency Notices"
              value={report.summary.total_consistency_issues}
              sub={`Missing refs / incomplete / batch`}
              tone={report.summary.total_consistency_issues > 0 ? 'warn' : 'ok'}
            />
          </div>

          {/* Section A: Scheduling Conflicts */}
          {(reportFilter === 'all' || reportFilter === 'conflicts') && (
            <div className="space-y-2">
              <h4 className="text-xs font-mono uppercase tracking-wider font-semibold text-ink flex items-center gap-1.5">
                {report.conflicts.length === 0 ? (
                  <CheckCircle2 className="w-4 h-4 text-emerald-700" />
                ) : (
                  <ShieldAlert className="w-4 h-4 text-red-700" />
                )}
                <span>Scheduling Conflicts ({report.conflicts.length})</span>
              </h4>

              {report.conflicts.length === 0 ? (
                <div className="p-3 bg-emerald-50/70 border border-emerald-200 rounded text-xs text-emerald-900">
                  No faculty, classroom, or laboratory scheduling conflicts detected across finalized timetables.
                </div>
              ) : (
                <div className="space-y-2">
                  {report.conflicts.map((c, idx) => (
                    <div
                      key={`${c.category}-${c.entity_id}-${c.day}-${c.period}-${idx}`}
                      className="p-3 rounded border border-red-300 bg-red-50/70 text-xs space-y-1"
                    >
                      <div className="flex flex-wrap items-center gap-2 font-mono text-[10px]">
                        <span className="px-1.5 py-0.5 rounded bg-red-700 text-white font-semibold">
                          {c.category}
                        </span>
                        <span className="text-red-900 font-semibold">
                          {c.day} · Period {c.period}
                        </span>
                        {c.includes_lab_overlap && (
                          <span className="px-1.5 py-0.5 rounded bg-red-100 text-red-900 border border-red-300">
                            Includes Lab Overlap
                          </span>
                        )}
                      </div>
                      <p className="text-red-950 font-medium">{c.message}</p>
                    </div>
                  ))}
                </div>
              )}
            </div>
          )}

          {/* Section B: Data Consistency & Incomplete Records */}
          {(reportFilter === 'all' || reportFilter === 'consistency') && (
            <div className="space-y-2">
              <h4 className="text-xs font-mono uppercase tracking-wider font-semibold text-ink flex items-center gap-1.5">
                {report.consistency_issues.length === 0 ? (
                  <CheckCircle2 className="w-4 h-4 text-emerald-700" />
                ) : (
                  <AlertTriangle className="w-4 h-4 text-amber-700" />
                )}
                <span>
                  Data Consistency &amp; Completeness Checks ({report.consistency_issues.length})
                </span>
              </h4>

              {report.consistency_issues.length === 0 ? (
                <div className="p-3 bg-emerald-50/70 border border-emerald-200 rounded text-xs text-emerald-900">
                  All finalized timetable entries have valid subject, faculty, facility, and batch metadata.
                </div>
              ) : (
                <div className="space-y-2">
                  {report.consistency_issues.map((issue, idx) => (
                    <div
                      key={`${issue.category}-${issue.timetable_id}-${issue.slot_id || idx}`}
                      className="p-3 rounded border border-amber-300 bg-amber-50/70 text-xs space-y-1"
                    >
                      <div className="flex flex-wrap items-center gap-2 font-mono text-[10px]">
                        <span className="px-1.5 py-0.5 rounded bg-amber-700 text-white font-semibold">
                          {issue.category}
                        </span>
                        <span className="text-amber-950 font-semibold">
                          {issue.department_name} · Sec {issue.section}
                        </span>
                        {issue.day && issue.period != null && (
                          <span className="text-amber-900">
                            {issue.day} · Period {issue.period}
                          </span>
                        )}
                      </div>
                      <p className="text-amber-950">{issue.message}</p>
                    </div>
                  ))}
                </div>
              )}
            </div>
          )}
        </div>
      )}
    </div>
  );
};

/* ========================================================================= */
/* Subcomponents                                                             */
/* ========================================================================= */

const ClassWeeklyGrid: React.FC<{ slots: DeanVerificationSlot[] }> = ({ slots }) => {
  return (
    <div className="overflow-x-auto">
      <table className="w-full border-collapse border border-black text-xs">
        <thead>
          <tr className="bg-[#993366] text-white font-mono text-[11px] border border-black">
            <th className="py-2 px-1.5 text-center font-bold border border-black bg-[#993366] w-[84px] min-w-[80px] uppercase text-[10px]">
              DAY / TIME
            </th>
            {VTU_PERIODS.slice(0, 2).map((p) => (
              <th
                key={p.period}
                className="py-2 px-1 text-center font-semibold border border-black bg-[#993366] min-w-[100px]"
              >
                <div className="font-bold text-[10px]">{p.roman}</div>
                <div className="text-[8px] opacity-90 font-mono">{p.time}</div>
              </th>
            ))}
            <th className="py-2 px-0.5 text-center font-bold border border-black bg-[#EFCDDE] text-black w-[36px]">
              <div className="[writing-mode:vertical-rl] rotate-180 text-[8px] font-bold mx-auto tracking-widest uppercase">
                TEA BREAK
              </div>
            </th>
            {VTU_PERIODS.slice(2, 4).map((p) => (
              <th
                key={p.period}
                className="py-2 px-1 text-center font-semibold border border-black bg-[#993366] min-w-[100px]"
              >
                <div className="font-bold text-[10px]">{p.roman}</div>
                <div className="text-[8px] opacity-90 font-mono">{p.time}</div>
              </th>
            ))}
            <th className="py-2 px-0.5 text-center font-bold border border-black bg-[#EFCDDE] text-black w-[36px]">
              <div className="[writing-mode:vertical-rl] rotate-180 text-[8px] font-bold mx-auto tracking-widest uppercase">
                LUNCH
              </div>
            </th>
            <th className="py-2 px-1 text-center font-semibold border border-black bg-[#993366] min-w-[100px]">
              <div className="font-bold text-[10px]">{VTU_PERIODS[4].roman}</div>
              <div className="text-[8px] opacity-90 font-mono">{VTU_PERIODS[4].time}</div>
            </th>
            <th className="py-2 px-0.5 text-center font-bold border border-black bg-[#EFCDDE] text-black w-[36px]">
              <div className="[writing-mode:vertical-rl] rotate-180 text-[8px] font-bold mx-auto tracking-widest uppercase">
                LEISURE
              </div>
            </th>
            {VTU_PERIODS.slice(5, 7).map((p) => (
              <th
                key={p.period}
                className="py-2 px-1 text-center font-semibold border border-black bg-[#993366] min-w-[100px]"
              >
                <div className="font-bold text-[10px]">{p.roman}</div>
                <div className="text-[8px] opacity-90 font-mono">{p.time}</div>
              </th>
            ))}
          </tr>
        </thead>
        <tbody>
          {VTU_DAYS.map((day, dayIdx) => {
            const skipPeriods = new Set<number>();

            const renderPeriodCell = (periodNum: number) => {
              if (skipPeriods.has(periodNum)) return null;

              const { startingHere, continuingFromPrevious } = getSlotsAtDayPeriod(
                slots,
                day,
                periodNum
              );

              // Check if all startingHere slots are a uniform contiguous multi-period lab block
              const maxSpan = startingHere.reduce((acc, s) => {
                return Math.max(acc, getContiguousColSpan(periodNum, s.duration));
              }, 1);

              const hasSinglePeriodAlongside = startingHere.some((s) => s.duration === 1);
              const colSpan = !hasSinglePeriodAlongside && maxSpan > 1 ? maxSpan : 1;
              if (colSpan > 1) {
                for (let k = 1; k < colSpan; k++) {
                  skipPeriods.add(periodNum + k);
                }
              }

              const entries = [...startingHere, ...continuingFromPrevious];

              return (
                <td
                  key={periodNum}
                  colSpan={colSpan}
                  className={`p-1.5 border border-black align-top text-[11px] ${
                    entries.length === 0 ? 'bg-gray-50 text-center text-ink-light' : 'bg-white'
                  }`}
                >
                  {entries.length === 0 ? (
                    <span className="font-mono text-[10px]">—</span>
                  ) : (
                    <div className="space-y-1">
                      {entries.map((s) => (
                        <div
                          key={`${s.id}-${periodNum}`}
                          className={`p-1 rounded border ${
                            s.is_lab
                              ? 'bg-blue-50/70 border-blue-200'
                              : 'bg-canvas-muted/60 border-border-subtle'
                          }`}
                        >
                          <div className="flex flex-wrap items-center justify-between gap-1">
                            <span className="font-mono font-bold text-[10px] text-[#530e21]">
                              {s.subject_code || 'NO-CODE'}
                            </span>
                            {s.is_lab ? (
                              <span className="px-1 py-0.2 rounded bg-blue-700 text-white font-mono text-[9px] font-semibold">
                                LAB{s.batch ? ` ${s.batch}` : ''}
                                {s.duration > 1 ? ` · ${s.duration}P` : ''}
                              </span>
                            ) : (
                              <span className="px-1 py-0.2 rounded bg-canvas text-ink-muted border border-border-beige font-mono text-[9px]">
                                THEORY
                              </span>
                            )}
                          </div>
                          <div className="font-medium text-ink leading-tight mt-0.5">
                            {s.subject_name}
                          </div>
                          <div className="text-[10px] text-ink-muted leading-tight mt-0.5">
                            {s.faculty_name}
                          </div>
                          <div className="text-[10px] font-mono text-primary leading-tight">
                            {s.facility_name}
                          </div>
                        </div>
                      ))}
                    </div>
                  )}
                </td>
              );
            };

            return (
              <tr key={day}>
                <td className="py-2 px-1.5 border border-black font-bold text-center bg-canvas-muted text-[#530e21] uppercase text-[10px] font-mono">
                  {day}
                </td>
                {renderPeriodCell(1)}
                {renderPeriodCell(2)}
                {dayIdx === 0 && (
                  <td
                    rowSpan={VTU_DAYS.length}
                    className="border border-black bg-[#F9EDF3] text-center align-middle"
                  >
                    <div className="[writing-mode:vertical-rl] rotate-180 text-[9px] font-mono font-semibold text-[#530e21] mx-auto tracking-widest uppercase">
                      TEA BREAK
                    </div>
                  </td>
                )}
                {renderPeriodCell(3)}
                {renderPeriodCell(4)}
                {dayIdx === 0 && (
                  <td
                    rowSpan={VTU_DAYS.length}
                    className="border border-black bg-[#F9EDF3] text-center align-middle"
                  >
                    <div className="[writing-mode:vertical-rl] rotate-180 text-[9px] font-mono font-semibold text-[#530e21] mx-auto tracking-widest uppercase">
                      LUNCH BREAK
                    </div>
                  </td>
                )}
                {renderPeriodCell(5)}
                {dayIdx === 0 && (
                  <td
                    rowSpan={VTU_DAYS.length}
                    className="border border-black bg-[#F9EDF3] text-center align-middle"
                  >
                    <div className="[writing-mode:vertical-rl] rotate-180 text-[9px] font-mono font-semibold text-[#530e21] mx-auto tracking-widest uppercase">
                      LEISURE
                    </div>
                  </td>
                )}
                {renderPeriodCell(6)}
                {renderPeriodCell(7)}
              </tr>
            );
          })}
        </tbody>
      </table>
    </div>
  );
};

const SummaryStat: React.FC<{
  label: string;
  value: number | string;
  sub: string;
  tone?: 'default' | 'ok' | 'warn' | 'error';
}> = ({ label, value, sub, tone = 'default' }) => {
  const toneClasses =
    tone === 'error'
      ? 'border-red-300 bg-red-50/70'
      : tone === 'warn'
      ? 'border-amber-300 bg-amber-50/70'
      : tone === 'ok'
      ? 'border-emerald-300 bg-emerald-50/60'
      : 'border-border-beige bg-canvas';

  return (
    <div className={`p-2.5 rounded-card border ${toneClasses}`}>
      <div className="text-[10px] font-mono uppercase tracking-wider text-ink-muted font-semibold">
        {label}
      </div>
      <div className="text-lg font-headline font-bold text-primary leading-tight mt-0.5">
        {value}
      </div>
      <div className="text-[10px] text-ink-light mt-0.5">{sub}</div>
    </div>
  );
};

const TabButton: React.FC<{
  active: boolean;
  onClick: () => void;
  icon: React.ReactNode;
  label: string;
}> = ({ active, onClick, icon, label }) => (
  <button
    type="button"
    onClick={onClick}
    className={`inline-flex items-center gap-1.5 px-3 py-1.5 rounded-card text-xs font-semibold transition-all border ${
      active
        ? 'bg-primary text-white border-primary shadow-crisp-sm'
        : 'bg-canvas text-ink-muted border-border-beige hover:text-primary hover:border-primary/40'
    }`}
  >
    {icon}
    <span>{label}</span>
  </button>
);

const FilterSelect: React.FC<{
  label: string;
  value: string;
  onChange: (val: string) => void;
  allLabel: string;
  options: { value: string; label: string }[];
}> = ({ label, value, onChange, allLabel, options }) => (
  <div>
    <label className="block text-[10px] font-mono uppercase tracking-wider text-ink-muted mb-1 font-semibold">
      {label}
    </label>
    <select
      value={value}
      onChange={(e) => onChange(e.target.value)}
      className="w-full px-2.5 py-1.5 text-xs bg-canvas rounded border border-border-beige text-ink font-semibold focus:outline-none focus:border-primary"
    >
      <option value="">{allLabel}</option>
      {options.map((o) => (
        <option key={o.value} value={o.value}>
          {o.label}
        </option>
      ))}
    </select>
  </div>
);

const EmptyPanel: React.FC<{ title: string; message: string }> = ({ title, message }) => (
  <div className="p-8 bg-surface rounded-card border border-border-beige shadow-crisp text-center space-y-1.5">
    <h3 className="text-sm font-semibold text-ink">{title}</h3>
    <p className="text-xs text-ink-muted max-w-xl mx-auto">{message}</p>
  </div>
);
