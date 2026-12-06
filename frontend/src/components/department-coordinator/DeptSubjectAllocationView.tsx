import React, { useState, useMemo, useEffect, useRef } from 'react';
import {
  Layers,
  Wand2,
  Plus,
  CheckCircle2,
  X,
  Edit2,
  Trash2,
  BookOpen,
  AlertCircle,
  RotateCcw,
  Loader2,
  AlertTriangle,
  UserMinus,
  Inbox,
} from 'lucide-react';
import { useWorkflow } from '../../context/WorkflowContext';
import { DeptSubjectItem } from '../../data/workflowDemoData';
import { resolveSectionAllocation } from '../../utils/syncIntegrity';
import { getDepartmentSectionNames } from '../../utils/departmentConfig';
import subjectCatalog from '../../data/subjectCatalog.json';

const ACADEMIC_YEARS = ['2026–2027', '2025–2026', '2027–2028'];
const STUDENT_YEARS = ['Second Year', 'Third Year', 'Fourth Year'];
const SEMESTER_OPTIONS = [
  { num: 3, year: 'Second Year', type: 'Odd Semester', label: 'Semester 3 (2nd Year - Odd)' },
  { num: 4, year: 'Second Year', type: 'Even Semester', label: 'Semester 4 (2nd Year - Even)' },
  { num: 5, year: 'Third Year', type: 'Odd Semester', label: 'Semester 5 (3rd Year - Odd)' },
  { num: 6, year: 'Third Year', type: 'Even Semester', label: 'Semester 6 (3rd Year - Even)' },
  { num: 7, year: 'Fourth Year', type: 'Odd Semester', label: 'Semester 7 (4th Year - Odd)' },
  { num: 8, year: 'Fourth Year', type: 'Even Semester', label: 'Semester 8 (4th Year - Even)' },
];
type CatalogSubject = { department: string; semester: number; code: string; name: string; credits: string; courseType: string; elective: boolean };
const SUBJECT_CATALOG = subjectCatalog as CatalogSubject[];
const CREDIT_OPTIONS = ['4', '3', '2', '1', '0'];

const COURSE_TYPES = [
  'Theory',
  'Laboratory',
  'Integrated',
  'Professional Elective',
  'Open Elective',
  'AEC',
  'ESC',
];

