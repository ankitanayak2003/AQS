import React, { useState, useEffect, useMemo, useRef } from 'react';
import {
  Save,
  AlertTriangle,
  CheckCircle2,
  Plus,
  Trash2,
  Pencil,
  GripVertical,
  Calendar,
  X,
  Sparkles,
  Loader2,
  Sliders,
} from 'lucide-react';
import { useWorkflow } from '../../context/WorkflowContext';
import { aqsApi } from '../../services/api';
import { useDragAutoScroll } from '../../hooks/useDragAutoScroll';
import { GeneratorCourseTable, GeneratorCourseItem } from '../common/GeneratorCourseTable';
import { TimetableRoomSelector } from '../common/TimetableRoomSelector';
import { ClearTimetableConfirmModal } from '../common/ClearTimetableConfirmModal';
import { NaturalLanguageConstraintManager } from '../common/NaturalLanguageConstraintManager';
import { DownloadPdfButton } from '../common/DownloadPdfButton';
import { getTimetablePdfFilename } from '../../utils/timetablePdfExport';
import {
  BasicScienceSubject,
  BasicSciencePlacement,
  CycleSectionTimetable,
} from '../../data/workflowDemoData';
import { shouldApplyRemotePlacements, categorizeBasicScienceFaculty, mergeConsecutiveLabPlacements, violatesProtectedBreak } from '../../utils/syncIntegrity';

const ACADEMIC_YEARS = ['2026–2027', '2025–2026', '2027–2028'];
const STUDENT_YEARS = ['First Year'];
const SEMESTERS = ['Odd Semester', 'Even Semester'];
const DAYS = ['Monday', 'Tuesday', 'Wednesday', 'Thursday', 'Friday', 'Saturday'] as const;

interface ClashRecord {
  placementId: string;
  day: string;
  startPeriod: number;
  duration: number;
  facultyName: string;
  conflictingCycle: string;
  conflictingSection: string;
  conflictingSubject: string;
  reason: string;
}

interface CycleTimetableEditorProps {
  cycle: 'Chemistry' | 'Physics';
}