export const DeptSubjectAllocationView: React.FC = () => {
  const {
    activeDepartmentId,
    activeDepartmentCode,
    deptSubjects,
    departmentFaculty,
    subjectAllocations,
    addDeptSubject,
    updateDeptSubject,
    deleteDeptSubject,
    updateDeptSubjectAllocation,
    autoAllocateDeptSubjects,
    syncStatus,
    isBackendConnected,
    backendSyncError,
    refreshBackendData,
  } = useWorkflow();

  // Selectors
  const [selectedAcademicYear, setSelectedAcademicYear] = useState('2026–2027');
  const [selectedSemester, setSelectedSemester] = useState('Odd Semester');
  const [selectedStudentYear, setSelectedStudentYear] = useState('Second Year');
  const [selectedSection, setSelectedSection] = useState('Section A');

  // Dynamic sections
  const [sections, setSections] = useState<string[]>([]);
  useEffect(() => {
    setSections(getDepartmentSectionNames(activeDepartmentCode, selectedStudentYear));
    setSelectedSection('Section A');
  }, [activeDepartmentCode, selectedStudentYear]);
  const [showAddSectionModal, setShowAddSectionModal] = useState(false);
  const [newSectionName, setNewSectionName] = useState('');

  // Status notification message
  const [notificationMsg, setNotificationMsg] = useState<{ type: 'success' | 'info' | 'error'; text: string } | null>(null);
  const [isSaving, setIsSaving] = useState(false);

  const isMountedRef = useRef(true);
  const activeScopeRef = useRef('');
  useEffect(() => {
    isMountedRef.current = true;
    return () => {
      isMountedRef.current = false;
    };
  }, []);

  const currentScopeKey = `${selectedAcademicYear}_${selectedStudentYear}_${selectedSemester}_${selectedSection}`;
  activeScopeRef.current = currentScopeKey;
  const canPersistToBackend =
    isBackendConnected === true &&
    syncStatus !== 'loading' &&
    syncStatus !== 'error' &&
    Boolean(activeDepartmentId);

  // Subject Entry / Edit Form State
  const [editingSubjectId, setEditingSubjectId] = useState<string | null>(null);
  const [formTitle, setFormTitle] = useState('');
  const [formCode, setFormCode] = useState('');
  const [formLtp, setFormLtp] = useState('3:0:0');
  const [formType, setFormType] = useState('Theory');
  const [formCredits, setFormCredits] = useState<string | number>('3');
  const [formFaculty, setFormFaculty] = useState<string>('');
  const [formError, setFormError] = useState('');
  const [selectedCatalogSubjectId, setSelectedCatalogSubjectId] = useState('');

  // Active faculty eligible for this student year
  const eligibleFaculty = useMemo(() => {
    return departmentFaculty.filter(
      (f) => f.accountStatus === 'Active' && f.eligibleYears.includes(selectedStudentYear)
    );
  }, [departmentFaculty, selectedStudentYear]);

  // Default faculty selection when eligibleFaculty updates
  useEffect(() => {
    if (!formFaculty && eligibleFaculty.length > 0) {
      setFormFaculty(eligibleFaculty[0].name);
    }
  }, [eligibleFaculty, formFaculty]);

  // Add Section handler
  const handleAddSection = () => {
    const trimmed = newSectionName.trim();
    if (!trimmed) return;
    if (!sections.includes(trimmed)) {
      setSections([...sections, trimmed]);
      setSelectedSection(trimmed);
      setNotificationMsg({ type: 'success', text: `Section "${trimmed}" added successfully.` });
    }
    setNewSectionName('');
    setShowAddSectionModal(false);
  };

  // Selected numeric semester (3 to 8)
  const selectedSemesterNum = useMemo(() => {
    if (selectedStudentYear === 'Second Year') return selectedSemester === 'Even Semester' ? 4 : 3;
    if (selectedStudentYear === 'Third Year') return selectedSemester === 'Even Semester' ? 6 : 5;
    if (selectedStudentYear === 'Fourth Year') return selectedSemester === 'Even Semester' ? 8 : 7;
    return 3;
  }, [selectedStudentYear, selectedSemester]);

  const catalogDepartment = (activeDepartmentCode || '').toUpperCase().replace(/[^A-Z]/g, '');
  const catalogOptions = useMemo(() => {
    const departmentKey = catalogDepartment === 'AIDS' ? 'AIDS' : catalogDepartment === 'AIML' ? 'AIML' : catalogDepartment;
    return SUBJECT_CATALOG.filter((subject) => subject.department === departmentKey && subject.semester === selectedSemesterNum);
  }, [catalogDepartment, selectedSemesterNum]);

  const handleCatalogSubjectChange = (code: string) => {
    const selected = catalogOptions.find((subject) => subject.code === code);
    if (!selected) {
      setFormCode('');
      return;
    }
    setFormCode(selected.code);
    setFormTitle(selected.name);
    const type = selected.courseType.toUpperCase();
    if (type.includes('IPCC')) handleTypeChange('Integrated');
    else if (type.includes('PCCL') || type.includes('LAB')) handleTypeChange('Laboratory');
    else if (type.includes('PEC')) handleTypeChange('Professional Elective');
    else if (type.includes('OEC') || type.includes('POEC')) handleTypeChange('Open Elective');
    else handleTypeChange('Theory');
    if (CREDIT_OPTIONS.includes(selected.credits)) setFormCredits(selected.credits);
  };

  const handleSemesterOptionChange = (num: number) => {
    const opt = SEMESTER_OPTIONS.find((o) => o.num === num);
    if (opt) {
      setSelectedStudentYear(opt.year);
      setSelectedSemester(opt.type);
    }
  };

  // Filter applicable subjects for current selection and overlay section-specific saved allocations
  const filteredSubjects = useMemo(() => {
    if (!activeDepartmentId) return [];
    return deptSubjects
      .filter((s) => {
        if (s.semesterNumber !== undefined) {
          return s.semesterNumber === selectedSemesterNum;
        }
        return s.studentYear === selectedStudentYear && s.semester === selectedSemester;
      })
      .map((s) => ({
        ...s,
        assignedFaculty: resolveSectionAllocation(
          subjectAllocations,
          s.id,
          s.courseCode || '',
          selectedAcademicYear,
          selectedSemester,
          selectedSection
        ),
      }));
  }, [activeDepartmentId, deptSubjects, subjectAllocations, selectedAcademicYear, selectedStudentYear, selectedSemester, selectedSection, selectedSemesterNum]);

  // Select an existing saved subject to edit its catalogue details
  const handleCatalogSubjectSelect = (subjectId: string) => {
    if (!subjectId) {
      handleCancelEdit();
      return;
    }

    const subject = filteredSubjects.find((s) => s.id === subjectId);
    if (!subject) return;

    setSelectedCatalogSubjectId(subject.id);
    setEditingSubjectId(subject.id);
    setFormTitle(subject.courseTitle);
    setFormCode(subject.courseCode || '');
    setFormLtp(
      subject.ltp ||
        (subject.type?.toLowerCase().includes('lab') ? '0:0:2' : '3:0:0')
    );
    setFormType(subject.type || 'Theory');
    setFormCredits(
      String(Number(subject.credits) === 1.5 ? 1 : subject.credits ?? 3)
    );
    setFormFaculty(
      subject.assignedFaculty && subject.assignedFaculty !== 'Unassigned'
        ? subject.assignedFaculty
        : eligibleFaculty[0]?.name || ''
    );
    setFormError('');
  };

  // Synchronized Allocated Table vs Unallocated Subject Tray
  const allocatedSubjects = useMemo(() => {
    return filteredSubjects.filter(
      (s) => Boolean(s.assignedFaculty && s.assignedFaculty.trim() && s.assignedFaculty !== 'Unassigned')
    );
  }, [filteredSubjects]);

  const unallocatedSubjects = useMemo(() => {
    return filteredSubjects.filter(
      (s) => !s.assignedFaculty || !s.assignedFaculty.trim() || s.assignedFaculty === 'Unassigned'
    );
  }, [filteredSubjects]);

  // Handle Type Change with sensible defaults
  const handleTypeChange = (newType: string) => {
    setFormType(newType);
    if (newType.toLowerCase().includes('lab')) {
      setFormLtp('0:0:2');
      setFormCredits('1');
    } else if (newType.toLowerCase().includes('integrated')) {
      setFormLtp('3:0:2');
      setFormCredits('4');
    } else {
      setFormLtp('3:0:0');
      setFormCredits('3');
    }
    };

  // Handle Save / Add / Update Subject
  const handleSaveSubject = async (e: React.FormEvent) => {
    e.preventDefault();
    if (!formTitle.trim()) {
      setFormError('Subject Name / Course Name is required.');
      return;
    }
    if (!formLtp.trim()) {
      setFormError('L:T:P ratio is required (e.g. 3:0:0).');
      return;
    }
    if (formCredits === '' || formCredits === undefined || formCredits === null) {
      setFormError('Credits value is required.');
      return;
    }
    if (!eligibleFaculty.some((faculty) => faculty.name === formFaculty.trim())) {
      setFormError('Please type and select a registered active faculty member from the suggestions.');
      return;
    }

    const semNum =
      selectedStudentYear === 'Second Year'
        ? selectedSemester === 'Odd Semester'
          ? '3rd Sem'
          : '4th Sem'
        : selectedStudentYear === 'Third Year'
        ? selectedSemester === 'Odd Semester'
          ? '5th Sem'
          : '6th Sem'
        : selectedSemester === 'Odd Semester'
        ? '7th Sem'
        : '8th Sem';

    const hrs = formType.toLowerCase().includes('lab')
      ? 2
      : formType.toLowerCase().includes('integrated')
      ? 5
      : 3;

    if (!canPersistToBackend) {
      setFormError('Cannot save subject allocation: backend synchronization is pending or failed.');
      return;
    }

    const initiatedScope = currentScopeKey;
    setIsSaving(true);
    setFormError('');

    try {
      if (editingSubjectId) {
        await updateDeptSubject(
          editingSubjectId,
          {
            courseTitle: formTitle.trim(),
            courseCode: formCode.trim() || undefined,
            ltp: formLtp.trim(),
            credits: formCredits,
            type: formType,
            assignedFaculty: formFaculty,
            hoursPerWeek: hrs,
          },
          { academicYear: selectedAcademicYear, section: selectedSection }
        );
        if (!isMountedRef.current || activeScopeRef.current !== initiatedScope) return;
        setNotificationMsg({ type: 'success', text: `Updated course "${formTitle.trim()}" and saved allocation to Firestore.` });
        setEditingSubjectId(null);
      } else {
        await addDeptSubject(
          {
            courseTitle: formTitle.trim(),
            courseCode: formCode.trim() || undefined,
            ltp: formLtp.trim(),
            credits: formCredits,
            studentYear: selectedStudentYear as 'Second Year' | 'Third Year' | 'Fourth Year',
            semester: selectedSemester as 'Odd Semester' | 'Even Semester',
            semNumber: semNum,
            type: formType,
            hoursPerWeek: hrs,
            venue: '',
            assignedFaculty: formFaculty,
            preferenceMatch: 'Administrative Allocation',
          },
          { academicYear: selectedAcademicYear, section: selectedSection }
        );
        if (!isMountedRef.current || activeScopeRef.current !== initiatedScope) return;
        setNotificationMsg({ type: 'success', text: `Added course "${formTitle.trim()}" and saved allocation to Firestore.` });
      }

      setFormTitle('');
      setFormCode('');
      setFormType('Theory');
      setFormLtp('3:0:0');
      setFormCredits('3');
      setSelectedCatalogSubjectId('');
      setFormError('');
      setTimeout(() => {
        if (isMountedRef.current) setNotificationMsg(null);
      }, 5000);
    } catch (err: any) {
      if (isMountedRef.current) {
        setFormError(`Failed to save to Firestore: ${err?.message || 'Backend error'}. Unsaved changes preserved.`);
      }
    } finally {
      if (isMountedRef.current) {
        setIsSaving(false);
      }
    }
  };

  const handleEditSubject = (sub: DeptSubjectItem) => {
    setSelectedCatalogSubjectId(sub.id);
    setEditingSubjectId(sub.id);
    setFormTitle(sub.courseTitle);
    setFormCode(sub.courseCode || '');
    setFormLtp(sub.ltp || (sub.type?.toLowerCase().includes('lab') ? '0:0:2' : '3:0:0'));
    setFormType(sub.type || 'Theory');
    setFormCredits(
      sub.credits !== undefined && sub.credits !== null
        ? (String(sub.credits) === '1.5' ? '1' : String(sub.credits))
        : sub.type?.toLowerCase().includes('lab')
        ? '1'
        : '3'
    );
    setFormFaculty(sub.assignedFaculty || '');
    setFormError('');
  };

  const handleCancelEdit = () => {
    setSelectedCatalogSubjectId('');
    setEditingSubjectId(null);
    setFormTitle('');
    setFormCode('');
    setFormType('Theory');
    setFormLtp('3:0:0');
    setFormCredits('3');
    setFormError('');
  };

  const handleDeleteSubject = async (id: string, name: string) => {
    if (!canPersistToBackend) {
      setNotificationMsg({ type: 'error', text: 'Cannot delete subject: backend synchronization is pending or failed.' });
      return;
    }
    if (window.confirm(`Are you sure you want to delete course "${name}"?`)) {
      setIsSaving(true);
      try {
        await deleteDeptSubject(id);
        if (!isMountedRef.current) return;
        if (editingSubjectId === id) {
          handleCancelEdit();
        }
        setNotificationMsg({ type: 'info', text: `Deleted course "${name}" from Firestore.` });
        setTimeout(() => {
          if (isMountedRef.current) setNotificationMsg(null);
        }, 4000);
      } catch (err: any) {
        if (isMountedRef.current) {
          setNotificationMsg({ type: 'error', text: `Failed to delete course: ${err?.message || 'Backend error'}.` });
        }
      } finally {
        if (isMountedRef.current) {
          setIsSaving(false);
        }
      }
    }
  };

  // Handle Auto-Allocation
  const handleRunAutoAllocation = async () => {
    if (!canPersistToBackend) {
      setNotificationMsg({ type: 'error', text: 'Cannot run allocation: backend synchronization is pending or failed.' });
      return;
    }
    const initiatedScope = currentScopeKey;
    setIsSaving(true);
    try {
      await autoAllocateDeptSubjects(selectedAcademicYear, selectedSemester, selectedStudentYear, selectedSection);
      if (!isMountedRef.current || activeScopeRef.current !== initiatedScope) return;
      setNotificationMsg({
        type: 'success',
        text: `Saved faculty allocations to Firestore for ${selectedStudentYear} (${selectedSemester}, ${selectedSection}).`,
      });
      setTimeout(() => {
        if (isMountedRef.current) setNotificationMsg(null);
      }, 6000);
    } catch (err: any) {
      if (isMountedRef.current && activeScopeRef.current === initiatedScope) {
        setNotificationMsg({
          type: 'error',
          text: `Failed to persist auto-allocations: ${err?.message || 'Backend error'}.`,
        });
      }
    } finally {
      if (isMountedRef.current) {
        setIsSaving(false);
      }
    }
  };

  // Helper to determine preference match badge for manual selection
  const handleFacultyChange = async (subjectId: string, facultyName: string, subjectCode?: string) => {
    if (!canPersistToBackend) {
      setNotificationMsg({ type: 'error', text: 'Cannot save faculty assignment: backend synchronization is pending or failed.' });
      return;
    }
    const initiatedScope = currentScopeKey;
    const fac = departmentFaculty.find((f) => f.name === facultyName);
    let match: DeptSubjectItem['preferenceMatch'] = 'Administrative Allocation';
    if (fac && subjectCode) {
      const p1 = fac.preferences.find((p) => p.priority === 1 && p.subjectCode === subjectCode);
      const p2 = fac.preferences.find((p) => p.priority === 2 && p.subjectCode === subjectCode);
      const p3 = fac.preferences.find((p) => p.priority === 3 && p.subjectCode === subjectCode);
      if (p1) match = 'Priority 1';
      else if (p2) match = 'Priority 2';
      else if (p3) match = 'Priority 3';
    }
    setIsSaving(true);
    try {
      await updateDeptSubjectAllocation(subjectId, facultyName, match, {
        academicYear: selectedAcademicYear,
        semester: selectedSemester,
        studentYear: selectedStudentYear,
        section: selectedSection,
      });
      if (!isMountedRef.current || activeScopeRef.current !== initiatedScope) return;
      setNotificationMsg({
        type: 'success',
        text: `Assigned "${facultyName}" for ${selectedSection} and persisted to Firestore.`,
      });
      setTimeout(() => {
        if (isMountedRef.current) setNotificationMsg(null);
      }, 4000);
    } catch (err: any) {
      if (isMountedRef.current && activeScopeRef.current === initiatedScope) {
        setNotificationMsg({
          type: 'error',
          text: `Failed to save faculty assignment: ${err?.message || 'Backend error'}.`,
        });
      }
    } finally {
      if (isMountedRef.current) {
        setIsSaving(false);
      }
    }
  };

  return (
    <div className="space-y-4 animate-fade-in text-ink">
      {/* Backend Synchronization Status Banner */}
      {syncStatus === 'loading' && (
        <div className="px-4 py-2.5 rounded-card border border-border-beige bg-canvas-paper text-xs text-ink-muted flex items-center gap-2">
          <Loader2 className="w-3.5 h-3.5 animate-spin text-primary flex-shrink-0" />
          <span>Synchronizing subjects and allocations with Firestore...</span>
        </div>
      )}
      {syncStatus === 'error' && (
        <div className="px-4 py-2.5 rounded-card border border-rose-300 bg-rose-50 text-xs text-rose-900 flex items-center justify-between gap-3">
          <div className="flex items-center gap-2">
            <AlertTriangle className="w-4 h-4 text-rose-700 flex-shrink-0" />
            <span>
              <strong>Backend sync failed:</strong> {backendSyncError || 'Unable to reach FastAPI server.'} Allocation saving is disabled.
            </span>
          </div>
          <button
            type="button"
            onClick={() => void refreshBackendData()}
            className="px-2.5 py-1 rounded bg-white border border-rose-300 text-rose-900 font-semibold hover:bg-rose-100 flex-shrink-0"
          >
            Retry Sync
          </button>
        </div>
      )}

      {/* Selector Card (Matches Dean layout) */}
      <div className="p-3.5 sm:p-4 bg-surface rounded-card border border-border-beige shadow-crisp space-y-3">
        <div className="flex flex-col sm:flex-row sm:items-center justify-between gap-3 pb-2.5 border-b border-border-beige">
          <div>
            <div className="flex items-center gap-2 mb-0.5">
              <span className="text-[10px] font-mono uppercase tracking-wider text-ink-light">
                Department Course Allocation
              </span>
              <span className="px-2 py-0.5 rounded text-[10px] font-mono font-semibold uppercase tracking-wider bg-primary-subtle text-primary border border-primary/20">
                {activeDepartmentCode ? `${activeDepartmentCode} Curriculum` : 'Department Unresolved'}
              </span>
            </div>
            <h2 className="font-headline text-xl sm:text-2xl font-semibold text-primary">
              Subject Allocation Engine
            </h2>
            {!activeDepartmentId && syncStatus !== 'loading' && (
              <div className="mt-2 px-3 py-2 rounded border border-amber-300 bg-amber-50 text-amber-900 text-xs flex items-center gap-2">
                <AlertTriangle className="w-4 h-4 text-amber-700 flex-shrink-0" />
                <span>
                  No department scope is assigned to this coordinator session. Subject & allocation actions are disabled to prevent cross-department data leaks.
                </span>
              </div>
            )}
            
          </div>

          <button
            type="button"
            onClick={handleRunAutoAllocation}
            disabled={isSaving || !canPersistToBackend}
            className={`inline-flex items-center gap-1.5 px-3.5 py-1.5 text-xs font-semibold rounded shadow-crisp transition-colors flex-shrink-0 ${
              isSaving || !canPersistToBackend
                ? 'bg-canvas-muted text-ink-light cursor-not-allowed'
                : 'bg-primary hover:bg-primary-hover text-white'
            }`}
          >
            {isSaving ? <Loader2 className="w-3.5 h-3.5 animate-spin" /> : <Wand2 className="w-3.5 h-3.5" />}
            <span>{isSaving ? 'Saving Allocations...' : 'Generate Initial Allocations'}</span>
          </button>
        </div>

        {/* 4 Selectors Grid */}
        <div className="grid grid-cols-1 sm:grid-cols-2 md:grid-cols-4 gap-2.5 pt-0.5">
          {/* Academic Year */}
          <div>
            <label className="block text-[10px] font-mono uppercase tracking-wider text-ink-muted mb-0.5 font-semibold">
              Academic Year
            </label>
            <select
              value={selectedAcademicYear}
              onChange={(e) => setSelectedAcademicYear(e.target.value)}
              className="w-full px-2.5 py-1 text-xs bg-canvas rounded border border-border-beige text-ink font-semibold focus:outline-none focus:border-primary"
            >
              {ACADEMIC_YEARS.map((yr) => (
                <option key={yr} value={yr}>
                  {yr}
                </option>
              ))}
            </select>
          </div>

          {/* Semester Selector */}
          <div>
            <label className="block text-[10px] font-mono uppercase tracking-wider text-ink-muted mb-0.5 font-semibold">
              Semester
            </label>
            <select
              value={selectedSemesterNum}
              onChange={(e) => handleSemesterOptionChange(parseInt(e.target.value, 10))}
              className="w-full px-2.5 py-1 text-xs bg-canvas rounded border border-border-beige text-ink font-semibold focus:outline-none focus:border-primary"
            >
              {SEMESTER_OPTIONS.map((opt) => (
                <option key={opt.num} value={opt.num}>
                  {opt.label}
                </option>
              ))}
            </select>
          </div>

          {/* Student Year (Synced with Semester) */}
          <div>
            <label className="block text-[10px] font-mono uppercase tracking-wider text-ink-muted mb-0.5 font-semibold">
              Student Year
            </label>
            <select
              value={selectedStudentYear}
              onChange={(e) => {
                const newYr = e.target.value;
                setSelectedStudentYear(newYr);
              }}
              className="w-full px-2.5 py-1 text-xs bg-canvas rounded border border-border-beige text-ink font-semibold focus:outline-none focus:border-primary"
            >
              {STUDENT_YEARS.map((yr) => (
                <option key={yr} value={yr}>
                  {yr}
                </option>
              ))}
            </select>
          </div>

          {/* Section (Dynamic + Add option) */}
          <div>
            <div className="flex items-center justify-between mb-0.5">
              <label className="block text-[10px] font-mono uppercase tracking-wider text-ink-muted font-semibold">
                Section
              </label>
              <button
                type="button"
                onClick={() => setShowAddSectionModal(true)}
                className="text-[10px] text-primary hover:underline font-semibold flex items-center gap-0.5"
              >
                <Plus className="w-3 h-3" /> Add Section
              </button>
            </div>
            <select
              value={selectedSection}
              onChange={(e) => setSelectedSection(e.target.value)}
              className="w-full px-2.5 py-1 text-xs bg-canvas rounded border border-border-beige text-ink font-semibold focus:outline-none focus:border-primary"
            >
              {sections.map((sec) => (
                <option key={sec} value={sec}>
                  {sec}
                </option>
              ))}
            </select>
          </div>
        </div>
      </div>

      {notificationMsg && (
        <div
          className={`p-3 rounded-card text-xs flex items-center gap-2 border ${
            notificationMsg.type === 'error'
              ? 'bg-rose-50 border-rose-300 text-rose-950'
              : 'bg-emerald-50 border-emerald-300 text-emerald-950'
          }`}
        >
          {notificationMsg.type === 'error' ? (
            <AlertTriangle className="w-4 h-4 text-rose-700 flex-shrink-0" />
          ) : (
            <CheckCircle2 className="w-4 h-4 text-emerald-700 flex-shrink-0" />
          )}
          <span>{notificationMsg.text}</span>
        </div>
      )}

      {/* Subject Entry Section (Required for Automatic Timetable Generator) */}
      <div className="p-3.5 sm:p-4 bg-surface rounded-card border border-border-beige shadow-crisp space-y-3">
        <div className="flex items-center justify-between pb-2 border-b border-border-beige">
          <div className="flex items-center gap-2">
            <BookOpen className="w-4 h-4 text-primary" />
            <h3 className="font-headline text-sm sm:text-base font-semibold text-primary">
              {editingSubjectId ? 'Edit Department Course' : 'Add Subject / Course for Timetable Generation'}
            </h3>
          </div>
          {editingSubjectId && (
            <button
              type="button"
              onClick={handleCancelEdit}
              className="inline-flex items-center gap-1 text-[11px] font-medium text-ink-muted hover:text-ink px-2 py-0.5 rounded border border-border-beige"
            >
              <RotateCcw className="w-3 h-3" />
              Cancel Edit
            </button>
          )}
        </div>

        {formError && (
          <div className="p-2.5 bg-rose-50 border border-rose-200 rounded text-xs text-rose-900 flex items-center gap-2">
            <AlertCircle className="w-4 h-4 text-rose-600 flex-shrink-0" />
            <span>{formError}</span>
          </div>
        )}

        <form onSubmit={handleSaveSubject} className="space-y-3">
          <div className="rounded border border-border-beige bg-canvas-paper p-2.5">
            <label className="block text-[10px] font-mono uppercase tracking-wider text-ink-muted mb-1 font-semibold">
              Select Existing Saved Subject to Edit
            </label>
            <select
              value={selectedCatalogSubjectId}
              onChange={(e) => handleCatalogSubjectSelect(e.target.value)}
              disabled={!canPersistToBackend || isSaving}
              className="w-full px-2.5 py-2 text-xs bg-canvas rounded border border-border-beige text-ink font-semibold focus:outline-none focus:border-primary"
            >
              <option value="">Add a New Subject</option>
              {filteredSubjects.map((subject) => (
                <option key={subject.id} value={subject.id}>
                  {subject.courseCode ? `${subject.courseCode} — ` : ''}
                  {subject.courseTitle} ({subject.type})
                </option>
              ))}
            </select>
            
          </div>
          <div className="rounded border border-border-beige bg-canvas-paper p-2.5">
            <label className="block text-[10px] font-mono uppercase tracking-wider text-ink-muted mb-1 font-semibold">
              Select Subject from {activeDepartmentCode || 'Department'} — Semester {selectedSemesterNum}
            </label>
            <select
              value={catalogOptions.some((subject) => subject.code === formCode) ? formCode : ''}
              onChange={(e) => handleCatalogSubjectChange(e.target.value)}
              className="w-full px-2.5 py-2 text-xs bg-canvas rounded border border-border-beige text-ink font-semibold focus:outline-none focus:border-primary"
            >
              <option value="">Choose a subject (or enter a custom subject below)</option>
              {catalogOptions.map((subject) => (
                <option key={`${subject.semester}-${subject.code}`} value={subject.code}>
                  {subject.name} — {subject.code}{subject.elective ? ' (Elective)' : ''}
                </option>
              ))}
                       </select>
          </div>

          <div className="grid grid-cols-1 sm:grid-cols-2 md:grid-cols-3 lg:grid-cols-6 gap-2.5">
            {/* Field 1: Subject Name / Course Name (Required) */}
            <div className="lg:col-span-2">
              <label className="block text-[10px] font-mono uppercase tracking-wider text-ink-muted mb-0.5 font-semibold">
                Course Name <span className="text-crimson">*</span>
              </label>
              <input
                type="text"
                value={formTitle}
                onChange={(e) => setFormTitle(e.target.value)}
                placeholder="Enter Subject / Course Name"
                className="w-full px-2.5 py-1.5 text-xs bg-canvas rounded border border-border-beige text-ink font-medium focus:outline-none focus:border-primary"
                required
              />
            </div>

            {/* Field 2: Subject Code / Course Code (Strictly Optional) */}
            <div>
              <label className="block text-[10px] font-mono uppercase tracking-wider text-ink-muted mb-0.5 font-semibold">
                Course Code <span className="text-ink-light font-normal">(Optional)</span>
              </label>
              <input
                type="text"
                value={formCode}
                onChange={(e) => setFormCode(e.target.value)}
                placeholder="e.g. 21CS61 (Leave blank if not assigned)"
                className="w-full px-2.5 py-1.5 text-xs bg-canvas rounded border border-border-beige text-ink font-mono focus:outline-none focus:border-primary"
              />
            </div>

            {/* Field 3: L:T:P (Required) */}
            <div>
              <label className="block text-[10px] font-mono uppercase tracking-wider text-ink-muted mb-0.5 font-semibold">
                L:T:P <span className="text-crimson">*</span>
              </label>
              <input
                type="text"
                value={formLtp}
                onChange={(e) => setFormLtp(e.target.value)}
                placeholder="e.g. 3:0:0 or 0:0:2"
                className="w-full px-2.5 py-1.5 text-xs bg-canvas rounded border border-border-beige text-ink font-mono font-semibold focus:outline-none focus:border-primary"
                required
              />
            </div>

            {/* Field 4: Course Type (Required) */}
            <div>
              <label className="block text-[10px] font-mono uppercase tracking-wider text-ink-muted mb-0.5 font-semibold">
                Course Type <span className="text-crimson">*</span>
              </label>
              <select
                value={formType}
                onChange={(e) => handleTypeChange(e.target.value)}
                className="w-full px-2.5 py-1.5 text-xs bg-canvas rounded border border-border-beige text-ink font-semibold focus:outline-none focus:border-primary"
                required
              >
                {COURSE_TYPES.map((t) => (
                  <option key={t} value={t}>
                    {t}
                  </option>
                ))}
              </select>
            </div>

            {/* Field 5: Credits (Required) */}
            <div>
              <label className="block text-[10px] font-mono uppercase tracking-wider text-ink-muted mb-0.5 font-semibold">
                Credits <span className="text-crimson">*</span>
              </label>
              <select
                value={String(formCredits)}
                onChange={(e) => setFormCredits(e.target.value)}
                className="w-full px-2.5 py-1.5 text-xs bg-canvas rounded border border-border-beige text-ink font-mono font-semibold focus:outline-none focus:border-primary"
                required
              >
                {CREDIT_OPTIONS.map((credit) => <option key={credit} value={credit}>{credit}</option>)}
              </select>
            </div>
          </div>

          <div className="grid grid-cols-1 sm:grid-cols-2 md:grid-cols-3 gap-2.5 items-end">
            {/* Field 6: Name of Faculty Member (Required) */}
            <div className="md:col-span-2">
              <label className="block text-[10px] font-mono uppercase tracking-wider text-ink-muted mb-0.5 font-semibold">
                Name of Faculty Member <span className="text-crimson">*</span>
              </label>
              <input
                list="department-faculty-options"
                value={formFaculty}
                onChange={(e) => setFormFaculty(e.target.value)}
                placeholder="Type to search faculty name"
                className="w-full px-2.5 py-1.5 text-xs bg-canvas rounded border border-border-beige text-ink font-semibold focus:outline-none focus:border-primary"
                required
              />
              <datalist id="department-faculty-options">
                {departmentFaculty.filter((f) => f.accountStatus === 'Active').map((fac) => (
                  <option key={fac.id} value={fac.name}>{fac.designation} — {fac.department}</option>
                ))}
              </datalist>
            </div>

            <div className="flex items-center gap-2">
              <button
                type="submit"
                className="w-full inline-flex items-center justify-center gap-1.5 px-4 py-1.5 text-xs font-semibold rounded bg-primary hover:bg-primary-hover text-white shadow-crisp transition-colors"
              >
                <Plus className="w-3.5 h-3.5" />
                <span>{editingSubjectId ? 'Update Subject' : 'Save Subject'}</span>
              </button>
              {editingSubjectId && (
                <button
                  type="button"
                  onClick={handleCancelEdit}
                  className="px-3 py-1.5 text-xs font-semibold rounded bg-canvas-muted text-ink border border-border-beige hover:bg-canvas transition-colors"
                >
                  Cancel
                </button>
              )}
            </div>
          </div>
        </form>
      </div>

      {/* Allocated Subjects Table */}
      <div className="bg-surface rounded-card border border-border-beige shadow-crisp overflow-hidden text-xs">
        <div className="py-2.5 px-3.5 bg-canvas-muted border-b border-border-beige flex items-center justify-between">
          <div className="flex items-center gap-2">
            <Layers className="w-4 h-4 text-primary" />
            <h3 className="font-headline text-sm sm:text-base font-semibold text-primary">
              Allocated Subjects &amp; Assigned Faculty — Semester {selectedSemesterNum} ({selectedSection})
            </h3>
          </div>
          <span className="text-[10px] font-mono text-ink-muted">
            {allocatedSubjects.length} Courses Allocated
          </span>
        </div>

        <div className="overflow-x-auto">
          <table className="w-full text-left border-collapse">
            <thead>
              <tr className="bg-canvas-paper border-b border-border-subtle text-[11px] font-mono uppercase tracking-wider text-ink-light">
                <th className="py-2.5 px-3">Course Code &amp; Title</th>
                <th className="py-2.5 px-3 text-center">L:T:P</th>
                <th className="py-2.5 px-3">Type</th>
                <th className="py-2.5 px-3 text-center">Credit</th>
                <th className="py-2.5 px-3 text-center">Hrs/Wk</th>
                <th className="py-2.5 px-3 min-w-[200px]">Assigned Faculty</th>
                <th className="py-2.5 px-3 text-center">Preference Match</th>
                <th className="py-2.5 px-3 text-center">Workload Impact</th>
                <th className="py-2.5 px-3 text-center w-24">Actions</th>
              </tr>
            </thead>
            <tbody className="divide-y divide-border-subtle">
              {allocatedSubjects.length === 0 ? (
                <tr>
                  <td colSpan={9} className="p-8 text-center text-ink-muted">
                    No allocated subjects yet for Semester {selectedSemesterNum} ({selectedSection}). Assign faculty to courses in the Subject Tray below or add new subjects using the form above.
                  </td>
                </tr>
              ) : (
                allocatedSubjects.map((sub) => {
                  const assignedFac = departmentFaculty.find((f) => f.name === sub.assignedFaculty);
                  const teachingHrs = assignedFac ? assignedFac.theoryHours + assignedFac.labHours : 0;
                  const duties = assignedFac ? assignedFac.additionalDuties.reduce((a, b) => a + b.hours, 0) : 0;
                  const totalFacLoad = assignedFac ? teachingHrs + assignedFac.basicScienceHours + duties : 0;

                  return (
                    <tr key={sub.id} className="hover:bg-canvas-muted/20 transition-colors">
                      {/* Course Code & Title */}
                      <td className="py-2.5 px-3">
                        {sub.courseCode && sub.courseCode.trim() !== '' && (
                          <span className="font-mono font-bold text-primary block">{sub.courseCode}</span>
                        )}
                        <span className="text-ink font-medium">{sub.courseTitle}</span>
                      </td>

                      {/* L:T:P */}
                      <td className="py-2.5 px-3 text-center font-mono text-[11px] text-ink-muted">
                        {sub.ltp || (sub.type?.toLowerCase().includes('lab') ? '0:0:2' : '3:0:0')}
                      </td>

                      {/* Type */}
                      <td className="py-2.5 px-3">
                        <span className="inline-block px-1.5 py-0.5 rounded text-[10px] font-mono bg-canvas-muted text-ink-muted">
                          {sub.type}
                        </span>
                      </td>

                      {/* Credits */}
                      <td className="py-2.5 px-3 text-center font-mono font-bold text-primary">
                        {sub.credits !== undefined && sub.credits !== null
                          ? sub.credits
                          : sub.type?.toLowerCase().includes('lab')
                          ? 1.5
                          : 3}
                      </td>

                      {/* Hours */}
                      <td className="py-2.5 px-3 text-center font-mono font-semibold text-ink">
                        {sub.hoursPerWeek}h
                      </td>

                      {/* Assigned Faculty Dropdown */}
                      <td className="py-2.5 px-3">
                        <select
                          value={sub.assignedFaculty}
                          disabled={isSaving || !canPersistToBackend}
                          onChange={(e) => handleFacultyChange(sub.id, e.target.value, sub.courseCode)}
                          className="w-full px-2 py-1 text-xs bg-canvas rounded border border-border-beige text-ink font-semibold focus:outline-none focus:border-primary disabled:opacity-60 disabled:cursor-not-allowed"
                        >
                          <option value="">Unassigned (Return to Tray)</option>
                          {eligibleFaculty.map((fac) => (
                            <option key={fac.id} value={fac.name}>
                              {fac.name} ({fac.designation.split(' ')[0]})
                            </option>
                          ))}
                        </select>
                      </td>

                      {/* Preference Match Indicator */}
                      <td className="py-2.5 px-3 text-center">
                        <span
                          className={`inline-block px-2 py-0.5 rounded text-[10px] font-mono font-semibold uppercase tracking-wider ${
                            sub.preferenceMatch === 'Priority 1'
                              ? 'bg-emerald-100 text-emerald-800 border border-emerald-300'
                              : sub.preferenceMatch === 'Priority 2'
                              ? 'bg-blue-100 text-blue-800 border border-blue-300'
                              : sub.preferenceMatch === 'Priority 3'
                              ? 'bg-purple-100 text-purple-800 border border-purple-300'
                              : 'bg-zinc-100 text-zinc-700 border border-zinc-300'
                          }`}
                        >
                          {sub.preferenceMatch || 'Administrative Allocation'}
                        </span>
                      </td>

                      {/* Workload Impact */}
                      <td className="py-2.5 px-3 text-center font-mono">
                        {assignedFac ? (
                          <div>
                            <span className="font-semibold text-ink">{totalFacLoad} / {assignedFac.maxHours}h</span>
                            <span className="text-[10px] text-ink-light block">
                              {assignedFac.basicScienceHours > 0 ? `(incl. ${assignedFac.basicScienceHours}h 1st Yr)` : ''}
                            </span>
                          </div>
                        ) : (
                          <span className="text-ink-light">—</span>
                        )}
                      </td>

                      {/* Actions */}
                      <td className="py-2.5 px-3 text-center">
                        <div className="flex items-center justify-center gap-1">
                          <button
                            type="button"
                            onClick={() => handleFacultyChange(sub.id, '', sub.courseCode)}
                            className="p-1 text-ink-muted hover:text-amber-600 rounded hover:bg-canvas transition-colors"
                            title="Deallocate (Return to Subject Tray)"
                          >
                            <UserMinus className="w-3.5 h-3.5" />
                          </button>
                          <button
                            type="button"
                            onClick={() => handleEditSubject(sub)}
                            className="p-1 text-ink-muted hover:text-primary rounded hover:bg-canvas transition-colors"
                            title="Edit Course"
                          >
                            <Edit2 className="w-3.5 h-3.5" />
                          </button>
                          <button
                            type="button"
                            onClick={() => handleDeleteSubject(sub.id, sub.courseTitle)}
                            className="p-1 text-ink-muted hover:text-rose-600 rounded hover:bg-canvas transition-colors"
                            title="Delete Course"
                          >
                            <Trash2 className="w-3.5 h-3.5" />
                          </button>
                        </div>
                      </td>
                    </tr>
                  );
                })
              )}
            </tbody>
          </table>
        </div>
      </div>

      {/* Subject Tray: Unallocated Courses for Selected Semester */}
      <div className="bg-surface rounded-card border border-border-beige shadow-crisp p-3.5 space-y-3">
        <div className="flex items-center justify-between pb-2 border-b border-border-beige">
          <div className="flex items-center gap-2">
            <Inbox className="w-4 h-4 text-primary" />
            <h3 className="font-headline text-sm sm:text-base font-semibold text-primary">
              Subject Tray — Unallocated Courses (Semester {selectedSemesterNum})
            </h3>
          </div>
          <span className="text-[10px] font-mono text-ink-muted">
            {unallocatedSubjects.length} Courses Available in Tray
          </span>
        </div>

        {unallocatedSubjects.length === 0 ? (
          <div className="p-4 bg-canvas-muted rounded text-xs text-ink-muted text-center border border-dashed border-border-beige">
            All curriculum subjects for Semester {selectedSemesterNum} ({selectedSection}) are currently allocated to faculty.
          </div>
        ) : (
          <div className="grid grid-cols-1 md:grid-cols-2 lg:grid-cols-3 gap-3">
            {unallocatedSubjects.map((sub) => (
              <div
                key={sub.id}
                className="p-3 bg-canvas-paper rounded border border-border-beige hover:border-primary shadow-crisp-sm flex flex-col justify-between transition-all space-y-2 text-xs"
              >
                <div>
                  <div className="flex items-start justify-between gap-2">
                    {sub.courseCode ? (
                      <span className="font-mono font-bold text-primary text-xs bg-primary-subtle px-2 py-0.5 rounded">
                        {sub.courseCode}
                      </span>
                    ) : (
                      <span className="text-[10px] font-mono px-2 py-0.5 rounded bg-canvas-muted text-ink-muted">
                        {sub.type}
                      </span>
                    )}
                    <span className="text-[10px] font-mono px-1.5 py-0.5 rounded bg-canvas-muted text-ink-muted">
                      {sub.type}
                    </span>
                  </div>
                  <h4 className="font-semibold text-ink mt-1.5 leading-snug" title={sub.courseTitle}>
                    {sub.courseTitle}
                  </h4>
                  <div className="flex items-center gap-2 mt-1 text-[10px] font-mono text-ink-muted">
                    <span>L:T:P: {sub.ltp || (sub.type?.toLowerCase().includes('lab') ? '0:0:2' : '3:0:0')}</span>
                    <span>•</span>
                    <span>Credits: {sub.credits || 3}</span>
                    <span>•</span>
                    <span>{sub.hoursPerWeek}h/wk</span>
                  </div>
                </div>

                <div className="pt-2 border-t border-border-subtle space-y-1.5">
                  <label className="block text-[10px] font-mono uppercase tracking-wider text-ink-light">
                    Allocate to Faculty:
                  </label>
                  <div className="flex items-center gap-1.5">
                    <select
                      value=""
                      disabled={isSaving || !canPersistToBackend}
                      onChange={(e) => {
                        if (e.target.value) {
                          handleFacultyChange(sub.id, e.target.value, sub.courseCode);
                        }
                      }}
                      className="w-full px-2 py-1 text-xs bg-canvas rounded border border-border-beige text-ink font-semibold focus:outline-none focus:border-primary disabled:opacity-60"
                    >
                      <option value="">Select Faculty to Allocate...</option>
                      {eligibleFaculty.map((fac) => (
                        <option key={fac.id} value={fac.name}>
                          {fac.name} ({fac.designation.split(' ')[0]})
                        </option>
                      ))}
                    </select>
                    <button
                      type="button"
                      onClick={() => handleEditSubject(sub)}
                      className="p-1 text-ink-muted hover:text-primary rounded hover:bg-canvas transition-colors flex-shrink-0"
                      title="Edit Course Details"
                    >
                      <Edit2 className="w-3.5 h-3.5" />
                    </button>
                    <button
                      type="button"
                      onClick={() => handleDeleteSubject(sub.id, sub.courseTitle)}
                      className="p-1 text-ink-muted hover:text-rose-600 rounded hover:bg-canvas transition-colors flex-shrink-0"
                      title="Delete Course"
                    >
                      <Trash2 className="w-3.5 h-3.5" />
                    </button>
                  </div>
                </div>
              </div>
            ))}
          </div>
        )}
      </div>

      {/* Add Section Modal */}
      {showAddSectionModal && (
        <div className="fixed inset-0 z-50 flex items-center justify-center p-4 bg-ink/50 backdrop-blur-xs animate-fade-in">
          <div className="bg-surface rounded-card border border-border-beige shadow-crisp max-w-sm w-full p-4 space-y-3">
            <div className="flex items-center justify-between pb-2 border-b border-border-beige">
              <h4 className="font-headline font-semibold text-primary text-sm">
                Add Section to {selectedStudentYear}
              </h4>
              <button
                type="button"
                onClick={() => setShowAddSectionModal(false)}
                className="p-1 text-ink-muted hover:text-ink rounded"
              >
                <X className="w-4 h-4" />
              </button>
            </div>
            <div>
              <label className="block text-[10px] font-mono uppercase tracking-wider text-ink-muted mb-1 font-semibold">
                Section Name
              </label>
              <input
                type="text"
                placeholder="e.g. Section C"
                value={newSectionName}
                onChange={(e) => setNewSectionName(e.target.value)}
                className="w-full px-2.5 py-1.5 text-xs bg-canvas rounded border border-border-beige text-ink font-semibold focus:outline-none focus:border-primary"
              />
            </div>
            <div className="flex justify-end gap-2 pt-2 border-t border-border-beige">
              <button
                type="button"
                onClick={() => setShowAddSectionModal(false)}
                className="px-3 py-1 text-xs rounded border border-border-beige hover:bg-canvas-muted text-ink"
              >
                Cancel
              </button>
              <button
                type="button"
                onClick={handleAddSection}
                className="px-3.5 py-1 text-xs font-semibold rounded bg-primary hover:bg-primary-hover text-white shadow-crisp"
              >
                Add Section
              </button>
            </div>
          </div>
        </div>
      )}
    </div>
  );
};