export const CycleTimetableEditor: React.FC<CycleTimetableEditorProps> = ({ cycle }) => {
  const otherCycle: 'Chemistry' | 'Physics' = cycle === 'Chemistry' ? 'Physics' : 'Chemistry';

  const {
    physicsSubjects,
    chemistrySubjects,
    physicsSoftConstraints,
    chemistrySoftConstraints,
    physicsSections,
    chemistrySections,
    addCycleSection,
    removeCycleSection,
    cycleTimetables,
    saveCycleTimetable,
    finalizeCycleTimetable,
    reopenCycleTimetable,
    basicScienceFaculty,
    departmentFaculty,
    departments,
    syncStatus,
    isBackendConnected,
    backendSyncError,
    refreshBackendData,
  } = useWorkflow();

  const allAvailableFaculty = useMemo(() => {
    const combined = [...departmentFaculty, ...basicScienceFaculty];
    const uniqueMap = new Map<string, any>();
    for (const f of combined) {
      const trimmed = f.name?.trim();
      if (trimmed && !uniqueMap.has(trimmed)) {
        uniqueMap.set(trimmed, f);
      }
    }
    return Array.from(uniqueMap.values());
  }, [departmentFaculty, basicScienceFaculty]);

  const { basicScienceNames, otherDepartmentNames } = useMemo(() => {
    return categorizeBasicScienceFaculty({
      faculty: allAvailableFaculty,
      departments,
    });
  }, [allAvailableFaculty, departments]);

  const registeredFaculty = useMemo(() => {
    return [...basicScienceNames, ...otherDepartmentNames];
  }, [basicScienceNames, otherDepartmentNames]);

  // Automatic scrolling during timetable drag-and-drop
  useDragAutoScroll();

  // Active cycle data sources
  const subjects = cycle === 'Chemistry' ? chemistrySubjects : physicsSubjects;
  const softConstraints = cycle === 'Chemistry' ? chemistrySoftConstraints : physicsSoftConstraints;
  const sections = cycle === 'Chemistry' ? chemistrySections : physicsSections;

  // Selectors
  const [selectedAcademicYear, setSelectedAcademicYear] = useState('2026–2027');
  const [selectedStudentYear] = useState('First Year');
  const [selectedSemester, setSelectedSemester] = useState('Odd Semester');
  const [selectedSection, setSelectedSection] = useState(sections[0] || 'Section A');

  // Keep section valid when sections list changes
  useEffect(() => {
    if (!sections.includes(selectedSection) && sections.length > 0) {
      setSelectedSection(sections[0]);
    }
  }, [sections, selectedSection]);

  // Section Modal State
  const [showAddSectionModal, setShowAddSectionModal] = useState(false);
  const [isConstraintManagerOpen, setIsConstraintManagerOpen] = useState(false);
  const [newSectionName, setNewSectionName] = useState('');

  // Active composite key
  const timetableKey = `${cycle}_${selectedAcademicYear}_${selectedSemester}_${selectedSection}`;

  // Local Placements and Finalized State
  const [placements, setPlacements] = useState<BasicSciencePlacement[]>([]);
  const [isFinalized, setIsFinalized] = useState(false);
  const [isSaving, setIsSaving] = useState(false);
  const [isGenerating, setIsGenerating] = useState(false);
  const [showClearConfirm, setShowClearConfirm] = useState(false);

  // Status notifications
  const [toastMsg, setToastMsg] = useState<{
    type: 'success' | 'error' | 'info';
    text: string;
  } | null>(null);

  // Clash Detection State
  const [clashes, setClashes] = useState<ClashRecord[]>([]);
  const [hasRunClashCheck, setHasRunClashCheck] = useState(false);

  // Drag-and-Drop Placement Modal
  const [pendingDrop, setPendingDrop] = useState<{
    day: (typeof DAYS)[number];
    startPeriod: number;
    subject: BasicScienceSubject;
  } | null>(null);

  const [modalFaculty, setModalFaculty] = useState<string>('');
  const [modalDuration, setModalDuration] = useState<number>(1);
  const [modalRoom, setModalRoom] = useState<string>('');
  const [modalRoomClash, setModalRoomClash] = useState<string | null>(null);

  // Edit Placement Modal State
  const [editingPlacement, setEditingPlacement] = useState<(BasicSciencePlacement & { batch?: string | null }) | null>(null);
  const [editSubjectId, setEditSubjectId] = useState<string>('');
  const [editFaculty, setEditFaculty] = useState<string>('');
  const [editRoom, setEditRoom] = useState<string>('');
  const [editBatch, setEditBatch] = useState<string>('');
  const [editRoomClash, setEditRoomClash] = useState<string | null>(null);

  // Drag-over styling tracking
  const [dragOverCell, setDragOverCell] = useState<string | null>(null);

  const activeScopeRef = useRef<string>(timetableKey);
  const previousScopeRef = useRef<string | null>(null);
  const isDirtyRef = useRef<boolean>(false);
  const isMountedRef = useRef<boolean>(true);

  useEffect(() => {
    isMountedRef.current = true;
    return () => {
      isMountedRef.current = false;
    };
  }, []);

  // Synchronize when selector changes or when cycleTimetables updates (preserving unsaved local edits)
  useEffect(() => {
    activeScopeRef.current = timetableKey;
    const scopeChanged = previousScopeRef.current !== timetableKey;
    previousScopeRef.current = timetableKey;

    if (scopeChanged) {
      isDirtyRef.current = false;
    }

    if (!scopeChanged && !shouldApplyRemotePlacements({
      currentScopeKey: activeScopeRef.current,
      targetScopeKey: timetableKey,
      isDirty: isDirtyRef.current,
    })) {
      return;
    }

    const existing = cycleTimetables[timetableKey];
    if (existing) {
      setPlacements(existing.placements || []);
      setIsFinalized(
        Boolean(existing.isFinalized) ||
          existing.status === 'FINALIZED' ||
          existing.status === 'PUBLISHED'
      );
    } else {
      setPlacements([]);
      setIsFinalized(false);
    }
    setClashes([]);
    setHasRunClashCheck(false);
  }, [timetableKey, cycleTimetables]);

  // Available subjects for tray palette
  const availableSubjects = useMemo(() => subjects, [subjects]);

  // Course Table Data for Automatic Timetable Generator
  // Strictly includes a subject ONLY if:
  // 1. The subject has actually been added/placed into the currently selected cycle timetable (placements).
  // 2. The subject has a valid, non-empty course code (empty course codes are strictly excluded).
  // 3. The subject belongs to the selected cycle and section.
  // 4. The subject is a valid active subject in the project data model.
  const generatorCourses = useMemo<GeneratorCourseItem[]>(() => {
    if (!placements || placements.length === 0) {
      return [];
    }

    const list: GeneratorCourseItem[] = [];
    const seenCodes = new Set<string>();

    placements.forEach((p) => {
      const matchedSub = subjects.find(
        (s) =>
          (p.subjectId && s.id === p.subjectId) ||
          (s.code && p.subjectCode && s.code.trim().toUpperCase() === p.subjectCode.trim().toUpperCase()) ||
          s.name === p.subjectName
      );

      // Rule 2: Must have a valid, non-empty course code
      const courseCode = (matchedSub?.code || p.subjectCode || '').trim();
      if (!courseCode) {
        return;
      }

      // Rule 3: Must belong to selected cycle and academic year
      if (matchedSub) {
        if ((matchedSub as any).academicYear && (matchedSub as any).academicYear !== selectedAcademicYear) {
          return;
        }
        if (matchedSub.cycle && matchedSub.cycle !== cycle) {
          return;
        }
      }

      // Deduplicate by courseCode
      const codeKey = courseCode.toUpperCase();
      if (seenCodes.has(codeKey)) {
        return;
      }
      seenCodes.add(codeKey);

      const matchingPlacements = placements.filter(
        (pl) =>
          (pl.subjectCode && pl.subjectCode.trim().toUpperCase() === codeKey) ||
          (pl.subjectId && pl.subjectId === p.subjectId) ||
          pl.subjectName === p.subjectName
      );
      const placedFaculty = Array.from(new Set(matchingPlacements.map((pl) => pl.facultyName).filter(Boolean)));
      const finalFaculty = placedFaculty.length > 0 ? placedFaculty.join(', ') : (p.facultyName || 'Unassigned');

      const ltp =
        matchedSub?.ltp ||
        (matchedSub?.type === 'Practical' ? '0:0:2' : matchedSub?.type === 'Integrated' ? '3:0:2' : '3:0:0');
      const credit =
        matchedSub?.credits !== undefined && matchedSub?.credits !== null && matchedSub?.credits !== ''
          ? matchedSub.credits
          : (matchedSub?.type === 'Practical' ? 1.5 : matchedSub?.type === 'Integrated' ? 4 : 3);
      const courseType = matchedSub?.type || (p.isDeanLocked ? 'Institutional' : 'Theory');

      list.push({
        id: matchedSub?.id || p.subjectId || p.id,
        courseCode,
        courseName: matchedSub?.name || p.subjectName,
        ltp,
        courseType,
        credit,
        facultyName: finalFaculty,
      });
    });

    return list;
  }, [placements, subjects]);

  // Handle dynamic section addition
  const handleAddSection = () => {
    const trimmed = newSectionName.trim();
    if (!trimmed) return;
    addCycleSection(cycle, trimmed);
    setSelectedSection(trimmed);
    setToastMsg({ type: 'success', text: `Section "${trimmed}" added for ${cycle} Cycle.` });
    setNewSectionName('');
    setShowAddSectionModal(false);
  };

  // Handle section removal
  const handleRemoveSection = (secName: string) => {
    if (sections.length <= 1) {
      alert(`Cannot remove the only remaining section for ${cycle} Cycle.`);
      return;
    }
    if (confirm(`Remove section "${secName}" from ${cycle} Cycle? Any saved draft for it will be detached.`)) {
      removeCycleSection(cycle, secName);
      setToastMsg({ type: 'info', text: `Section "${secName}" removed.` });
    }
  };

  // Drag from Subject Tray
  const handleTrayDragStart = (e: React.DragEvent, subject: BasicScienceSubject) => {
    if (isFinalized) return;
    e.dataTransfer.setData('application/json', JSON.stringify({ type: 'TRAY_SUBJECT', subject }));
  };

  // Drag placed cell to move
  const handlePlacementDragStart = (e: React.DragEvent, placement: BasicSciencePlacement) => {
    if (isFinalized) return;
    e.dataTransfer.setData(
      'application/json',
      JSON.stringify({ type: 'MOVE_PLACEMENT', placementId: placement.id })
    );
  };

  // Dropping into a period cell
  const handleCellDrop = (e: React.DragEvent, day: (typeof DAYS)[number], startPeriod: number) => {
    e.preventDefault();
    setDragOverCell(null);
    if (isFinalized) return;

    try {
      const raw = e.dataTransfer.getData('application/json');
      if (!raw) return;
      const data = JSON.parse(raw);

      if (data.type === 'MOVE_PLACEMENT') {
        const moveId = data.placementId;
        const target = placements.find((p) => p.id === moveId);
        if (!target) return;

        if (violatesProtectedBreak(startPeriod, target.duration || 1)) {
          setToastMsg({
            type: 'error',
            text: 'Cannot place this session: Tea break and lunch break are protected institutional periods.',
          });
          return;
        }

        // Remove ALL overlapping placements at destination (whole-section or matching batch)
        const targetBatch = String((target as any).batch || 'WHOLE_SECTION').toUpperCase();
        const overlappingIds = new Set(
          placements
            .filter((p) => {
              if (p.id === moveId || p.day !== day) return false;
              const overlapsTime =
                Math.max(p.startPeriod, startPeriod) <
                Math.min(p.startPeriod + p.duration, startPeriod + target.duration);
              if (!overlapsTime) return false;
              const pBatch = String((p as any).batch || 'WHOLE_SECTION').toUpperCase();
              return targetBatch === 'WHOLE_SECTION' || pBatch === 'WHOLE_SECTION' || targetBatch === pBatch;
            })
            .map((p) => p.id)
        );

        isDirtyRef.current = true;
        setPlacements((prev) =>
          prev
            .filter((p) => !overlappingIds.has(p.id))
            .map((p) => (p.id === moveId ? { ...p, day, startPeriod } : p))
        );
        if (overlappingIds.size > 0) {
          setToastMsg({
            type: 'info',
            text: `Moved "${target.subjectCode || target.subjectName}" to ${day} Period ${startPeriod}. Replaced ${overlappingIds.size} overlapping placement(s).`,
          });
        }
      } else if (data.type === 'TRAY_SUBJECT') {
        const sub: BasicScienceSubject = data.subject;
        setPendingDrop({ day, startPeriod, subject: sub });
        setModalFaculty(sub.facultyNames[0] || registeredFaculty[0]);
        setModalDuration(sub.type === 'Practical' ? 2 : 1);
        setModalRoom(sub.type === 'Practical' ? `${cycle} Lab` : '');
      }
    } catch {
      // Ignored
    }
  };

  // Confirm placement from modal
  const handleConfirmPlacement = () => {
    if (!pendingDrop) return;
    if (modalRoomClash) {
      setToastMsg({
        type: 'error',
        text: `Cannot confirm placement: ${modalRoomClash}`,
      });
      return;
    }
    const { day, startPeriod, subject } = pendingDrop;
    const duration = modalDuration;
    if (violatesProtectedBreak(startPeriod, duration)) {
      setToastMsg({
        type: 'error',
        text: 'Cannot place this session: Tea break and lunch break are protected institutional periods.',
      });
      return;
    }

    const newPlacement: BasicSciencePlacement = {
      id: `p-${Date.now()}`,
      day,
      startPeriod,
      duration,
      subjectId: subject.id,
      subjectCode: subject.code || '',
      subjectName: subject.name,
      facultyName: modalFaculty || subject.facultyNames[0] || 'Unassigned',
      room: modalRoom.trim() || undefined,
      isMerged: duration > 1,
    };

    isDirtyRef.current = true;
    setPlacements((prev) => {
      const filtered = prev.filter(
        (p) =>
          !(
            p.day === day &&
            Math.max(p.startPeriod, startPeriod) <
              Math.min(p.startPeriod + p.duration, startPeriod + duration)
          )
      );
      return [...filtered, newPlacement];
    });

    setPendingDrop(null);
    setToastMsg({
      type: 'success',
      text: `Placed ${subject.name}${subject.code ? ` (${subject.code})` : ''} (${duration} period${duration > 1 ? 's' : ''}) on ${day} Period ${startPeriod}.`,
    });
  };

  // Remove placement
  const handleRemovePlacement = (id: string) => {
    if (isFinalized) return;
    isDirtyRef.current = true;
    setPlacements((prev) => prev.filter((p) => p.id !== id));
  };

  // Open Edit Placement Modal
  const handleOpenEditModal = (placement: BasicSciencePlacement & { batch?: string | null }) => {
    if (isFinalized) return;
    setEditingPlacement(placement);
    setEditSubjectId(placement.subjectId || placement.subjectCode || '');
    setEditFaculty(placement.facultyName || '');
    setEditRoom(placement.room || '');
    setEditBatch(placement.batch ? String(placement.batch) : '');
    setEditRoomClash(null);
  };

  // Save edited placement in-place (preserving ID, day, startPeriod, and duration)
  const handleSaveEditedPlacement = () => {
    if (!editingPlacement || isFinalized) return;
    if (editRoomClash) {
      setToastMsg({
        type: 'error',
        text: `Cannot save changes: ${editRoomClash}`,
      });
      return;
    }

    const dur = editingPlacement.duration || 1;
    if (violatesProtectedBreak(editingPlacement.startPeriod, dur)) {
      setToastMsg({
        type: 'error',
        text: 'Cannot save placement: Tea break and lunch break are protected institutional periods.',
      });
      return;
    }

    const matchedSub = subjects.find(
      (s) =>
        s.id === editSubjectId ||
        (s.code && s.code.trim().toUpperCase() === editSubjectId.trim().toUpperCase())
    );
    const nextSubjectId = matchedSub?.id || editingPlacement.subjectId;
    const nextSubjectCode = matchedSub?.code ?? editingPlacement.subjectCode;
    const nextSubjectName = matchedSub?.name || editingPlacement.subjectName;
    const nextFacultyName = editFaculty.trim() || 'Unassigned';
    const matchedFac = allAvailableFaculty.find(
      (f) => f.name?.trim().toLowerCase() === nextFacultyName.toLowerCase()
    );
    const nextBatch = editBatch.trim() ? editBatch.trim().toUpperCase() : null;

    // Validate batch/section overlap against other placements in the same day/period window
    const overlapping = placements.filter(
      (p) =>
        p.id !== editingPlacement.id &&
        p.day === editingPlacement.day &&
        Math.max(p.startPeriod, editingPlacement.startPeriod) <
          Math.min(p.startPeriod + (p.duration || 1), editingPlacement.startPeriod + dur)
    );
    const normNewBatch = nextBatch || 'WHOLE_SECTION';
    const batchConflict = overlapping.find((p) => {
      const pBatch = String((p as any).batch || 'WHOLE_SECTION').toUpperCase();
      return normNewBatch === 'WHOLE_SECTION' || pBatch === 'WHOLE_SECTION' || pBatch === normNewBatch;
    });
    if (batchConflict) {
      setToastMsg({
        type: 'error',
        text: `Batch conflict on ${editingPlacement.day} Period ${editingPlacement.startPeriod} with ${batchConflict.subjectCode || batchConflict.subjectName}.`,
      });
      return;
    }

    // Validate faculty double-booking (internal and cross-cycle)
    if (nextFacultyName !== 'Unassigned') {
      const internalFacConflict = overlapping.find(
        (p) => p.facultyName.trim().toLowerCase() === nextFacultyName.toLowerCase()
      );
      if (internalFacConflict) {
        setToastMsg({
          type: 'error',
          text: `Faculty clash: ${nextFacultyName} is already scheduled for ${internalFacConflict.subjectCode || internalFacConflict.subjectName} at this time.`,
        });
        return;
      }

      for (const otherSec of sections) {
        const otherKey = `${selectedAcademicYear}_${selectedStudentYear}_${selectedSemester}_${otherCycle}_${otherSec}`;
        const otherTt = cycleTimetables[otherKey];
        if (!otherTt?.placements) continue;
        const crossConflict = otherTt.placements.find(
          (op) =>
            op.day === editingPlacement.day &&
            op.facultyName.trim().toLowerCase() === nextFacultyName.toLowerCase() &&
            Math.max(op.startPeriod, editingPlacement.startPeriod) <
              Math.min(op.startPeriod + (op.duration || 1), editingPlacement.startPeriod + dur)
        );
        if (crossConflict) {
          setToastMsg({
            type: 'error',
            text: `Cross-cycle faculty clash: ${nextFacultyName} is scheduled in ${otherCycle} (${otherSec}) for ${crossConflict.subjectCode || crossConflict.subjectName}.`,
          });
          return;
        }
      }
    }

    const trimmedRoom = editRoom.trim();
    const updatedPlacement: BasicSciencePlacement & { batch?: string | null } = {
      ...editingPlacement,
      subjectId: nextSubjectId,
      subjectCode: nextSubjectCode,
      subjectName: nextSubjectName,
      facultyName: nextFacultyName,
      facultyId: matchedFac?.id ?? (nextFacultyName === editingPlacement.facultyName ? editingPlacement.facultyId : undefined),
      room: trimmedRoom || undefined,
      roomId: trimmedRoom === (editingPlacement.room || '') ? editingPlacement.roomId : undefined,
      labId: trimmedRoom === (editingPlacement.room || '') ? editingPlacement.labId : undefined,
      batch: nextBatch,
    };

    isDirtyRef.current = true;
    setPlacements((prev) =>
      prev.map((p) => (p.id === editingPlacement.id ? updatedPlacement : p))
    );
    setEditingPlacement(null);
    setToastMsg({
      type: 'success',
      text: `Updated ${nextSubjectCode || nextSubjectName} on ${editingPlacement.day} Period ${editingPlacement.startPeriod}. Click "Save Draft" to persist.`,
    });
  };

  // Check clashes (Internal and Cross-Cycle!)
  const handleCheckClashes = () => {
    const detected: ClashRecord[] = [];

    // Helper: do two period ranges overlap?
    const isOverlapping = (s1: number, d1: number, s2: number, d2: number) => {
      return Math.max(s1, s2) < Math.min(s1 + d1, s2 + d2);
    };

    // 1. Check internal section faculty double-booking
    for (let i = 0; i < placements.length; i++) {
      for (let j = i + 1; j < placements.length; j++) {
        const p1 = placements[i];
        const p2 = placements[j];
        if (p1.day === p2.day && isOverlapping(p1.startPeriod, p1.duration, p2.startPeriod, p2.duration)) {
          // Double booked faculty in this section?
          if (p1.facultyName && p2.facultyName && p1.facultyName === p2.facultyName) {
            detected.push({
              placementId: p1.id,
              day: p1.day,
              startPeriod: p1.startPeriod,
              duration: p1.duration,
              facultyName: p1.facultyName,
              conflictingCycle: cycle,
              conflictingSection: selectedSection,
              conflictingSubject: p2.subjectCode,
              reason: `Internal Double-Booking: ${p1.facultyName} is scheduled concurrently in ${selectedSection}.`,
            });
          }
        }
      }
    }

    // 2. Check cross-section and cross-cycle faculty clashes in cycleTimetables
    Object.entries(cycleTimetables).forEach(([key, otherTable]) => {
      const [otherCycleName, , , otherSecName] = key.split('_');

      // Skip the exact same timetable instance
      if (otherCycleName === cycle && otherSecName === selectedSection) return;

      otherTable.placements.forEach((otherP) => {
        placements.forEach((currentP) => {
          if (
            currentP.day === otherP.day &&
            isOverlapping(
              currentP.startPeriod,
              currentP.duration,
              otherP.startPeriod,
              otherP.duration
            )
          ) {
            // Check faculty overlap
            if (
              currentP.facultyName &&
              otherP.facultyName &&
              !currentP.isDeanLocked &&
              !otherP.isDeanLocked
            ) {
              const currentFacs = currentP.facultyName.split(/[,/&]/).map((f) => f.trim());
              const otherFacs = otherP.facultyName.split(/[,/&]/).map((f) => f.trim());
              const commonFac = currentFacs.find((cf) => otherFacs.includes(cf));

              if (commonFac) {
                const isCrossCycle = otherCycleName !== cycle;
                detected.push({
                  placementId: currentP.id,
                  day: currentP.day,
                  startPeriod: currentP.startPeriod,
                  duration: currentP.duration,
                  facultyName: commonFac,
                  conflictingCycle: otherCycleName,
                  conflictingSection: otherSecName,
                  conflictingSubject: otherP.subjectCode,
                  reason: isCrossCycle
                    ? `Cross-Cycle Conflict: ${commonFac} is already allocated in ${otherCycleName} Cycle (${otherSecName}) for ${otherP.subjectCode}.`
                    : `Section Conflict: ${commonFac} is already allocated in ${cycle} Cycle (${otherSecName}) for ${otherP.subjectCode}.`,
                });
              }
            }

            // Check room collision (excluding auditoriums or general grounds)
            if (
              currentP.room &&
              otherP.room &&
              currentP.room.toLowerCase() === otherP.room.toLowerCase() &&
              !currentP.room.toLowerCase().includes('auditorium') &&
              !currentP.room.toLowerCase().includes('grounds')
            ) {
              detected.push({
                placementId: currentP.id,
                day: currentP.day,
                startPeriod: currentP.startPeriod,
                duration: currentP.duration,
                facultyName: currentP.facultyName,
                conflictingCycle: otherCycleName,
                conflictingSection: otherSecName,
                conflictingSubject: otherP.subjectCode,
                reason: `Room Conflict: Venue "${currentP.room}" is simultaneously occupied by ${otherCycleName} (${otherSecName}) for ${otherP.subjectCode}.`,
              });
            }
          }
        });
      });
    });

    setClashes(detected);
    setHasRunClashCheck(true);

    if (detected.length === 0) {
      setToastMsg({
        type: 'success',
        text: 'Zero clashes detected! All faculty, room assignments, and cross-cycle dependencies are clean.',
      });
    } else {
      setToastMsg({
        type: 'error',
        text: `Found ${detected.length} active conflict(s). Review Clash Analysis card below.`,
      });
    }
  };

  const isClashingPlacement = (id: string) => {
    return clashes.some((c) => c.placementId === id);
  };

  // Timetable Generation Action with Centralized Google OR-Tools CP-SAT Solver
  const handleGenerateTimetable = async () => {
    if (isGenerating) return;
    if (subjects.length === 0) {
      setToastMsg({
        type: 'error',
        text: `No subjects defined for ${cycle} Cycle on Page 1. Please allocate subjects and faculty first.`,
      });
      return;
    }

    setIsGenerating(true);
    const initiatedKey = timetableKey;
    try {
      const cleanAy = selectedAcademicYear.replace('–', '-').trim();
      const semNum = selectedSemester.toLowerCase().includes('even') ? 2 : 1;
      const cleanSec = selectedSection.replace(/Section\s*/i, '').trim().toUpperCase();
      const subIds = subjects.map((s) => s.id);

      const res = await aqsApi.generateTimetable({
        academic_year: cleanAy,
        semester: semNum,
        department_id: undefined, // First Year cycle timetables must have department_id = null
        section: cleanSec,
        subject_ids: subIds.length > 0 ? subIds : undefined,
      });

      if (!isMountedRef.current || activeScopeRef.current !== initiatedKey) {
        return;
      }

      if (!res || res.status === 'INFEASIBLE' || !res.slots || res.slots.length === 0) {
        const partialReason = res?.unscheduled_sessions?.find((session) => session.reason)?.reason;
        const errorReason =
          partialReason ||
          res?.diagnostics?.reason ||
          res?.validation_messages?.[0] ||
          'Timetable generation is infeasible with current lab, room, or workload constraints.';
        setToastMsg({
          type: res?.is_complete === false ? 'info' : 'error',
          text: res?.is_complete === false
            ? `No sessions were scheduled. ${res.unscheduled_session_count} of ${res.required_session_count} required sessions remain unscheduled: ${errorReason}`
            : `Timetable generation was infeasible: ${errorReason}`,
        });
        return;
      }

      // Map backend CP-SAT generated slots to BasicSciencePlacement
      const mappedPlacements: BasicSciencePlacement[] = res.slots.map((s: any) => {
        const rawDay = s.day || 'Monday';
        const dayName = (rawDay.charAt(0).toUpperCase() + rawDay.slice(1).toLowerCase()) as any;
        const matchedSub = subjects.find(
          (sub) => sub.id === s.subject_id || (sub.code && sub.code === s.subject_id)
        );
        return {
          id: s.id,
          day: dayName,
          startPeriod: s.slot_number,
          duration: s.duration_slots || 1,
          subjectId: s.subject_id,
          subjectCode: matchedSub?.code || s.subject_code || s.subject_id || '',
          subjectName: matchedSub?.name || s.subject_name || s.allocation_notes || s.subject_id,
          facultyId: s.faculty_id && s.faculty_id !== 'fac_unassigned' ? s.faculty_id : undefined,
          coFacultyIds: Array.isArray(s.co_faculty_ids) ? s.co_faculty_ids : undefined,
          facultyName: s.faculty_name || s.faculty_id || matchedSub?.facultyNames?.join(', ') || 'Assigned Faculty',
          room: s.lab_id
            ? `${cycle} Lab (${s.lab_id})`
            : (s.room_name || (s.room_id && !s.room_id.toLowerCase().includes('provisional') ? s.room_id : `${cycle} Classroom`)),
          roomId: s.room_id && s.room_id !== 'room_default' ? s.room_id : undefined,
          labId: s.lab_id || undefined,
          isMerged: Boolean(s.is_lab || (s.duration_slots && s.duration_slots >= 2)),
          is_practical: Boolean(s.is_practical ?? s.is_lab ?? false),
          is_lab: Boolean(s.is_lab ?? false),
          practicalSessionId: s.practical_session_id ?? undefined,
          batch: s.batch ?? null,
        } as BasicSciencePlacement & { batch?: string | null };
      });

      const mergedPlacements = mergeConsecutiveLabPlacements(mappedPlacements);
      isDirtyRef.current = true;
      setPlacements(mergedPlacements);
      setIsFinalized(false);
      setClashes([]);
      setHasRunClashCheck(false);

      const firstUnscheduledReason = res.unscheduled_sessions?.find((session) => session.reason)?.reason;
      setToastMsg(
        res.is_complete
          ? {
              type: 'success',
              text: `Successfully generated the complete ${cycle} Cycle timetable with ${mappedPlacements.length} slots. Click "Save Draft" to persist.`,
            }
          : {
              type: 'info',
              text: `Partial DRAFT: ${res.scheduled_session_count} of ${res.required_session_count} required sessions scheduled (${res.scheduled_hours}/${res.required_hours} hours); ${res.unscheduled_session_count} remain unscheduled.${firstUnscheduledReason ? ` ${firstUnscheduledReason}` : ''}`,
            },
      );
    } catch (err: any) {
      console.error('Failed to generate Basic Science timetable:', err);
      setToastMsg({
        type: 'error',
        text: `Generation failed: ${err.message || 'Server or network error'}`,
      });
    } finally {
      if (isMountedRef.current) {
        setIsGenerating(false);
      }
    }
  };

  // Save Draft
  const canPersistToBackend = isBackendConnected === true && syncStatus !== 'loading' && syncStatus !== 'error';

  const handleSaveDraft = async () => {
    if (!canPersistToBackend) {
      setToastMsg({
        type: 'error',
        text: 'Cannot save draft: backend synchronization is pending or failed. Please retry sync first.',
      });
      return;
    }
    const initiatedKey = timetableKey;
    const initiatedSection = selectedSection;

    setIsSaving(true);
    const data: CycleSectionTimetable = {
      cycle,
      academicYear: selectedAcademicYear,
      studentYear: selectedStudentYear,
      semester: selectedSemester,
      section: selectedSection,
      placements,
      status: isFinalized ? 'FINALIZED' : 'DRAFT',
      isFinalized,
    };
    try {
      await saveCycleTimetable(initiatedKey, data);
      if (!isMountedRef.current || activeScopeRef.current !== initiatedKey) {
        return;
      }
      isDirtyRef.current = false;
      setToastMsg({
        type: 'success',
        text: `Draft saved successfully for ${cycle} Cycle (${initiatedSection}).`,
      });
    } catch (err: any) {
      console.error('Failed to save Cycle draft:', err);
      if (isMountedRef.current && activeScopeRef.current === initiatedKey) {
        setToastMsg({
          type: 'error',
          text: `Failed to save draft to Firestore: ${err?.message || 'Network/Server Error'}. Your local changes have been preserved.`,
        });
      }
    } finally {
      if (isMountedRef.current) {
        setIsSaving(false);
      }
    }
  };

  // Clear All Timetable Slots for Selected Section
  const handleRequestClearAll = () => {
    if (isFinalized) {
      setToastMsg({
        type: 'error',
        text: 'Cannot clear a finalized timetable. Click "Edit as Draft" first.',
      });
      return;
    }
    if (!canPersistToBackend) {
      setToastMsg({
        type: 'error',
        text: 'Cannot clear timetable: backend synchronization is pending or failed. Please retry sync first.',
      });
      return;
    }
    setShowClearConfirm(true);
  };

  const handleConfirmClearAll = async () => {
    if (isFinalized || !canPersistToBackend || isSaving) return;
    const initiatedKey = timetableKey;

    isDirtyRef.current = true;
    setIsSaving(true);
    const clearedData: CycleSectionTimetable = {
      cycle,
      academicYear: selectedAcademicYear,
      studentYear: selectedStudentYear,
      semester: selectedSemester,
      section: selectedSection,
      placements: [],
      status: 'DRAFT',
      isFinalized: false,
    };
    try {
      await saveCycleTimetable(initiatedKey, clearedData);
      if (!isMountedRef.current || activeScopeRef.current !== initiatedKey) {
        return;
      }
      isDirtyRef.current = false;
      setPlacements([]);
      setClashes([]);
      setHasRunClashCheck(false);
      setShowClearConfirm(false);
      setToastMsg({
        type: 'success',
        text: 'All timetable slots cleared successfully.',
      });
    } catch (err: any) {
      console.error('Failed to clear Cycle timetable:', err);
      if (isMountedRef.current && activeScopeRef.current === initiatedKey) {
        setShowClearConfirm(false);
        setToastMsg({
          type: 'error',
          text: `Failed to clear timetable slots: ${err?.message || 'Network/Server Error'}. Your existing placements have been preserved.`,
        });
      }
    } finally {
      if (isMountedRef.current) {
        setIsSaving(false);
      }
    }
  };

  // Finalize Timetable (DRAFT -> FINALIZED, no intermediate lock step)
  const handleFinalizeTimetable = async () => {
    if (!canPersistToBackend) {
      setToastMsg({
        type: 'error',
        text: 'Cannot finalize timetable: backend synchronization is pending or failed. Please retry sync first.',
      });
      return;
    }
    if (clashes.length > 0) {
      alert(`Cannot finalize timetable while ${clashes.length} active conflict(s) exist. Please resolve all clashes first.`);
      return;
    }
    if (!hasRunClashCheck) {
      handleCheckClashes();
      return;
    }

    const initiatedKey = timetableKey;
    const initiatedSection = selectedSection;

    setIsSaving(true);
    const data: CycleSectionTimetable = {
      cycle,
      academicYear: selectedAcademicYear,
      studentYear: selectedStudentYear,
      semester: selectedSemester,
      section: selectedSection,
      placements,
      status: 'FINALIZED',
      isFinalized: true,
    };
    try {
      await saveCycleTimetable(initiatedKey, data);
      if (!isMountedRef.current || activeScopeRef.current !== initiatedKey) {
        return;
      }
      isDirtyRef.current = false;
      finalizeCycleTimetable(initiatedKey);
      setIsFinalized(true);
      setToastMsg({
        type: 'success',
        text: `Timetable for ${cycle} Cycle (${initiatedSection}) is finalized and available for Dean verification.`,
      });
    } catch (err: any) {
      console.error('Failed to finalize Cycle timetable:', err);
      if (isMountedRef.current && activeScopeRef.current === initiatedKey) {
        setToastMsg({
          type: 'error',
          text: `Failed to finalize timetable in Firestore: ${err?.message || 'Network/Server Error'}.`,
        });
      }
    } finally {
      if (isMountedRef.current) {
        setIsSaving(false);
      }
    }
  };

  // Reopen Timetable to DRAFT for edits/regeneration
  const handleReopenDraft = () => {
    isDirtyRef.current = true;
    reopenCycleTimetable(timetableKey);
    setIsFinalized(false);
    setToastMsg({
      type: 'info',
      text: `Timetable reopened in Draft mode for edits.`,
    });
  };

  const printableTimetableRef = useRef<HTMLDivElement>(null);

  return (
    <div className="space-y-4 animate-fade-in text-ink">
      {/* Backend Synchronization Status Banner */}
      {syncStatus === 'loading' && (
        <div className="px-4 py-2.5 rounded-card border border-border-beige bg-canvas-paper text-xs text-ink-muted flex items-center gap-2">
          <Loader2 className="w-3.5 h-3.5 animate-spin text-primary flex-shrink-0" />
          <span>Synchronizing timetable data with Firestore... Draft saving is paused until sync completes.</span>
        </div>
      )}
      {syncStatus === 'error' && (
        <div className="px-4 py-2.5 rounded-card border border-rose-300 bg-rose-50 text-xs text-rose-900 flex items-center justify-between gap-3">
          <div className="flex items-center gap-2">
            <AlertTriangle className="w-4 h-4 text-rose-700 flex-shrink-0" />
            <span>
              <strong>Backend sync failed:</strong> {backendSyncError || 'Unable to reach FastAPI server.'} Draft saving is disabled to protect existing Firestore records.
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

      {/* Toast Notification Banner */}
      {toastMsg && (
        <div
          className={`p-3 rounded-card text-xs flex items-center justify-between border shadow-crisp transition-all animate-fade-in ${
            toastMsg.type === 'success'
              ? 'bg-emerald-50 text-emerald-950 border-emerald-300'
              : toastMsg.type === 'error'
              ? 'bg-rose-50 text-rose-950 border-rose-300'
              : 'bg-canvas-muted text-ink border-border-beige'
          }`}
        >
          <div className="flex items-center gap-2">
            {toastMsg.type === 'success' && <CheckCircle2 className="w-4 h-4 text-emerald-600 flex-shrink-0" />}
            {toastMsg.type === 'error' && <AlertTriangle className="w-4 h-4 text-rose-600 flex-shrink-0" />}
            {toastMsg.type === 'info' && <Calendar className="w-4 h-4 text-primary flex-shrink-0" />}
            <span className="font-medium">{toastMsg.text}</span>
          </div>
          <button
            type="button"
            onClick={() => setToastMsg(null)}
            className="text-ink-muted hover:text-ink ml-3"
          >
            <X className="w-3.5 h-3.5" />
          </button>
        </div>
      )}

      {/* Top Controls & Selectors Card */}
      <div className="p-3.5 sm:p-4 bg-surface rounded-card border border-border-beige shadow-crisp space-y-3">
        <div className="flex flex-col lg:flex-row lg:items-center justify-between gap-3 pb-3 border-b border-border-beige">
          <div>
            <div className="flex items-center gap-2 mb-0.5">
              <span className="text-[10px] font-mono uppercase tracking-wider text-ink-light">
                First-Year Foundation Planning
              </span>
              <span
                className={`px-2 py-0.5 rounded text-[10px] font-mono font-semibold uppercase tracking-wider ${
                  isFinalized
                    ? 'bg-emerald-100 text-emerald-800 border border-emerald-300'
                    : 'bg-amber-100 text-amber-900 border border-amber-300'
                }`}
              >
                {isFinalized ? 'Finalized' : 'Draft (Editable)'}
              </span>
              <span className="px-2 py-0.5 rounded text-[10px] font-mono font-semibold uppercase tracking-wider bg-primary-subtle text-primary">
                {cycle} Cycle
              </span>
            </div>
            <h2 className="font-headline text-xl sm:text-2xl font-semibold text-primary">
              {cycle} Cycle Timetable Editor
            </h2>
            <p className="text-xs text-ink-muted mt-0.5">
              Standard VTU 7-period grid with predefined Tea Break, Lunch Break, and Leisure slots. Generate, validate, and finalize timetables independently.
            </p>
          </div>

          {/* Action Buttons */}
          <div className="flex flex-wrap items-center gap-2">
            <button
              type="button"
              onClick={() => setIsConstraintManagerOpen(true)}
              className="inline-flex items-center gap-1.5 px-3 py-1.5 text-xs font-semibold rounded bg-canvas-paper hover:bg-canvas text-primary border border-primary/30 transition-colors shadow-crisp-sm"
              title="Configure Natural-Language and Objective Soft Constraints"
            >
              <Sliders className="w-3.5 h-3.5 text-primary" />
              <span>Constraints & Preferences</span>
            </button>

            <button
              type="button"
              onClick={handleGenerateTimetable}
              disabled={isGenerating}
              className={`inline-flex items-center gap-1.5 px-3 py-1.5 text-xs font-semibold rounded border transition-colors shadow-crisp-sm ${
                isGenerating
                  ? 'bg-canvas-muted text-ink-light border-border-beige cursor-not-allowed'
                  : 'bg-primary-subtle hover:bg-primary-subtle/80 text-primary border-primary'
              }`}
              title="Automatically generate or regenerate schedule respecting constraints"
            >
              {isGenerating ? (
                <Loader2 className="w-3.5 h-3.5 text-primary animate-spin" />
              ) : (
                <Sparkles className="w-3.5 h-3.5 text-primary" />
              )}
              <span>{isGenerating ? 'Generating...' : 'Generate Timetable'}</span>
            </button>

            <button
              type="button"
              onClick={handleCheckClashes}
              className="inline-flex items-center gap-1.5 px-3 py-1.5 text-xs font-semibold rounded bg-canvas-muted hover:bg-canvas-paper text-ink border border-border-beige transition-colors shadow-crisp-sm"
              title="Audit internal, section, and cross-cycle clashes"
            >
              <AlertTriangle className="w-3.5 h-3.5 text-amber-700" />
              <span>Check Clashes</span>
            </button>

            <button
              type="button"
              onClick={handleSaveDraft}
              disabled={isFinalized || isSaving || !canPersistToBackend}
              className={`inline-flex items-center gap-1.5 px-3 py-1.5 text-xs font-semibold rounded border transition-colors shadow-crisp-sm ${
                isFinalized || isSaving || !canPersistToBackend
                  ? 'bg-canvas-muted text-ink-light border-border-beige cursor-not-allowed'
                  : 'bg-canvas-paper hover:bg-canvas text-primary border-primary hover:border-primary-hover'
              }`}
            >
              {isSaving ? (
                <Loader2 className="w-3.5 h-3.5 text-primary animate-spin" />
              ) : (
                <Save className="w-3.5 h-3.5 text-primary" />
              )}
              <span>{isSaving ? 'Saving Draft...' : 'Save Draft'}</span>
            </button>

            {isFinalized ? (
              <button
                type="button"
                onClick={handleReopenDraft}
                className="inline-flex items-center gap-1.5 px-3 py-1.5 text-xs font-semibold rounded bg-amber-600 hover:bg-amber-700 text-white transition-colors shadow-crisp-sm"
              >
                <span>Edit as Draft</span>
              </button>
            ) : (
              <button
                type="button"
                onClick={handleFinalizeTimetable}
                disabled={isSaving || !canPersistToBackend}
                className={`inline-flex items-center gap-1.5 px-3.5 py-1.5 text-xs font-semibold rounded transition-colors shadow-crisp-sm ${
                  isSaving || !canPersistToBackend
                    ? 'bg-canvas-muted text-ink-light border border-border-beige cursor-not-allowed'
                    : 'bg-emerald-700 hover:bg-emerald-800 text-white shadow-crisp'
                }`}
              >
                <CheckCircle2 className="w-3.5 h-3.5" />
                <span>Finalize Timetable</span>
              </button>
            )}

            <button
              type="button"
              onClick={handleRequestClearAll}
              disabled={isSaving || isGenerating || !canPersistToBackend}
              className={`inline-flex items-center gap-1.5 px-3 py-1.5 text-xs font-semibold rounded border transition-colors shadow-crisp-sm ${
                isFinalized || isSaving || isGenerating || !canPersistToBackend
                  ? 'bg-canvas-muted text-ink-light border-border-beige cursor-not-allowed'
                  : 'bg-rose-50 hover:bg-rose-100 text-rose-700 border-rose-300'
              }`}
              title={isFinalized ? 'Reopen draft before clearing' : 'Clear all timetable slots for this section'}
            >
              <Trash2 className="w-3.5 h-3.5" />
              <span>Clear All</span>
            </button>

            <DownloadPdfButton
              targetRef={printableTimetableRef}
              filename={() =>
                getTimetablePdfFilename({
                  cycle: cycle,
                  studentYear: 'First Year',
                  semester: selectedSemester,
                  section: selectedSection,
                })
              }
              label="Download PDF"
            />
          </div>
        </div>

        {/* 5 Selectors Row (Dynamic Section Addition/Removal) */}
        <div className="grid grid-cols-1 sm:grid-cols-2 md:grid-cols-4 lg:grid-cols-5 gap-2.5 pt-0.5">
          {/* Academic Year */}
          <div>
            <label className="block text-[10px] font-mono uppercase tracking-wider text-ink-muted mb-0.5 font-semibold">
              Academic Year
            </label>
            <select
              value={selectedAcademicYear}
              onChange={(e) => setSelectedAcademicYear(e.target.value)}
              className="w-full px-2.5 py-1 text-xs bg-canvas rounded border border-border-beige text-ink focus:outline-none focus:border-primary"
            >
              {ACADEMIC_YEARS.map((y) => (
                <option key={y} value={y}>
                  {y}
                </option>
              ))}
            </select>
          </div>

          {/* Student Year */}
          <div>
            <label className="block text-[10px] font-mono uppercase tracking-wider text-ink-muted mb-0.5 font-semibold">
              Student Year
            </label>
            <select
              value={selectedStudentYear}
              disabled
              className="w-full px-2.5 py-1 text-xs bg-canvas-muted rounded border border-border-beige text-ink-muted font-semibold cursor-not-allowed"
            >
              {STUDENT_YEARS.map((sy) => (
                <option key={sy} value={sy}>
                  {sy} (Basic Science)
                </option>
              ))}
            </select>
          </div>

          {/* Semester */}
          <div>
            <label className="block text-[10px] font-mono uppercase tracking-wider text-ink-muted mb-0.5 font-semibold">
              Semester
            </label>
            <select
              value={selectedSemester}
              onChange={(e) => setSelectedSemester(e.target.value)}
              className="w-full px-2.5 py-1 text-xs bg-canvas rounded border border-border-beige text-ink focus:outline-none focus:border-primary"
            >
              {SEMESTERS.map((sem) => (
                <option key={sem} value={sem}>
                  {sem}
                </option>
              ))}
            </select>
          </div>

          {/* Instructional Cycle */}
          <div>
            <label className="block text-[10px] font-mono uppercase tracking-wider text-ink-muted mb-0.5 font-semibold">
              Instructional Cycle
            </label>
            <input
              type="text"
              readOnly
              value={`${cycle} Cycle`}
              className="w-full px-2.5 py-1 text-xs bg-canvas-muted rounded border border-border-beige text-primary font-bold cursor-default"
            />
          </div>

          {/* Dynamic Section Selector */}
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
            <div className="flex items-center gap-1.5">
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
              {sections.length > 1 && (
                <button
                  type="button"
                  onClick={() => handleRemoveSection(selectedSection)}
                  title={`Remove ${selectedSection}`}
                  className="p-1 text-ink-muted hover:text-rose-600 rounded hover:bg-canvas-muted transition-colors flex-shrink-0"
                >
                  <Trash2 className="w-3.5 h-3.5" />
                </button>
              )}
            </div>
          </div>
        </div>
      </div>

      {/* Soft Constraints Indicator Banner */}
      {softConstraints.trim() && (
        <div className="p-3 bg-canvas-paper rounded-card border border-border-beige flex items-center justify-between text-xs">
          <div className="flex items-center gap-2">
            <Sparkles className="w-4 h-4 text-primary flex-shrink-0" />
            <span className="text-ink">
              <strong className="text-primary">Gemini Soft Constraints Active:</strong>{' '}
              <span className="italic text-ink-muted">"{softConstraints.slice(0, 120)}{softConstraints.length > 120 ? '...' : ''}"</span>
            </span>
          </div>
          <span className="text-[10px] font-mono text-ink-light flex-shrink-0">
            Considered during generation
          </span>
        </div>
      )}

      {/* Finalized Notice Banner */}
      {isFinalized && (
        <div className="p-3.5 bg-emerald-50 border border-emerald-300 rounded-card flex items-center justify-between text-xs text-emerald-950">
          <div className="flex items-center gap-2">
            <CheckCircle2 className="w-4 h-4 text-emerald-700 flex-shrink-0" />
            <span className="font-semibold">
              This timetable is FINALIZED and available for Dean institutional verification.
            </span>
          </div>
          <span className="text-[11px] font-mono text-emerald-800">
            Click "Edit as Draft" or regenerate to revise.
          </span>
        </div>
      )}

      {/* Subject Tray (Palette) from Page 1 */}
      <div className="p-3 sm:p-3.5 bg-surface rounded-card border border-border-beige shadow-crisp space-y-2">
        <div className="flex flex-col sm:flex-row sm:items-center justify-between gap-1.5">
          <div className="flex items-center gap-2">
            <span className="text-[10px] font-mono uppercase tracking-wider text-ink-light">
              Page 1 Allocated {cycle} Subjects
            </span>
            <span className="text-[10px] font-mono px-2 py-0.5 rounded bg-primary-subtle text-primary font-semibold">
              {availableSubjects.length} Available in Tray
            </span>
          </div>
          <p className="text-[11px] text-ink-muted">
            Drag any subject card into an empty period in the timetable grid below.
          </p>
        </div>

        {availableSubjects.length === 0 ? (
          <div className="p-3.5 bg-canvas-muted rounded text-xs text-ink-muted border border-dashed border-border-beige text-center">
            No subjects added to {cycle} Cycle master list yet. Go to{' '}
            <span className="font-semibold text-primary">Subject &amp; Faculty Allocation</span> to define subjects.
          </div>
        ) : (
          <div className="flex flex-wrap gap-2 max-h-28 overflow-y-auto p-1">
            {availableSubjects.map((sub) => (
              <div
                key={sub.id}
                draggable={!isFinalized}
                onDragStart={(e) => handleTrayDragStart(e, sub)}
                className={`p-2 rounded bg-canvas-paper border border-border-beige text-xs flex items-center gap-2 shadow-crisp-sm transition-all select-none ${
                  isFinalized
                    ? 'opacity-60 cursor-not-allowed'
                    : 'cursor-grab hover:border-primary hover:shadow-crisp active:cursor-grabbing hover:bg-canvas'
                }`}
                title={`Subject: ${sub.name}${sub.code ? ` (${sub.code})` : ''}\nDrag to timetable cell`}
              >
                <GripVertical className="w-3.5 h-3.5 text-ink-light flex-shrink-0" />
                <div className="min-w-0">
                  <p className="text-[11px] font-medium text-ink truncate max-w-[200px]" title={sub.name}>
                    {sub.name}
                  </p>
                  {sub.code && sub.code.trim() !== '' && (
                    <span className="font-mono font-semibold text-primary text-[10px] block">
                      {sub.code}
                    </span>
                  )}
                </div>
              </div>
            ))}
          </div>
        )}
      </div>

      {/* Timetable Grid & Course Mapping Container */}
      <div ref={printableTimetableRef} className="space-y-4">
        {/* Timetable Grid Container (Class Timetable DS-3rd sem.docx format) */}
        <div className="bg-surface rounded-card border border-border-beige shadow-crisp overflow-hidden">
        <div className="py-2.5 px-3.5 bg-canvas-muted border-b border-border-beige flex items-center justify-between">
          <div className="flex items-center gap-2">
            <Calendar className="w-4 h-4 text-primary" />
            <h3 className="font-headline text-sm sm:text-base font-semibold text-primary">
              First-Year Schedule Grid — {cycle} Cycle ({selectedSection})
            </h3>
          </div>
          <span className="text-xs font-mono text-ink-muted">
            {selectedStudentYear} • {selectedSemester} • {selectedAcademicYear}
          </span>
        </div>

        <div className="overflow-x-auto p-2 sm:p-2.5 bg-white">
          <table className="w-full border-collapse border border-black text-xs select-none">
            <thead>
              <tr className="bg-[#993366] text-white font-mono text-[11px] border border-black">
                <th className="py-2 px-1.5 text-center font-bold border border-black bg-[#993366] text-white w-[84px] min-w-[80px] uppercase text-[10px]">
                  DAY/TIME
                </th>
                <th className="py-1.5 px-1 text-center border border-black bg-[#993366] text-white min-w-[88px]">
                  <div className="font-bold text-xs">Period 1</div>
                  <div className="text-[10px] text-white/90 font-normal">9:00 - 9:55</div>
                </th>
                <th className="py-1.5 px-1 text-center border border-black bg-[#993366] text-white min-w-[88px]">
                  <div className="font-bold text-xs">Period 2</div>
                  <div className="text-[10px] text-white/90 font-normal">9:55 - 10:50</div>
                </th>
                <th className="py-1.5 px-0.5 text-center border border-black bg-[#EFCDDE] text-[#4A1525] w-[42px] min-w-[40px] max-w-[46px] uppercase font-bold text-[9px] tracking-wider">
                  <div className="[writing-mode:vertical-rl] rotate-180 mx-auto whitespace-nowrap leading-none py-1">
                    TEA BREAK
                  </div>
                  <div className="text-[8px] font-semibold text-[#4A1525]/85 [writing-mode:vertical-rl] rotate-180 mx-auto whitespace-nowrap leading-none mt-1">
                    10:50-11:10
                  </div>
                </th>
                <th className="py-1.5 px-1 text-center border border-black bg-[#993366] text-white min-w-[88px]">
                  <div className="font-bold text-xs">Period 3</div>
                  <div className="text-[10px] text-white/90 font-normal">11:10 - 12:05</div>
                </th>
                <th className="py-1.5 px-1 text-center border border-black bg-[#993366] text-white min-w-[88px]">
                  <div className="font-bold text-xs">Period 4</div>
                  <div className="text-[10px] text-white/90 font-normal">12:05 - 1:00</div>
                </th>
                <th className="py-1.5 px-0.5 text-center border border-black bg-[#F0D0E0] text-[#4A1525] w-[42px] min-w-[40px] max-w-[46px] uppercase font-bold text-[9px] tracking-wider">
                  <div className="[writing-mode:vertical-rl] rotate-180 mx-auto whitespace-nowrap leading-none py-1">
                    LUNCH BREAK
                  </div>
                  <div className="text-[8px] font-semibold text-[#4A1525]/85 [writing-mode:vertical-rl] rotate-180 mx-auto whitespace-nowrap leading-none mt-1">
                    1:00 - 1:55
                  </div>
                </th>
                <th className="py-1.5 px-1 text-center border border-black bg-[#993366] text-white min-w-[88px]">
                  <div className="font-bold text-xs">Period 5</div>
                  <div className="text-[10px] text-white/90 font-normal">1:55 - 2:50</div>
                </th>
                <th className="py-1.5 px-0.5 text-center border border-black bg-[#F0D0E0] text-[#4A1525] w-[42px] min-w-[40px] max-w-[46px] uppercase font-bold text-[9px] tracking-wider">
                  <div className="[writing-mode:vertical-rl] rotate-180 mx-auto whitespace-nowrap leading-none py-1">
                    LEISURE
                  </div>
                  <div className="text-[8px] font-semibold text-[#4A1525]/85 [writing-mode:vertical-rl] rotate-180 mx-auto whitespace-nowrap leading-none mt-1">
                    2:50 - 3:00
                  </div>
                </th>
                <th className="py-1.5 px-1 text-center border border-black bg-[#993366] text-white min-w-[88px]">
                  <div className="font-bold text-xs">Period 6</div>
                  <div className="text-[10px] text-white/90 font-normal">3:00 - 3:55</div>
                </th>
                <th className="py-1.5 px-1 text-center border border-black bg-[#993366] text-white min-w-[88px]">
                  <div className="font-bold text-xs">Period 7</div>
                  <div className="text-[10px] text-white/90 font-normal">3:55 - 4:45</div>
                </th>
              </tr>
            </thead>
            <tbody>
              {DAYS.map((day) => {
                const dayPlacements = placements.filter((p) => p.day === day);

                const getPlacementsAt = (period: number) => {
                  return dayPlacements.filter((p) => p.startPeriod === period);
                };

                // Presentation-only polish: when a 2-period lab occupies Periods 5-6 and Period 7 is empty,
                // visually merge it across Periods 5-7 without altering its actual 2-period duration.
                const p5Placements = getPlacementsAt(5);
                const sacrificeLeisureForP5Lab =
                  p5Placements.length > 0 &&
                  p5Placements.some((p) => (p.duration || 1) >= 2);

                const isCoveredByPrevious = (period: number) => {
                  return dayPlacements.some(
                    (p) => p.startPeriod < period && period < p.startPeriod + p.duration
                  );
                };

                const renderPeriodCell = (period: number) => {
                  const cellPlacements = getPlacementsAt(period);
                  if (cellPlacements.length === 0 && isCoveredByPrevious(period)) {
                    return null;
                  }

                  const cellKey = `${day}-${period}`;
                  const isHovered = dragOverCell === cellKey;

                  if (cellPlacements.length > 0) {
                    const batches = cellPlacements.map((p) => String((p as any).batch || 'WHOLE_SECTION').toUpperCase());
                    const hasDuplicateConflict =
                      cellPlacements.length > 1 &&
                      (batches.includes('WHOLE_SECTION') || new Set(batches).size !== batches.length);
                    const baseColSpan = Math.max(...cellPlacements.map((p) => p.duration || 1));
                    const colSpan =
                      period === 5 && sacrificeLeisureForP5Lab
                        ? baseColSpan + 1
                        : baseColSpan;

                    return (
                      <td
                        key={cellKey}
                        colSpan={colSpan}
                        className={`p-1 border border-black align-top transition-colors ${
                          hasDuplicateConflict || cellPlacements.some((p) => isClashingPlacement(p.id))
                            ? 'bg-rose-50'
                            : 'bg-white'
                        }`}
                      >
                        {hasDuplicateConflict && (
                          <div className="mb-1 px-1.5 py-0.5 rounded bg-rose-600 text-white text-[9px] font-bold">
                            Slot Conflict: {cellPlacements.length} overlapping entries
                          </div>
                        )}
                        <div className="space-y-1">
                          {cellPlacements.map((placement) => {
                            const clashing = isClashingPlacement(placement.id) || hasDuplicateConflict;
                            const batchTag = (placement as any).batch;
                            const isMultiPeriod = (placement.duration || 1) >= 2;
                            return (
                              <div
                                key={placement.id}
                                draggable={!isFinalized}
                                onDragStart={(e) => handlePlacementDragStart(e, placement)}
                                className={`group relative p-1.5 rounded border transition-all min-h-[54px] flex flex-col justify-between ${
                                  isMultiPeriod ? 'items-center text-center bg-primary-subtle/20' : ''
                                } ${
                                  clashing
                                    ? 'border-rose-600 bg-rose-50 text-rose-950 shadow-crisp'
                                    : isMultiPeriod
                                    ? 'border-[#993366]/40 hover:border-[#993366] text-black shadow-xs'
                                    : 'border-neutral-300 bg-white hover:border-[#993366] text-black shadow-xs'
                                } ${isFinalized ? 'cursor-default' : 'cursor-grab active:cursor-grabbing'}`}
                                title={`Draggable Subject Slot:\n${placement.subjectName}\nFaculty: ${placement.facultyName}${placement.room && placement.room !== 'AB-101' && placement.room !== 'AB-103' && !placement.room.toLowerCase().includes('provisional') ? `\nVenue: ${placement.room}` : ''}`}
                              >
                                <div className={`w-full flex items-center gap-1 ${isMultiPeriod ? 'justify-center relative' : 'justify-between'}`}>
                                  <span className="font-mono font-bold text-[#4A1525] text-xs flex items-center gap-1 flex-wrap justify-center">
                                    {placement.subjectCode || placement.subjectName}
                                    {batchTag && (
                                      <span className="text-[9px] px-1 rounded bg-neutral-100 text-neutral-700 font-semibold">
                                        {batchTag}
                                      </span>
                                    )}
                                    {isMultiPeriod && (
                                      <span className="text-[9px] px-1.5 rounded bg-[#993366]/10 text-[#4A1525] font-semibold border border-[#993366]/25">
                                        {placement.duration}P Lab
                                      </span>
                                    )}
                                  </span>
                                  {!isFinalized && (
                                    <div
                                      className={`flex items-center gap-0.5 ${isMultiPeriod ? 'absolute right-0 top-0' : ''}`}
                                      onMouseDown={(e) => e.stopPropagation()}
                                    >
                                      <button
                                        type="button"
                                        onClick={(e) => {
                                          e.stopPropagation();
                                          handleOpenEditModal(placement);
                                        }}
                                        className="p-0.5 text-neutral-500 hover:text-[#4A1525] rounded transition-colors"
                                        title="Edit placement"
                                        aria-label="Edit placement"
                                      >
                                        <Pencil className="w-3 h-3" />
                                      </button>
                                      <button
                                        type="button"
                                        onClick={(e) => {
                                          e.stopPropagation();
                                          handleRemovePlacement(placement.id);
                                        }}
                                        className="opacity-70 group-hover:opacity-100 p-0.5 text-neutral-400 hover:text-rose-600 rounded transition-opacity"
                                        title="Remove placement"
                                        aria-label="Remove placement"
                                      >
                                        <Trash2 className="w-3 h-3" />
                                      </button>
                                    </div>
                                  )}
                                </div>

                                <div
                                  className="text-[10px] font-medium text-black leading-tight line-clamp-2 my-0.5"
                                  title={placement.subjectName}
                                >
                                  {placement.subjectName}
                                </div>

                                <div className={`w-full flex items-center text-[9px] text-neutral-700 font-mono pt-0.5 border-t border-neutral-200 mt-0.5 ${isMultiPeriod ? 'justify-center gap-1.5 flex-wrap' : 'justify-between'}`}>
                                  <span
                                    className={`truncate font-semibold text-black ${isMultiPeriod ? 'max-w-[160px]' : 'max-w-[70px]'}`}
                                    title={placement.facultyName}
                                  >
                                    {placement.facultyName}
                                  </span>
                                  {placement.room && placement.room.trim() && placement.room !== 'AB-101' && placement.room !== 'AB-103' && !placement.room.toLowerCase().includes('provisional') && (
                                    <span className={`text-[8px] px-1 py-0.2 rounded bg-neutral-100 text-neutral-600 ml-0.5 truncate ${isMultiPeriod ? 'max-w-[120px]' : 'max-w-[65px]'}`}>
                                      {placement.room}
                                    </span>
                                  )}
                                </div>

                                {isClashingPlacement(placement.id) && (
                                  <div className="absolute top-1 right-1 px-1.5 py-0.2 rounded bg-rose-600 text-white font-mono text-[8px] font-bold flex items-center gap-0.5 shadow-sm">
                                    <span>⚠️ Clash</span>
                                  </div>
                                )}
                              </div>
                            );
                          })}
                        </div>
                      </td>
                    );
                  }

                  // Empty Droppable Cell
                  return (
                    <td
                      key={period}
                      onDragOver={(e) => {
                        e.preventDefault();
                        if (!isFinalized) setDragOverCell(cellKey);
                      }}
                      onDragLeave={() => setDragOverCell(null)}
                      onDrop={(e) => handleCellDrop(e, day, period)}
                      className={`p-1 border border-black align-middle text-center bg-white transition-all h-[58px] ${
                        isHovered && !isFinalized ? 'bg-pink-50' : 'bg-white'
                      }`}
                    >
                      <div
                        className={`w-full h-full min-h-[50px] rounded border border-dashed flex flex-col items-center justify-center text-[10px] p-0.5 ${
                          isHovered && !isFinalized
                            ? 'border-[#993366] bg-[#EFCDDE]/30 text-[#4A1525]'
                            : 'border-neutral-300 text-neutral-400'
                        }`}
                      >
                        {isHovered && !isFinalized ? (
                          <span className="font-semibold text-[#4A1525] text-[9px]">Drop to Assign</span>
                        ) : (
                          <span className="opacity-40 font-mono text-xs">—</span>
                        )}
                      </div>
                    </td>
                  );
                };

                return (
                  <tr key={day} className="border border-black">
                    {/* Day Column */}
                    <td className="py-2 px-1 font-mono font-bold text-white bg-[#993366] border border-black uppercase text-[10px] whitespace-nowrap text-center w-[84px] min-w-[80px]">
                      {day}
                    </td>

                    {/* Periods 1 & 2 */}
                    {renderPeriodCell(1)}
                    {renderPeriodCell(2)}

                    {/* Break 1: TEA BREAK (Light Pink #EFCDDE) */}
                    <td className="w-[42px] min-w-[40px] max-w-[46px] bg-[#EFCDDE] border border-black text-center align-middle p-0.5 text-[#4A1525] font-mono select-none">
                      <span className="[writing-mode:vertical-rl] rotate-180 text-[8px] font-bold tracking-widest uppercase inline-block whitespace-nowrap py-1">
                        Tea Break
                      </span>
                    </td>

                    {/* Periods 3 & 4 */}
                    {renderPeriodCell(3)}
                    {renderPeriodCell(4)}

                    {/* Break 2: LUNCH BREAK (Light Pink #F0D0E0) */}
                    <td className="w-[42px] min-w-[40px] max-w-[46px] bg-[#F0D0E0] border border-black text-center align-middle p-0.5 text-[#4A1525] font-mono select-none">
                      <span className="[writing-mode:vertical-rl] rotate-180 text-[8px] font-bold tracking-widest uppercase inline-block whitespace-nowrap py-1">
                        Lunch Break
                      </span>
                    </td>

                    {/* Period 5 */}
                    {renderPeriodCell(5)}

                    {/* Break 3: LEISURE BREAK (sacrificed only when a continuous multi-period lab occupies P5–P6+) */}
                    {!sacrificeLeisureForP5Lab && (
                      <td className="w-[42px] min-w-[40px] max-w-[46px] bg-[#F0D0E0] border border-black text-center align-middle p-0.5 text-[#4A1525] font-mono select-none">
                        <span className="[writing-mode:vertical-rl] rotate-180 text-[8px] font-bold tracking-widest uppercase inline-block whitespace-nowrap py-1">
                          Leisure
                        </span>
                      </td>
                    )}

                    {/* Periods 6 & 7 */}
                    {renderPeriodCell(6)}
                    {renderPeriodCell(7)}
                  </tr>
                );
              })}
            </tbody>
          </table>
        </div>
      </div>

      {/* Clash Analysis & Resolution Card */}
      {hasRunClashCheck && (
        <div className="p-3.5 bg-surface rounded-card border border-border-beige shadow-crisp space-y-2.5">
          <div className="flex items-center justify-between">
            <div className="flex items-center gap-2">
              <AlertTriangle className={`w-4 h-4 ${clashes.length > 0 ? 'text-rose-600' : 'text-emerald-600'}`} />
              <h3 className="font-headline text-sm font-semibold text-primary">
                Clash Analysis &amp; Cross-Cycle Validation Engine
              </h3>
            </div>
            <span
              className={`text-xs font-mono font-semibold px-2 py-0.5 rounded ${
                clashes.length > 0
                  ? 'bg-rose-100 text-rose-800 border border-rose-300'
                  : 'bg-emerald-100 text-emerald-800 border border-emerald-300'
              }`}
            >
              {clashes.length === 0 ? '0 Clashes Detected' : `${clashes.length} Active Conflict(s)`}
            </span>
          </div>

          {clashes.length === 0 ? (
            <div className="p-2.5 bg-emerald-50 border border-emerald-200 rounded text-xs text-emerald-900 flex items-center gap-2">
              <CheckCircle2 className="w-4 h-4 text-emerald-700 flex-shrink-0" />
              <span>
                Zero clashes found! All faculty members and room assignments in {cycle} Cycle ({selectedSection}) are free from conflicts across all {cycle} sections and {otherCycle} Cycle timetables.
              </span>
            </div>
          ) : (
            <div className="space-y-2">
              <p className="text-xs text-ink-muted">
                The following schedule conflicts were identified across {cycle} sections or cross-cycle allocations with {otherCycle} Cycle:
              </p>
              <div className="grid grid-cols-1 md:grid-cols-2 gap-2">
                {clashes.map((c, i) => (
                  <div
                    key={i}
                    className="p-2.5 bg-rose-50 border border-rose-300 rounded text-xs text-rose-950 space-y-1"
                  >
                    <div className="flex items-center justify-between font-mono font-bold text-[11px]">
                      <span>{c.facultyName}</span>
                      <span className="text-rose-800">
                        {c.day} (Period {c.startPeriod})
                      </span>
                    </div>
                    <p className="text-[11px] leading-tight text-rose-900">{c.reason}</p>
                    <div className="text-[10px] text-rose-800 font-mono pt-0.5">
                      Conflicting Target: {c.conflictingCycle} Cycle ({c.conflictingSection}) • Subject: {c.conflictingSubject}
                    </div>
                  </div>
                ))}
              </div>
            </div>
          )}
        </div>
      )}

      {/* Automatically Generated Placed Subjects Table (Table 1 VTU Format) */}
      <GeneratorCourseTable
        courses={generatorCourses}
        title={`Placed Courses & Faculty Assignment Summary — ${cycle} Cycle (${selectedSection})`}
        subtitle="Table 1 (VTU Format)"
        emptyMessage="No eligible subjects added to this class timetable yet."
      />
      </div>

      {/* Edit Placement Modal */}
      {editingPlacement && (() => {
        const selectedEditSub = subjects.find(
          (s) =>
            s.id === editSubjectId ||
            (s.code && s.code.trim().toUpperCase() === editSubjectId.trim().toUpperCase())
        );
        const isNssPlacement =
          String((editingPlacement as any).session_type || '').toUpperCase() === 'NSS' ||
          String(editingPlacement.subjectId || '').toLowerCase() === 'inst_nss' ||
          String(editingPlacement.subjectCode || '').toUpperCase() === 'NSS';
        const isLabPlacement =
          !isNssPlacement &&
          Boolean(
            (editingPlacement as any).is_lab ||
              (editingPlacement as any).is_practical ||
              (editingPlacement as any).labId ||
              (editingPlacement.duration || 1) >= 2 ||
              (selectedEditSub?.type || '').toLowerCase().includes('lab') ||
              (selectedEditSub?.type || '').toLowerCase().includes('practical')
          );
        const allocatedFacNames = selectedEditSub?.facultyNames || [];
        return (
          <div className="fixed inset-0 z-50 bg-black/40 backdrop-blur-sm flex items-center justify-center p-4">
            <div className="bg-surface rounded-card border border-border-beige shadow-crisp max-w-md w-full p-5 space-y-4 animate-scale-up">
              <div className="flex items-center justify-between pb-3 border-b border-border-beige">
                <div>
                  <span className="text-[10px] font-mono uppercase tracking-wider text-ink-light">
                    Edit Timetable Placement
                  </span>
                  <h3 className="font-headline text-lg font-semibold text-primary">
                    {editingPlacement.day} • Period {editingPlacement.startPeriod}
                    {(editingPlacement.duration || 1) > 1
                      ? `–${editingPlacement.startPeriod + (editingPlacement.duration || 1) - 1}`
                      : ''}
                  </h3>
                </div>
                <button
                  type="button"
                  onClick={() => setEditingPlacement(null)}
                  className="text-ink-muted hover:text-ink p-1"
                  aria-label="Close edit modal"
                >
                  <X className="w-4 h-4" />
                </button>
              </div>

              <div className="space-y-3 text-xs">
                {/* Subject / Course */}
                <div>
                  <label className="block text-[11px] font-mono uppercase tracking-wider text-ink-muted mb-1 font-semibold">
                    Subject / Course
                  </label>
                  <select
                    value={editSubjectId}
                    onChange={(e) => {
                      const nextId = e.target.value;
                      setEditSubjectId(nextId);
                      const nextSub = subjects.find(
                        (s) =>
                          s.id === nextId ||
                          (s.code && s.code.trim().toUpperCase() === nextId.trim().toUpperCase())
                      );
                      if (nextSub && nextSub.facultyNames && nextSub.facultyNames.length > 0) {
                        setEditFaculty(nextSub.facultyNames[0]);
                      }
                    }}
                    className="w-full px-3 py-2 text-xs bg-canvas rounded border border-border-beige text-ink font-semibold focus:outline-none focus:border-primary"
                  >
                    {!selectedEditSub && (
                      <option value={editSubjectId}>
                        {editingPlacement.subjectName}
                        {editingPlacement.subjectCode ? ` (${editingPlacement.subjectCode})` : ''}
                      </option>
                    )}
                    {subjects.map((sub) => (
                      <option key={sub.id} value={sub.id}>
                        {sub.name}{sub.code ? ` (${sub.code})` : ''}
                      </option>
                    ))}
                  </select>
                </div>

                {/* Assigned Faculty */}
                <div>
                  <label className="block text-[11px] font-mono uppercase tracking-wider text-ink-muted mb-1 font-semibold">
                    Assigned Faculty
                  </label>
                  <select
                    value={editFaculty}
                    onChange={(e) => setEditFaculty(e.target.value)}
                    className="w-full px-3 py-2 text-xs bg-canvas rounded border border-border-beige text-ink font-semibold focus:outline-none focus:border-primary"
                  >
                    {editFaculty &&
                      !allocatedFacNames.includes(editFaculty) &&
                      !registeredFaculty.includes(editFaculty) && (
                        <option value={editFaculty}>{editFaculty}</option>
                      )}
                    {allocatedFacNames.map((fn) => (
                      <option key={fn} value={fn}>
                        {fn} (Allocated)
                      </option>
                    ))}
                    {basicScienceNames.length > 0 && (
                      <optgroup label="Basic Science Faculty">
                        {basicScienceNames
                          .filter((r) => !allocatedFacNames.includes(r))
                          .map((r) => (
                            <option key={r} value={r}>
                              {r}
                            </option>
                          ))}
                      </optgroup>
                    )}
                    {otherDepartmentNames.length > 0 && (
                      <optgroup label="Faculty from Other Departments">
                        {otherDepartmentNames
                          .filter((r) => !allocatedFacNames.includes(r))
                          .map((r) => (
                            <option key={r} value={r}>
                              {r}
                            </option>
                          ))}
                      </optgroup>
                    )}
                  </select>
                </div>

                {/* Batch (shown only for Lab / Practical placements) */}
                {isLabPlacement && (
                  <div>
                    <label className="block text-[11px] font-mono uppercase tracking-wider text-ink-muted mb-1 font-semibold">
                      Lab Batch
                    </label>
                    <select
                      value={editBatch}
                      onChange={(e) => setEditBatch(e.target.value)}
                      className="w-full px-3 py-2 text-xs bg-canvas rounded border border-border-beige text-ink font-semibold focus:outline-none focus:border-primary"
                    >
                      <option value="">Whole Section</option>
                      <option value="B1">Batch B1</option>
                      <option value="B2">Batch B2</option>
                    </select>
                  </div>
                )}

                {/* Laboratory / Classroom */}
                <div>
                  <TimetableRoomSelector
                    value={editRoom}
                    onChange={setEditRoom}
                    departmentId="dept_basic_science"
                    isLab={isLabPlacement}
                    day={editingPlacement.day}
                    period={editingPlacement.startPeriod}
                    duration={editingPlacement.duration || 1}
                    excludeSlotId={editingPlacement.id}
                    onClashStatusChange={(hasClash, msg) => setEditRoomClash(hasClash ? (msg || 'Room clash') : null)}
                  />
                </div>
              </div>

              <div className="flex items-center justify-end gap-2.5 pt-3 border-t border-border-beige">
                <button
                  type="button"
                  onClick={() => setEditingPlacement(null)}
                  className="px-3.5 py-1.5 text-xs rounded border border-border-beige text-ink-muted hover:bg-canvas-muted transition-colors"
                >
                  Cancel
                </button>
                <button
                  type="button"
                  onClick={handleSaveEditedPlacement}
                  disabled={Boolean(editRoomClash)}
                  className="px-4 py-1.5 text-xs font-semibold rounded bg-primary hover:bg-primary-hover text-white transition-colors shadow-crisp-sm disabled:opacity-50"
                >
                  Save Changes
                </button>
              </div>
            </div>
          </div>
        );
      })()}

      {/* Drop Placement Confirmation Modal */}
      {pendingDrop && (
        <div className="fixed inset-0 z-50 bg-black/40 backdrop-blur-sm flex items-center justify-center p-4">
          <div className="bg-surface rounded-card border border-border-beige shadow-crisp max-w-md w-full p-5 space-y-4 animate-scale-up">
            <div className="flex items-center justify-between pb-3 border-b border-border-beige">
              <div>
                <span className="text-[10px] font-mono uppercase tracking-wider text-ink-light">
                  Confirm Timetable Placement
                </span>
                <h3 className="font-headline text-lg font-semibold text-primary">
                  {pendingDrop.subject.name}{pendingDrop.subject.code ? ` (${pendingDrop.subject.code})` : ''}
                </h3>
              </div>
              <button
                type="button"
                onClick={() => setPendingDrop(null)}
                className="text-ink-muted hover:text-ink p-1"
              >
                <X className="w-4 h-4" />
              </button>
            </div>

            <div className="space-y-3 text-xs">
              <div className="p-2.5 bg-canvas-muted rounded font-mono text-[11px] flex justify-between">
                <span>
                  Slot: <strong className="text-ink">{pendingDrop.day}</strong>
                </span>
                <span>
                  Start Period: <strong className="text-ink">Period {pendingDrop.startPeriod}</strong>
                </span>
              </div>

              {/* Faculty Selector */}
              <div>
                <label className="block text-[11px] font-mono uppercase tracking-wider text-ink-muted mb-1 font-semibold">
                  Assigned Faculty
                </label>
                <select
                  value={modalFaculty}
                  onChange={(e) => setModalFaculty(e.target.value)}
                  className="w-full px-3 py-2 text-xs bg-canvas rounded border border-border-beige text-ink font-semibold focus:outline-none focus:border-primary"
                >
                  {pendingDrop.subject.facultyNames?.map((fn) => (
                    <option key={fn} value={fn}>
                      {fn} (Allocated on Page 1)
                    </option>
                  ))}
                  {basicScienceNames.length > 0 && (
                    <optgroup label="Basic Science Faculty">
                      {basicScienceNames
                        .filter((r) => !pendingDrop.subject.facultyNames?.includes(r))
                        .map((r) => (
                          <option key={r} value={r}>
                            {r}
                          </option>
                        ))}
                    </optgroup>
                  )}
                  {otherDepartmentNames.length > 0 && (
                    <optgroup label="Faculty from Other Departments">
                      {otherDepartmentNames
                        .filter((r) => !pendingDrop.subject.facultyNames?.includes(r))
                        .map((r) => (
                          <option key={r} value={r}>
                            {r}
                          </option>
                        ))}
                    </optgroup>
                  )}
                </select>
              </div>

              {/* Duration */}
              <div>
                <label className="block text-[11px] font-mono uppercase tracking-wider text-ink-muted mb-1 font-semibold">
                  Slot Duration
                </label>
                <select
                  value={modalDuration}
                  onChange={(e) => setModalDuration(Number(e.target.value))}
                  className="w-full px-3 py-2 text-xs bg-canvas rounded border border-border-beige text-ink focus:outline-none focus:border-primary"
                >
                  <option value={1}>1 Period (Standard Theory — 55 min)</option>
                  <option value={2}>2 Consecutive Periods (Lab / Workshop)</option>
                  {(() => {
                    const codeU = String(pendingDrop?.subject.code || '').trim().toUpperCase();
                    const nameU = String(pendingDrop?.subject.name || '').trim().toUpperCase();
                    const isCaed =
                      codeU.startsWith('25MECC13') ||
                      codeU.includes('MECC13') ||
                      /\bCAED\b/.test(codeU) ||
                      nameU.includes('COMPUTER AIDED ENGINEERING DRAWING') ||
                      /\bCAED\b/.test(nameU);
                    return isCaed ? (
                      <option value={3}>3 Consecutive Periods (CAED Lab)</option>
                    ) : null;
                  })()}
                </select>
              </div>

              {/* Classroom / Lab Room */}
              <div className="sm:col-span-2">
                <TimetableRoomSelector
                  value={modalRoom}
                  onChange={setModalRoom}
                  departmentId="dept_basic_science"
                  isLab={
                    modalDuration >= 2 ||
                    (pendingDrop?.subject.type || '').toLowerCase().includes('lab') ||
                    (pendingDrop?.subject.type || '').toLowerCase().includes('practical')
                  }
                  day={pendingDrop?.day}
                  period={pendingDrop?.startPeriod}
                  duration={modalDuration}
                  onClashStatusChange={(hasClash, msg) => setModalRoomClash(hasClash ? (msg || 'Room clash') : null)}
                />
              </div>
            </div>

            <div className="flex items-center justify-end gap-2.5 pt-3 border-t border-border-beige">
              <button
                type="button"
                onClick={() => setPendingDrop(null)}
                className="px-3.5 py-1.5 text-xs rounded border border-border-beige text-ink-muted hover:bg-canvas-muted transition-colors"
              >
                Cancel
              </button>
              <button
                type="button"
                onClick={handleConfirmPlacement}
                disabled={Boolean(modalRoomClash)}
                className="px-4 py-1.5 text-xs font-semibold rounded bg-primary hover:bg-primary-hover text-white transition-colors shadow-crisp-sm disabled:opacity-50"
              >
                Confirm Placement
              </button>
            </div>
          </div>
        </div>
      )}

      {/* Add Section Modal */}
      {showAddSectionModal && (
        <div className="fixed inset-0 z-50 bg-black/40 backdrop-blur-sm flex items-center justify-center p-4">
          <div className="bg-surface rounded-card border border-border-beige shadow-crisp max-w-sm w-full p-5 space-y-4 animate-scale-up">
            <div className="flex items-center justify-between pb-2 border-b border-border-beige">
              <h3 className="font-headline text-base font-semibold text-primary">
                Add Section for {cycle} Cycle
              </h3>
              <button
                type="button"
                onClick={() => setShowAddSectionModal(false)}
                className="text-ink-muted hover:text-ink"
              >
                <X className="w-4 h-4" />
              </button>
            </div>
            <div>
              <label className="block text-[11px] font-mono uppercase tracking-wider text-ink-muted mb-1 font-semibold">
                Section Name
              </label>
              <input
                type="text"
                value={newSectionName}
                onChange={(e) => setNewSectionName(e.target.value)}
                placeholder="e.g. Section E, Section F"
                className="w-full px-3 py-2 text-xs bg-canvas rounded border border-border-beige text-ink focus:outline-none focus:border-primary"
                autoFocus
              />
            </div>
            <div className="flex items-center justify-end gap-2 pt-2 border-t border-border-beige">
              <button
                type="button"
                onClick={() => setShowAddSectionModal(false)}
                className="px-3 py-1.5 text-xs rounded border border-border-beige text-ink-muted hover:bg-canvas-muted"
              >
                Cancel
              </button>
              <button
                type="button"
                onClick={handleAddSection}
                className="px-4 py-1.5 text-xs font-semibold rounded bg-primary hover:bg-primary-hover text-white shadow-crisp-sm"
              >
                Add Section
              </button>
            </div>
          </div>
        </div>
      )}

      {/* Natural Language Constraint Manager Modal */}
      <NaturalLanguageConstraintManager
        isOpen={isConstraintManagerOpen}
        onClose={() => setIsConstraintManagerOpen(false)}
        departmentId="dept_basic_science"
        departmentCode={cycle.toUpperCase()}
        onConstraintsChanged={() => {}}
      />
      <ClearTimetableConfirmModal
        isOpen={showClearConfirm}
        isClearing={isSaving}
        sectionLabel={`${cycle} Cycle (${selectedSection})`}
        onCancel={() => setShowClearConfirm(false)}
        onConfirm={() => void handleConfirmClearAll()}
      />
    </div>
  );
};
