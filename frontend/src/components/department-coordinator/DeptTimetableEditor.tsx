import React, { useState, useEffect, useMemo, useRef } from 'react';
import {
  Save,
  Wand2,
  AlertTriangle,
  CheckCircle2,
  GripVertical,
  Calendar,
  X,
  Trash2,
  Pencil,
  Loader2,
  Sparkles,
} from 'lucide-react';
import { useWorkflow } from '../../context/WorkflowContext';
import { useDragAutoScroll } from '../../hooks/useDragAutoScroll';
import {
  DeptPlacement,
  DeptSectionTimetable,
} from '../../data/workflowDemoData';
import { GeneratorCourseTable, GeneratorCourseItem } from '../common/GeneratorCourseTable';
import { TimetableRoomSelector } from '../common/TimetableRoomSelector';
import { NaturalLanguageConstraintManager } from '../common/NaturalLanguageConstraintManager';
import { ClearTimetableConfirmModal } from '../common/ClearTimetableConfirmModal';
import { aqsApi } from '../../services/api';
import { resolveSectionAllocation, shouldApplyRemotePlacements, mergeConsecutiveLabPlacements, violatesProtectedBreak } from '../../utils/syncIntegrity';

const ACADEMIC_YEARS = ['2026–2027', '2025–2026', '2027–2028'];
const STUDENT_YEARS = ['Second Year', 'Third Year', 'Fourth Year'];
const SEMESTERS = ['Odd Semester', 'Even Semester'];
const DAYS = ['Monday', 'Tuesday', 'Wednesday', 'Thursday', 'Friday', 'Saturday'] as const;

interface ClashRecord {
  placementId: string;
  day: string;
  period: number;
  facultyName: string;
  conflictingSection: string;
  conflictingSubject: string;
  reason: string;
}

export const DeptTimetableEditor: React.FC = () => {
  const {
    activeDepartmentId,
    activeDepartmentCode,
    deptSubjects,
    deptTimetables,
    departmentFaculty,
    crossDepartmentFaculty,
    labs,
    rooms,
    subjectAllocations,
    saveDeptSectionTimetable,
    publishDeptSectionTimetable,
    unpublishDeptSectionTimetable,
    syncStatus,
    isBackendConnected,
    backendSyncError,
    refreshBackendData,
  } = useWorkflow();

  // Automatic scrolling during timetable drag-and-drop
  useDragAutoScroll();

  // Selectors
  const [selectedAcademicYear, setSelectedAcademicYear] = useState('2026–2027');
  const [selectedSemester, setSelectedSemester] = useState('Odd Semester');
  const [selectedStudentYear, setSelectedStudentYear] = useState('Second Year');
  const [selectedSection, setSelectedSection] = useState('Section A');

  // Dynamic sections
  const [sections] = useState<string[]>(['Section A', 'Section B']);

  // Composite key for department section (canonical normalized department tag)
  const deptCodeTag = activeDepartmentCode
    ? activeDepartmentCode.replace(/^dept_/i, '').replace(/[^a-z0-9]/gi, '').toUpperCase()
    : 'UNRESOLVED';
  const timetableKey = `${selectedAcademicYear}_${selectedStudentYear}_${selectedSemester}_${deptCodeTag}_${selectedSection}`;

  // Local Placements and Status
  const [placements, setPlacements] = useState<DeptPlacement[]>([]);
  const [isPublished, setIsPublished] = useState(false);
  const [isDraft, setIsDraft] = useState(true);
  const [isSaving, setIsSaving] = useState(false);

  // Status notifications
  const [toastMsg, setToastMsg] = useState<{ type: 'success' | 'error' | 'info'; text: string } | null>(null);

  // Clash Detection State
  const [clashes, setClashes] = useState<ClashRecord[]>([]);
  const [hasRunClashCheck, setHasRunClashCheck] = useState(false);
  const [isGenerating, setIsGenerating] = useState(false);
  const [showClearConfirm, setShowClearConfirm] = useState(false);

  // Soft Constraints Modal State
  const [isConstraintManagerOpen, setIsConstraintManagerOpen] = useState(false);

  // Drag-and-drop / Drop Modal
  const [pendingDrop, setPendingDrop] = useState<{
    day: (typeof DAYS)[number];
    startPeriod: number;
    subjectId?: string;
    subjectCode?: string;
    subjectTitle: string;
    facultyName: string;
    venue: string;
  } | null>(null);

  const [modalDuration, setModalDuration] = useState<number>(1);
  const [modalRoom, setModalRoom] = useState<string>('');
  const [modalRoomClash, setModalRoomClash] = useState<string | null>(null);
  const [dragOverCell, setDragOverCell] = useState<string | null>(null);

  // Edit Placement Modal State
  const [editingPlacement, setEditingPlacement] = useState<(DeptPlacement & { batch?: string | null }) | null>(null);
  const [editSubjectId, setEditSubjectId] = useState<string>('');
  const [editFaculty, setEditFaculty] = useState<string>('');
  const [editRoom, setEditRoom] = useState<string>('');
  const [editBatch, setEditBatch] = useState<string>('');
  const [editRoomClash, setEditRoomClash] = useState<string | null>(null);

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

  // Sync when key changes or when deptTimetables updates (preserving unsaved local edits)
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

    const existing = deptTimetables[timetableKey];
    if (existing) {
      setPlacements(existing.placements || []);
      setIsPublished(existing.isPublished || false);
      setIsDraft(existing.isDraft !== false);
    } else {
      setPlacements([]);
      setIsPublished(false);
      setIsDraft(true);
    }
    setClashes([]);
    setHasRunClashCheck(false);
  }, [timetableKey, deptTimetables, selectedSection]);

  // Page 3 subjects for tray (with section-specific saved faculty allocations overlaid)
  const availableTraySubjects = useMemo(() => {
    if (!activeDepartmentId) return [];
    const targetSem = selectedStudentYear === 'Second Year'
      ? (selectedSemester.toLowerCase().includes('even') ? 4 : 3)
      : selectedStudentYear === 'Third Year'
      ? (selectedSemester.toLowerCase().includes('even') ? 6 : 5)
      : (selectedSemester.toLowerCase().includes('even') ? 8 : 7);

    return deptSubjects
      .filter((s) => {
        if (s.semesterNumber !== undefined) {
          return s.semesterNumber === targetSem;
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
  }, [activeDepartmentId, deptSubjects, subjectAllocations, selectedAcademicYear, selectedStudentYear, selectedSemester, selectedSection]);

  // Generator Course Table Items (Only Include Subjects Actually Added to this Class Timetable)
  // Strictly includes a subject ONLY when ALL these conditions are met:
  // 1. The subject has actually been added/placed into the currently selected class timetable (placements).
  // 2. The subject has a valid, non-empty course code (empty course codes are strictly excluded).
  // 3. The subject belongs to the selected class's student year, semester, and section.
  // 4. The subject is a valid active subject in the project data model.
  const generatorCourses = useMemo<GeneratorCourseItem[]>(() => {
    if (!placements || placements.length === 0) {
      return [];
    }

    const list: GeneratorCourseItem[] = [];
    const seenCodes = new Set<string>();

    placements.forEach((p) => {
      // Find matching subject in deptSubjects
      const matchedSub = deptSubjects.find(
        (s) =>
          (p.subjectId && s.id === p.subjectId) ||
          (s.courseCode && p.subjectCode && s.courseCode.trim().toUpperCase() === p.subjectCode.trim().toUpperCase()) ||
          s.courseTitle === p.subjectTitle
      );

      // Rule 2: Must have a valid, non-empty course code
      // If code was cleared or is missing, strictly exclude
      const courseCode = (matchedSub?.courseCode || p.subjectCode || '').trim();
      if (!courseCode) {
        return;
      }

      // Rule 3: Must belong to selected class's student year, semester, and academic year
      if (matchedSub) {
        if ((matchedSub as any).academicYear && (matchedSub as any).academicYear !== selectedAcademicYear) {
          return;
        }
        if (matchedSub.studentYear && matchedSub.studentYear !== selectedStudentYear) {
          return;
        }
        if (matchedSub.semester && matchedSub.semester !== selectedSemester) {
          return;
        }
      }

      // Deduplicate by courseCode
      const codeKey = courseCode.toUpperCase();
      if (seenCodes.has(codeKey)) {
        return;
      }
      seenCodes.add(codeKey);

      // Collect all faculty assigned to this subject across placements in this class
      const matchingPlacements = placements.filter(
        (pl) =>
          (pl.subjectCode && pl.subjectCode.trim().toUpperCase() === codeKey) ||
          (pl.subjectId && pl.subjectId === p.subjectId) ||
          pl.subjectTitle === p.subjectTitle
      );
      const placedFaculty = Array.from(new Set(matchingPlacements.map((pl) => pl.facultyName).filter(Boolean)));
      const finalFaculty = placedFaculty.length > 0 ? placedFaculty.join(', ') : (p.facultyName || matchedSub?.assignedFaculty || 'Staff');

      const ltp = matchedSub?.ltp || (matchedSub?.type?.toLowerCase().includes('lab') ? '0:0:2' : (p.isLockedSlot ? '—' : '3:0:0'));
      const courseType = p.isLockedSlot ? 'Institutional' : (matchedSub?.type || 'Core');
      const credit =
        matchedSub?.credits !== undefined && matchedSub?.credits !== null && matchedSub?.credits !== ''
          ? matchedSub.credits
          : (p.isLockedSlot ? '—' : (matchedSub?.type?.toLowerCase().includes('lab') ? 1.5 : 3));

      list.push({
        id: matchedSub?.id || p.subjectId || p.id,
        courseCode,
        courseName: matchedSub?.courseTitle || p.subjectTitle || p.subjectCode || 'Course',
        ltp,
        courseType,
        credit,
        facultyName: finalFaculty,
      });
    });

    return list;
  }, [placements, deptSubjects, selectedStudentYear, selectedSemester]);

  // Drag handlers
  const handleTrayDragStart = (e: React.DragEvent, sub: (typeof availableTraySubjects)[0]) => {
    if (isPublished) return;
    const data = JSON.stringify({
      subjectId: sub.id,
      courseCode: sub.courseCode || '',
      courseTitle: sub.courseTitle,
      assignedFaculty: sub.assignedFaculty,
      venue: sub.venue,
    });
    e.dataTransfer.setData('text/plain', data);
    e.dataTransfer.effectAllowed = 'copy';
  };

  // Drag placed cell to move (matches Basic Science CycleTimetableEditor)
  const handlePlacementDragStart = (e: React.DragEvent, placement: DeptPlacement) => {
    if (isPublished) return;
    e.dataTransfer.setData(
      'application/json',
      JSON.stringify({ type: 'MOVE_PLACEMENT', placementId: placement.id })
    );
    e.dataTransfer.effectAllowed = 'move';
  };

  const handleDragOver = (e: React.DragEvent, cellId: string) => {
    e.preventDefault();
    setDragOverCell(cellId);
  };

  const handleDragLeave = () => {
    setDragOverCell(null);
  };

  const handleDrop = (
    e: React.DragEvent,
    day: (typeof DAYS)[number],
    startPeriod: number
  ) => {
    e.preventDefault();
    setDragOverCell(null);
    if (isPublished) return;

    try {
      const jsonRaw = e.dataTransfer.getData('application/json');
      if (jsonRaw) {
        const data = JSON.parse(jsonRaw);
        if (data.type === 'MOVE_PLACEMENT') {
          const moveId = data.placementId;
          const target = placements.find((p) => p.id === moveId);
          if (!target) return;

          const dur = target.duration || 1;
          if (violatesProtectedBreak(startPeriod, dur)) {
            setToastMsg({
              type: 'error',
              text: 'Cannot place this session: Tea break and lunch break are protected institutional periods.',
            });
            setTimeout(() => setToastMsg(null), 4000);
            return;
          }

          const targetBatch = String((target as any).batch || 'WHOLE_SECTION').toUpperCase();
          const overlapping = placements.filter((p) => {
            if (p.id === moveId || p.day !== day) return false;
            const overlapsTime =
              Math.max(p.startPeriod, startPeriod) <
              Math.min(p.startPeriod + p.duration, startPeriod + dur);
            if (!overlapsTime) return false;
            const pBatch = String((p as any).batch || 'WHOLE_SECTION').toUpperCase();
            return targetBatch === 'WHOLE_SECTION' || pBatch === 'WHOLE_SECTION' || targetBatch === pBatch;
          });

          if (overlapping.some((p) => p.isLockedSlot)) {
            setToastMsg({
              type: 'error',
              text: `Cannot move "${target.subjectCode || target.subjectTitle}": destination overlaps an institutional fixed slot.`,
            });
            setTimeout(() => setToastMsg(null), 4000);
            return;
          }

          const overlappingIds = new Set(overlapping.map((p) => p.id));
          isDirtyRef.current = true;
          setPlacements((prev) =>
            prev
              .filter((p) => !overlappingIds.has(p.id))
              .map((p) => (p.id === moveId ? { ...p, day, startPeriod } : p))
          );
          setToastMsg({
            type: overlappingIds.size > 0 ? 'info' : 'success',
            text:
              overlappingIds.size > 0
                ? `Moved "${target.subjectCode || target.subjectTitle}" to ${day} Period ${startPeriod}. Replaced ${overlappingIds.size} overlapping placement(s).`
                : `Moved "${target.subjectCode || target.subjectTitle}" to ${day} Period ${startPeriod}.`,
          });
          setTimeout(() => setToastMsg(null), 3500);
          return;
        }
      }

      const dataStr = e.dataTransfer.getData('text/plain');
      if (!dataStr) return;
      const parsed = JSON.parse(dataStr);
      setPendingDrop({
        day,
        startPeriod,
        subjectId: parsed.subjectId,
        subjectCode: parsed.courseCode || '',
        subjectTitle: parsed.courseTitle,
        facultyName: parsed.assignedFaculty || 'Unassigned',
        venue: parsed.venue && parsed.venue !== 'LH-201' ? parsed.venue : '',
      });
      setModalDuration(1);
      setModalRoom(parsed.venue && parsed.venue !== 'LH-201' ? parsed.venue : '');
    } catch (err) {
      console.error('Error handling drop', err);
    }
  };

  const handleConfirmDrop = () => {
    if (!pendingDrop) return;
    if (modalRoomClash) {
      setToastMsg({
        type: 'error',
        text: `Cannot confirm placement: ${modalRoomClash}`,
      });
      return;
    }
    const { day, startPeriod, subjectId, subjectCode, subjectTitle, facultyName } = pendingDrop;
    if (violatesProtectedBreak(startPeriod, modalDuration)) {
      setToastMsg({
        type: 'error',
        text: 'Cannot place this session: Tea break and lunch break are protected institutional periods.',
      });
      return;
    }

    // Remove any overlapping placements
    const filtered = placements.filter((p) => {
      if (p.day !== day) return true;
      const pStart = p.startPeriod;
      const pEnd = pStart + p.duration - 1;
      const newStart = startPeriod;
      const newEnd = startPeriod + modalDuration - 1;
      const overlaps = Math.max(pStart, newStart) <= Math.min(pEnd, newEnd);
      return !overlaps;
    });

    const newPlacement: DeptPlacement = {
      id: `dp-${Date.now()}`,
      day,
      startPeriod,
      duration: modalDuration,
      subjectId,
      subjectCode: subjectCode || '',
      subjectTitle,
      facultyName,
      room: modalRoom.trim() || undefined,
    };

    isDirtyRef.current = true;
    setPlacements([...filtered, newPlacement]);
    setPendingDrop(null);
    setToastMsg({
      type: 'success',
      text: `Placed ${subjectTitle}${subjectCode ? ` (${subjectCode})` : ''} on ${day} Period ${startPeriod}.`,
    });
    setTimeout(() => setToastMsg(null), 3000);
  };

  const handleDeletePlacement = (placementId: string) => {
    if (isPublished) return;
    const target = placements.find((p) => p.id === placementId);
    isDirtyRef.current = true;
    setPlacements((prev) => prev.filter((p) => p.id !== placementId));
    setToastMsg({
      type: 'info',
      text: `Removed "${target?.subjectCode || target?.subjectTitle || 'placement'}" from timetable. Click "Save Draft" to persist.`,
    });
    setTimeout(() => setToastMsg(null), 3500);
  };

  const isCrossDeptEditableSubject = (sub?: { type?: string; isPlacement?: boolean; isOpenElective?: boolean }) => {
    if (!sub) return false;
    return Boolean(
      sub.isPlacement ||
        sub.isOpenElective ||
        sub.type === 'Placement' ||
        sub.type === 'Open Elective'
    );
  };

  const handleOpenEditModal = (placement: DeptPlacement & { batch?: string | null }) => {
    if (isPublished) return;
    setEditingPlacement(placement);
    setEditSubjectId(placement.subjectId || placement.subjectCode || '');
    setEditFaculty(placement.facultyName || '');
    setEditRoom(placement.room || '');
    setEditBatch(placement.batch ? String(placement.batch) : '');
    setEditRoomClash(null);
  };

  const handleSaveEditedPlacement = () => {
    if (!editingPlacement || isPublished) return;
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

    const matchedSub =
      availableTraySubjects.find(
        (s) =>
          s.id === editSubjectId ||
          (s.courseCode && s.courseCode.trim().toUpperCase() === editSubjectId.trim().toUpperCase())
      ) ||
      deptSubjects.find(
        (s) =>
          s.id === editSubjectId ||
          (s.courseCode && s.courseCode.trim().toUpperCase() === editSubjectId.trim().toUpperCase())
      );

    const nextSubjectId = matchedSub?.id || editingPlacement.subjectId;
    const nextSubjectCode = matchedSub?.courseCode ?? editingPlacement.subjectCode;
    const nextSubjectTitle = matchedSub?.courseTitle || editingPlacement.subjectTitle;
    const nextFacultyName = editFaculty.trim() || 'Unassigned';

    const allowCrossDept = isCrossDeptEditableSubject(matchedSub as any);
    const eligibleFacPool = allowCrossDept
      ? (crossDepartmentFaculty.length > 0 ? crossDepartmentFaculty : departmentFaculty)
      : departmentFaculty.filter((f) => !activeDepartmentId || f.department === activeDepartmentId || !f.department);

    if (
      nextFacultyName !== 'Unassigned' &&
      nextFacultyName !== editingPlacement.facultyName &&
      !eligibleFacPool.some((f) => f.name?.trim().toLowerCase() === nextFacultyName.toLowerCase())
    ) {
      setToastMsg({
        type: 'error',
        text: `Faculty "${nextFacultyName}" is not eligible for this ${allowCrossDept ? 'Placement/Open Elective' : 'department'} subject.`,
      });
      return;
    }

    const allFac = [...departmentFaculty, ...crossDepartmentFaculty];
    const matchedFac = allFac.find(
      (f) => f.name?.trim().toLowerCase() === nextFacultyName.toLowerCase()
    );
    const nextBatch = editBatch.trim() ? editBatch.trim().toUpperCase() : null;

    // Validate batch/section overlap against other placements on the same day/period window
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
        text: `Batch conflict on ${editingPlacement.day} Period ${editingPlacement.startPeriod} with ${batchConflict.subjectCode || batchConflict.subjectTitle}.`,
      });
      return;
    }

    // Validate faculty double-booking within this section timetable
    if (nextFacultyName !== 'Unassigned') {
      const facConflict = overlapping.find(
        (p) => p.facultyName.trim().toLowerCase() === nextFacultyName.toLowerCase()
      );
      if (facConflict) {
        setToastMsg({
          type: 'error',
          text: `Faculty clash: ${nextFacultyName} is already scheduled for ${facConflict.subjectCode || facConflict.subjectTitle} at this time.`,
        });
        return;
      }
    }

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
          dur >= 2 ||
          (matchedSub?.type || '').toLowerCase().includes('lab') ||
          (matchedSub?.type || '').toLowerCase().includes('practical')
      );
    const trimmedRoom = editRoom.trim();
    const matchedLab = isLabPlacement
      ? labs.find((l) => l.name === trimmedRoom || l.id === trimmedRoom || (l as any).lab_code === trimmedRoom)
      : undefined;
    const matchedRoom = !isLabPlacement
      ? rooms.find((r) => r.name === trimmedRoom || r.id === trimmedRoom || (r as any).room_number === trimmedRoom)
      : undefined;

    const updatedPlacement: DeptPlacement & { batch?: string | null } = {
      ...editingPlacement,
      subjectId: nextSubjectId,
      subjectCode: nextSubjectCode,
      subjectTitle: nextSubjectTitle,
      facultyName: nextFacultyName,
      facultyId: matchedFac?.id ?? (nextFacultyName === editingPlacement.facultyName ? editingPlacement.facultyId : undefined),
      room: trimmedRoom || undefined,
      roomId: !isLabPlacement
        ? (matchedRoom?.id ?? (trimmedRoom === (editingPlacement.room || '') ? editingPlacement.roomId : undefined))
        : undefined,
      labId: isLabPlacement
        ? (matchedLab?.id ?? (trimmedRoom === (editingPlacement.room || '') ? editingPlacement.labId : undefined))
        : undefined,
      batch: nextBatch,
    };

    isDirtyRef.current = true;
    setPlacements((prev) =>
      prev.map((p) => (p.id === editingPlacement.id ? updatedPlacement : p))
    );
    setEditingPlacement(null);
    setToastMsg({
      type: 'success',
      text: `Updated ${nextSubjectCode || nextSubjectTitle} on ${editingPlacement.day} Period ${editingPlacement.startPeriod}. Click "Save Draft" to persist.`,
    });
    setTimeout(() => setToastMsg(null), 3500);
  };

  const isClashingPlacement = (id: string) => {
    return clashes.some((c) => c.placementId === id);
  };

  // Clash Check Engine
  const runClashDetection = () => {
    const identifiedClashes: ClashRecord[] = [];

    // 1. Check internal room or faculty clashes within section
    for (let i = 0; i < placements.length; i++) {
      for (let j = i + 1; j < placements.length; j++) {
        const p1 = placements[i];
        const p2 = placements[j];
        if (p1.day === p2.day) {
          const p1End = p1.startPeriod + p1.duration - 1;
          const p2End = p2.startPeriod + p2.duration - 1;
          const overlaps = Math.max(p1.startPeriod, p2.startPeriod) <= Math.min(p1End, p2End);
          if (overlaps) {
            if (p1.facultyName && p2.facultyName && p1.facultyName === p2.facultyName) {
              identifiedClashes.push({
                placementId: p1.id,
                day: p1.day,
                period: p1.startPeriod,
                facultyName: p1.facultyName,
                conflictingSection: selectedSection,
                conflictingSubject: p2.subjectCode,
                reason: `Internal Double-Booking: Faculty assigned to ${p1.subjectCode} and ${p2.subjectCode} simultaneously.`,
              });
            }
            if (p1.room && p2.room && p1.room === p2.room) {
              identifiedClashes.push({
                placementId: p1.id,
                day: p1.day,
                period: p1.startPeriod,
                facultyName: p1.facultyName,
                conflictingSection: selectedSection,
                conflictingSubject: p2.subjectCode,
                reason: `Venue Conflict: Room ${p1.room} allocated to both ${p1.subjectCode} and ${p2.subjectCode}.`,
              });
            }
          }
        }
      }
    }

    // 2. Check cross-section conflicts with the other section (e.g. Section B)
    const otherSection = selectedSection === 'Section A' ? 'Section B' : 'Section A';
    const otherKey = `${selectedAcademicYear}_${selectedStudentYear}_${selectedSemester}_${deptCodeTag}_${otherSection}`;
    const otherTimetable = deptTimetables[otherKey];
    const otherPlacements = otherTimetable ? otherTimetable.placements : [];

    placements.forEach((p) => {
      if (p.isLockedSlot) return; // Dean slots are shared institutional slots
      otherPlacements.forEach((op) => {
        if (op.isLockedSlot) return;
        if (p.day === op.day) {
          const pEnd = p.startPeriod + p.duration - 1;
          const opEnd = op.startPeriod + op.duration - 1;
          const overlaps = Math.max(p.startPeriod, op.startPeriod) <= Math.min(pEnd, opEnd);
          if (overlaps && p.facultyName && op.facultyName && p.facultyName === op.facultyName) {
            identifiedClashes.push({
              placementId: p.id,
              day: p.day,
              period: p.startPeriod,
              facultyName: p.facultyName,
              conflictingSection: otherSection,
              conflictingSubject: op.subjectCode,
              reason: `Cross-Section Clash: Faculty ${p.facultyName} also teaching in ${otherSection} (${op.subjectCode}) on ${p.day} Period ${p.startPeriod}.`,
            });
          }
        }
      });
    });

    // 3. Check Basic Science conflicts (Faculty committed to First Year)
    // Sneha Kamath has Basic Science Chem Cycle Tuesday Period 6-7 & Friday Period 1
    // Rajesh Shetty has Basic Science Chem Cycle Tuesday Period 6-7
    placements.forEach((p) => {
      if (p.facultyName.includes('Sneha Kamath')) {
        if (p.day === 'Tuesday' && p.startPeriod >= 6) {
          identifiedClashes.push({
            placementId: p.id,
            day: p.day,
            period: p.startPeriod,
            facultyName: p.facultyName,
            conflictingSection: 'Basic Science (Sec C Chem Cycle)',
            conflictingSubject: '22POPL17 Computer Programming Lab',
            reason: `Basic Science Conflict: Prof. Sneha Kamath is locked for First Year Chemistry Cycle laboratory.`,
          });
        }
      }
      if (p.facultyName.includes('Rajesh Shetty')) {
        if (p.day === 'Tuesday' && p.startPeriod >= 6) {
          identifiedClashes.push({
            placementId: p.id,
            day: p.day,
            period: p.startPeriod,
            facultyName: p.facultyName,
            conflictingSection: 'Basic Science (Sec C Chem Cycle)',
            conflictingSubject: '22POPL17 Computer Programming Lab',
            reason: `Basic Science Conflict: Prof. Rajesh Shetty is locked for First Year Chemistry Cycle laboratory.`,
          });
        }
      }
    });

    setClashes(identifiedClashes);
    setHasRunClashCheck(true);

    if (identifiedClashes.length === 0) {
      setToastMsg({
        type: 'success',
        text: 'Clash check complete: 0 conflicts detected! The timetable is clean and eligible for publication.',
      });
    } else {
      setToastMsg({
        type: 'error',
        text: `Detected ${identifiedClashes.length} scheduling conflict(s). Resolve all clashes before publishing.`,
      });
    }
    setTimeout(() => setToastMsg(null), 6000);
  };

  // Generate Timetable Action with Real Backend OR-Tools CP-SAT Solver
  const handleGenerateTimetable = async () => {
    if (isGenerating) return;
    if (!activeDepartmentId) {
      setToastMsg({
        type: 'error',
        text: 'Cannot generate timetable: no department scope is assigned to this coordinator session.',
      });
      return;
    }
    setIsGenerating(true);
    const initiatedKey = timetableKey;
    try {
      const isEven = selectedSemester.toLowerCase().includes('even');
      let semNum = 3;
      if (selectedStudentYear === 'Second Year') {
        semNum = isEven ? 4 : 3;
      } else if (selectedStudentYear === 'Third Year') {
        semNum = isEven ? 6 : 5;
      } else if (selectedStudentYear === 'Final Year' || selectedStudentYear === 'Fourth Year') {
        semNum = isEven ? 8 : 7;
      }

      const cleanAy = selectedAcademicYear.replace('–', '-').trim();
      const cleanSection = selectedSection.replace(/Section\s*/i, '').trim().toUpperCase();
      const res = await aqsApi.generateTimetable({
        academic_year: cleanAy,
        semester: semNum,
        department_id: activeDepartmentId,
        section: cleanSection,
      });

      if (!isMountedRef.current || activeScopeRef.current !== initiatedKey) {
        return;
      }

      if (res && res.slots && res.slots.length > 0) {
        const allFacPool = [...departmentFaculty, ...crossDepartmentFaculty];
        // Map backend CP-SAT generated slots to DeptPlacement with human-readable labels
        const mappedPlacements: DeptPlacement[] = res.slots.map((s: any) => {
          const rawDay = s.day || 'Monday';
          const dayName = (rawDay.charAt(0).toUpperCase() + rawDay.slice(1).toLowerCase()) as any;
          const matchedSub = deptSubjects.find(
            (sub) => sub.id === s.subject_id || (sub.courseCode && sub.courseCode === s.subject_code)
          );
          const matchedFac = allFacPool.find((f) => f.id === s.faculty_id);
          const matchedLab = s.lab_id ? labs.find((l: any) => l.id === s.lab_id) : undefined;
          const matchedRoom = s.room_id ? rooms.find((r: any) => r.id === s.room_id) : undefined;
          const readableFaculty =
            matchedFac?.name ||
            s.faculty_name ||
            (s.faculty_id && s.faculty_id !== 'fac_unassigned' ? s.faculty_id : 'Unassigned');
          const readableRoom = s.lab_id
            ? matchedLab?.name || `Lab: ${s.lab_id}`
            : s.room_name && !String(s.room_name).toLowerCase().includes('provisional')
            ? s.room_name
            : matchedRoom?.name ||
              (s.room_id && s.room_id !== 'LH-201' && s.room_id !== 'room_default' && !String(s.room_id).toLowerCase().includes('provisional')
                ? s.room_id
                : undefined);
          return {
            id: s.id,
            day: dayName,
            startPeriod: s.slot_number,
            duration: s.duration_slots || 1,
            subjectId: s.subject_id ?? undefined,
            subjectCode: matchedSub?.courseCode || s.subject_code || '',
            subjectTitle: matchedSub?.courseTitle || s.subject_name || s.subject_code || 'Course',
            facultyId: s.faculty_id && s.faculty_id !== 'fac_unassigned' ? s.faculty_id : undefined,
            coFacultyIds: Array.isArray(s.co_faculty_ids) ? s.co_faculty_ids : undefined,
            facultyName: readableFaculty,
            room: readableRoom,
            roomId: s.room_id && s.room_id !== 'room_default' ? s.room_id : undefined,
            labId: s.lab_id || undefined,
            is_practical: Boolean(s.is_practical ?? s.is_lab ?? false),
            is_lab: Boolean(s.is_lab ?? false),
            practicalSessionId: s.practical_session_id ?? undefined,
            batch: s.batch ?? null,
          } as DeptPlacement & { batch?: string | null };
        });

        const mergedPlacements = mergeConsecutiveLabPlacements(mappedPlacements);
        isDirtyRef.current = true;
        setPlacements(mergedPlacements);
        setIsPublished(false);
        setIsDraft(true);
        setClashes([]);
        setHasRunClashCheck(false);
        const firstUnscheduledReason = res.unscheduled_sessions?.find((session) => session.reason)?.reason;
        setToastMsg(
          res.is_complete
            ? {
                type: 'success',
                text: `Complete timetable generated via CP-SAT (${res.slots_generated} slots).`,
              }
            : {
                type: 'info',
                text: `Partial DRAFT: ${res.scheduled_session_count} of ${res.required_session_count} required sessions scheduled (${res.scheduled_hours}/${res.required_hours} hours); ${res.unscheduled_session_count} remain unscheduled.${firstUnscheduledReason ? ` ${firstUnscheduledReason}` : ''}`,
              },
        );
        setTimeout(() => setToastMsg(null), 5000);
        return;
      }
      setToastMsg({
        type: res?.is_complete === false ? 'info' : 'error',
        text: res?.is_complete === false
          ? `No sessions were scheduled. ${res.unscheduled_session_count} of ${res.required_session_count} required sessions remain unscheduled.${res.unscheduled_sessions?.[0]?.reason ? ` ${res.unscheduled_sessions[0].reason}` : ''}`
          : 'Automatic timetable generation did not return any slots. Please ensure subject allotments and classrooms are configured.',
      });
      setTimeout(() => setToastMsg(null), 5000);
    } catch (err: any) {
      console.warn('Backend solver call failed:', err);
      setToastMsg({
        type: 'error',
        text: `Timetable generation failed: ${err?.message || 'Server solver offline'}. Please verify backend connection.`,
      });
      setTimeout(() => setToastMsg(null), 6000);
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
    const data: DeptSectionTimetable = {
      academicYear: selectedAcademicYear,
      studentYear: selectedStudentYear,
      semester: selectedSemester,
      department: activeDepartmentCode || '',
      section: selectedSection,
      placements,
      isDraft: true,
      isPublished: false,
      lastSaved: new Date().toLocaleString('en-US', {
        year: 'numeric',
        month: 'short',
        day: '2-digit',
        hour: '2-digit',
        minute: '2-digit',
      }),
    };
    try {
      await saveDeptSectionTimetable(initiatedKey, data);
      if (!isMountedRef.current || activeScopeRef.current !== initiatedKey) {
        return;
      }
      isDirtyRef.current = false;
      setIsDraft(true);
      setIsPublished(false);
      setToastMsg({ type: 'success', text: `Draft saved successfully for ${initiatedSection}.` });
      setTimeout(() => setToastMsg(null), 3000);
    } catch (err: any) {
      console.error('Failed to save Dept draft:', err);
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
    if (isPublished) {
      setToastMsg({
        type: 'error',
        text: 'Cannot clear a finalized timetable. Click "Reopen Draft" first.',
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
    if (isPublished || !canPersistToBackend || isSaving) return;
    const initiatedKey = timetableKey;

    isDirtyRef.current = true;
    setIsSaving(true);
    const clearedData: DeptSectionTimetable = {
      academicYear: selectedAcademicYear,
      studentYear: selectedStudentYear,
      semester: selectedSemester,
      department: activeDepartmentCode || '',
      section: selectedSection,
      placements: [],
      isDraft: true,
      isPublished: false,
      lastSaved: new Date().toLocaleString('en-US', {
        year: 'numeric',
        month: 'short',
        day: '2-digit',
        hour: '2-digit',
        minute: '2-digit',
      }),
    };
    try {
      await saveDeptSectionTimetable(initiatedKey, clearedData);
      if (!isMountedRef.current || activeScopeRef.current !== initiatedKey) {
        return;
      }
      isDirtyRef.current = false;
      setPlacements([]);
      setIsDraft(true);
      setIsPublished(false);
      setClashes([]);
      setHasRunClashCheck(false);
      setShowClearConfirm(false);
      setToastMsg({
        type: 'success',
        text: 'All timetable slots cleared successfully.',
      });
    } catch (err: any) {
      console.error('Failed to clear Dept timetable:', err);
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

  // Publish Timetable
  const handlePublishTimetable = async () => {
    if (!canPersistToBackend) {
      setToastMsg({
        type: 'error',
        text: 'Cannot publish timetable: backend synchronization is pending or failed. Please retry sync first.',
      });
      return;
    }
    if (clashes.length > 0) {
      setToastMsg({
        type: 'error',
        text: 'Cannot finalize timetable with active clashes. Please resolve all conflicts first.',
      });
      return;
    }
    const initiatedKey = timetableKey;
    const initiatedYear = selectedStudentYear;
    const initiatedSection = selectedSection;

    setIsSaving(true);
    const data: DeptSectionTimetable = {
      academicYear: selectedAcademicYear,
      studentYear: selectedStudentYear,
      semester: selectedSemester,
      department: activeDepartmentCode || '',
      section: selectedSection,
      placements,
      isDraft: false,
      isPublished: true,
      lastSaved: new Date().toLocaleString('en-US', {
        year: 'numeric',
        month: 'short',
        day: '2-digit',
        hour: '2-digit',
        minute: '2-digit',
      }),
      publishedAt: new Date().toLocaleString('en-US', {
        year: 'numeric',
        month: 'short',
        day: '2-digit',
        hour: '2-digit',
        minute: '2-digit',
      }),
    };
    try {
      await saveDeptSectionTimetable(initiatedKey, data);
      if (!isMountedRef.current || activeScopeRef.current !== initiatedKey) {
        return;
      }
      isDirtyRef.current = false;
      publishDeptSectionTimetable(initiatedKey);
      setIsPublished(true);
      setIsDraft(false);
      setToastMsg({
        type: 'success',
        text: `Timetable finalized for ${initiatedYear} (${initiatedSection})! Verified 0 clashes.`,
      });
      setTimeout(() => setToastMsg(null), 5000);
    } catch (err: any) {
      console.error('Failed to publish Dept timetable:', err);
      if (isMountedRef.current && activeScopeRef.current === initiatedKey) {
        setToastMsg({
          type: 'error',
          text: `Failed to publish timetable: ${err?.message || 'Network/Server Error'}.`,
        });
      }
    } finally {
      if (isMountedRef.current) {
        setIsSaving(false);
      }
    }
  };

  const handleUnpublish = () => {
    isDirtyRef.current = true;
    unpublishDeptSectionTimetable(timetableKey);
    setIsPublished(false);
    setIsDraft(true);
    setToastMsg({ type: 'info', text: 'Timetable reverted to editable draft.' });
    setTimeout(() => setToastMsg(null), 3000);
  };

  // Table grid lookup helpers (never hide overlapping slots)
  const getPlacementsStartingAt = (day: (typeof DAYS)[number], period: number) => {
    return placements.filter((p) => p.day === day && p.startPeriod === period);
  };

  const isP5LabSacrificingLeisure = (day: (typeof DAYS)[number]) => {
    const p5 = getPlacementsStartingAt(day, 5);
    return p5.length > 0 && p5.some((p) => (p.duration || 1) >= 2);
  };

  const isCoveredByEarlierPlacement = (day: (typeof DAYS)[number], period: number) => {
    return placements.some(
      (p) => p.day === day && p.startPeriod < period && period < p.startPeriod + p.duration
    );
  };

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

      {/* Toast Notification Banner (matches Basic Science CycleTimetableEditor) */}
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

      {/* Selector Card (Exact Dean layout & sizing) */}
      <div className="p-3.5 sm:p-4 bg-surface rounded-card border border-border-beige shadow-crisp space-y-3">
        <div className="flex flex-col sm:flex-row sm:items-center justify-between gap-3 pb-2.5 border-b border-border-beige">
          <div>
            <div className="flex items-center gap-2 mb-0.5">
              <span className="text-[10px] font-mono uppercase tracking-wider text-ink-light">
                Class Timetable Editor
              </span>
              <span className="px-2 py-0.5 rounded text-[10px] font-mono font-semibold uppercase tracking-wider bg-primary-subtle text-primary border border-primary/20">
                {activeDepartmentCode ? `${activeDepartmentCode} Department` : 'Department Unresolved'}
              </span>
              {isPublished ? (
                <span className="px-2 py-0.5 rounded text-[10px] font-mono font-bold uppercase tracking-wider bg-emerald-100 text-emerald-800 border border-emerald-300">
                  Finalized
                </span>
              ) : isDraft ? (
                <span className="px-2 py-0.5 rounded text-[10px] font-mono font-bold uppercase tracking-wider bg-amber-100 text-amber-800 border border-amber-300">
                  Draft
                </span>
              ) : null}
            </div>
            <h2 className="font-headline text-xl sm:text-2xl font-semibold text-primary">
              Timetable Editor — {selectedStudentYear} ({selectedSection})
            </h2>
            <p className="text-xs text-ink-muted mt-0.5 leading-relaxed">
              Design weekly schedules adhering to VTU Table 0 format. Generate, validate clashes, save drafts, and publish finalized timetables directly.
            </p>
          </div>

          {/* Action Buttons Toolbar */}
          <div className="flex flex-wrap items-center gap-2 flex-shrink-0">
            <button
              type="button"
              onClick={handleGenerateTimetable}
              disabled={isGenerating}
              className="inline-flex items-center gap-1.5 px-3 py-1.5 text-xs font-semibold rounded transition-colors shadow-crisp-sm bg-primary hover:bg-primary-hover text-white shadow-crisp disabled:opacity-60 disabled:cursor-not-allowed"
            >
              <Wand2 className={`w-3.5 h-3.5 ${isGenerating ? 'animate-spin' : ''}`} />
              <span>{isGenerating ? 'Generating timetable...' : 'Generate Timetable'}</span>
            </button>

            <button
              type="button"
              onClick={() => setIsConstraintManagerOpen(true)}
              className="inline-flex items-center gap-1.5 px-3 py-1.5 text-xs font-semibold rounded bg-canvas-paper hover:bg-canvas text-primary border border-primary/30 transition-colors shadow-crisp-sm"
              title="Configure Natural-Language and Objective Soft Constraints"
            >
              <Sparkles className="w-3.5 h-3.5 text-primary" />
              <span>Soft Constraints</span>
            </button>

            <button
              type="button"
              onClick={runClashDetection}
              className="inline-flex items-center gap-1.5 px-3 py-1.5 text-xs font-semibold rounded bg-canvas-paper hover:bg-canvas text-primary border border-primary transition-colors shadow-crisp-sm"
            >
              <AlertTriangle className="w-3.5 h-3.5 text-primary" />
              <span>Check Clashes</span>
            </button>

            <button
              type="button"
              onClick={handleSaveDraft}
              disabled={isPublished || isSaving || !canPersistToBackend}
              className={`inline-flex items-center gap-1.5 px-3 py-1.5 text-xs font-semibold rounded transition-colors shadow-crisp-sm ${
                isPublished || isSaving || !canPersistToBackend
                  ? 'bg-canvas-muted text-ink-light cursor-not-allowed'
                  : 'bg-canvas-paper hover:bg-canvas text-ink border border-border-beige'
              }`}
            >
              {isSaving ? (
                <Loader2 className="w-3.5 h-3.5 animate-spin text-primary" />
              ) : (
                <Save className="w-3.5 h-3.5" />
              )}
              <span>{isSaving ? 'Saving Draft...' : 'Save Draft'}</span>
            </button>

            {isPublished ? (
              <button
                type="button"
                onClick={handleUnpublish}
                className="inline-flex items-center gap-1.5 px-3 py-1.5 text-xs font-semibold rounded bg-amber-100 hover:bg-amber-200 text-amber-900 border border-amber-300 transition-colors shadow-crisp-sm"
              >
                <span>Reopen Draft</span>
              </button>
            ) : (
              <button
                type="button"
                onClick={handlePublishTimetable}
                disabled={clashes.length > 0 || isSaving || !canPersistToBackend}
                className={`inline-flex items-center gap-1.5 px-3.5 py-1.5 text-xs font-semibold rounded transition-colors shadow-crisp-sm ${
                  clashes.length > 0 || isSaving || !canPersistToBackend
                    ? 'bg-canvas-muted text-ink-light border border-border-beige cursor-not-allowed'
                    : 'bg-emerald-700 hover:bg-emerald-800 text-white shadow-crisp'
                }`}
                title={clashes.length > 0 ? 'Resolve clashes before finalizing' : 'Finalize timetable'}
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
                isPublished || isSaving || isGenerating || !canPersistToBackend
                  ? 'bg-canvas-muted text-ink-light border-border-beige cursor-not-allowed'
                  : 'bg-rose-50 hover:bg-rose-100 text-rose-700 border-rose-300'
              }`}
              title={isPublished ? 'Reopen draft before clearing' : 'Clear all timetable slots for this section'}
            >
              <Trash2 className="w-3.5 h-3.5" />
              <span>Clear All</span>
            </button>
          </div>
        </div>

        {/* 4 Selectors Grid */}
        <div className="grid grid-cols-1 sm:grid-cols-2 md:grid-cols-4 gap-2.5 pt-0.5">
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

          <div>
            <label className="block text-[10px] font-mono uppercase tracking-wider text-ink-muted mb-0.5 font-semibold">
              Semester Type
            </label>
            <select
              value={selectedSemester}
              onChange={(e) => setSelectedSemester(e.target.value)}
              className="w-full px-2.5 py-1 text-xs bg-canvas rounded border border-border-beige text-ink font-semibold focus:outline-none focus:border-primary"
            >
              {SEMESTERS.map((sem) => (
                <option key={sem} value={sem}>
                  {sem}
                </option>
              ))}
            </select>
          </div>

          <div>
            <label className="block text-[10px] font-mono uppercase tracking-wider text-ink-muted mb-0.5 font-semibold">
              Student Year
            </label>
            <select
              value={selectedStudentYear}
              onChange={(e) => setSelectedStudentYear(e.target.value)}
              className="w-full px-2.5 py-1 text-xs bg-canvas rounded border border-border-beige text-ink font-semibold focus:outline-none focus:border-primary"
            >
              {STUDENT_YEARS.map((yr) => (
                <option key={yr} value={yr}>
                  {yr}
                </option>
              ))}
            </select>
          </div>

          <div>
            <label className="block text-[10px] font-mono uppercase tracking-wider text-ink-muted mb-0.5 font-semibold">
              Section
            </label>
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

      {/* Clash Report Banner */}
      {hasRunClashCheck && (
        <div
          className={`p-3.5 rounded-card border text-xs space-y-2 ${
            clashes.length === 0
              ? 'bg-emerald-50/70 border-emerald-300 text-emerald-950'
              : 'bg-rose-50/80 border-rose-300 text-rose-950'
          }`}
        >
          <div className="flex items-center justify-between">
            <div className="flex items-center gap-2">
              {clashes.length === 0 ? (
                <CheckCircle2 className="w-4 h-4 text-emerald-700" />
              ) : (
                <AlertTriangle className="w-4 h-4 text-rose-700" />
              )}
              <span className="font-semibold">
                {clashes.length === 0
                  ? 'Verification Succeeded: 0 Clashes Found'
                  : `Verification Failed: ${clashes.length} Clash(es) Found`}
              </span>
            </div>
            <span className="text-[10px] font-mono uppercase tracking-wider font-bold">
              Clash Engine Audit
            </span>
          </div>

          {clashes.length > 0 && (
            <div className="space-y-1.5 pt-1">
              {clashes.map((c, idx) => (
                <div
                  key={idx}
                  className="p-2 bg-white rounded border border-rose-200 text-[11px] flex items-center justify-between"
                >
                  <div>
                    <span className="font-mono font-bold text-rose-900 mr-2">
                      {c.day} P{c.period}
                    </span>
                    <strong className="text-ink">{c.facultyName}</strong>: {c.reason}
                  </div>
                  <span className="px-1.5 py-0.2 rounded text-[9px] font-mono bg-rose-100 text-rose-800 font-bold uppercase">
                    Conflict
                  </span>
                </div>
              ))}
            </div>
          )}
        </div>
      )}

      {/* Subject Tray (Palette) - Sized compactly */}
      <div className="p-3 bg-surface rounded-card border border-border-beige shadow-crisp space-y-2">
        <div className="flex flex-col sm:flex-row sm:items-center justify-between gap-1.5">
          <div className="flex items-center gap-2">
            <span className="text-[10px] font-mono uppercase tracking-wider text-ink-light">
              Page 3 Allocated Subjects Tray
            </span>
            <span className="text-[10px] font-mono px-2 py-0.5 rounded bg-primary-subtle text-primary font-semibold">
              {availableTraySubjects.length} Courses Available
            </span>
          </div>
          <p className="text-[11px] text-ink-muted">
            Drag any subject card into an empty period in the timetable below.
          </p>
        </div>

        {availableTraySubjects.length === 0 ? (
          <div className="p-3.5 bg-canvas-muted rounded text-xs text-ink-muted border border-dashed border-border-beige text-center">
            No subjects configured for {selectedStudentYear} ({selectedSemester}). Go to Subject Allocation to assign faculty.
          </div>
        ) : (
          <div className="flex flex-wrap gap-2 max-h-24 overflow-y-auto p-1">
            {availableTraySubjects.map((sub) => (
              <div
                key={sub.id}
                draggable={!isPublished}
                onDragStart={(e) => handleTrayDragStart(e, sub)}
                className={`p-2 rounded bg-canvas-paper border border-border-beige text-xs flex items-center gap-2 shadow-crisp-sm transition-all select-none ${
                  isPublished
                    ? 'opacity-60 cursor-not-allowed'
                    : 'cursor-grab hover:border-primary hover:shadow-crisp active:cursor-grabbing hover:bg-canvas'
                }`}
                title={`Course: ${sub.courseTitle}${sub.courseCode ? ` (${sub.courseCode})` : ''}\nDrag to timetable cell`}
              >
                <GripVertical className="w-3.5 h-3.5 text-ink-light flex-shrink-0" />
                <div className="min-w-0">
                  <p className="text-[11px] font-medium text-ink truncate max-w-[190px]" title={sub.courseTitle}>
                    {sub.courseTitle}
                  </p>
                  {sub.courseCode && sub.courseCode.trim() !== '' && (
                    <span className="font-mono font-semibold text-primary text-[10px] block">
                      {sub.courseCode}
                    </span>
                  )}
                </div>
              </div>
            ))}
          </div>
        )}
      </div>

      {/* Timetable Grid Container (Class Timetable DS-3rd sem.docx format) */}
      <div className="bg-surface rounded-card border border-border-beige shadow-crisp overflow-hidden">
        <div className="py-2.5 px-3.5 bg-canvas-muted border-b border-border-beige flex items-center justify-between">
          <div className="flex items-center gap-2">
            <Calendar className="w-4 h-4 text-primary" />
            <h3 className="font-headline text-sm sm:text-base font-semibold text-primary">
              {activeDepartmentCode ? `${activeDepartmentCode} Weekly Class Schedule` : 'Weekly Class Schedule'} — {selectedStudentYear} ({selectedSection})
            </h3>
          </div>
          <span className="text-xs font-mono text-ink-muted">
            VTU Table 0 Blueprint • {selectedSemester} {selectedAcademicYear}
          </span>
        </div>

        <div className="overflow-x-auto p-2 sm:p-2.5 bg-white">
          <table className="w-full border-collapse border border-black text-xs select-none">
            <thead>
              <tr className="bg-[#993366] text-white font-mono text-[11px] border border-black">
                <th className="py-2 px-1.5 text-center font-bold border border-black bg-[#993366] text-white w-[84px] min-w-[80px] uppercase text-[10px]">
                  DAY/TIME
                </th>
                <th className="py-2 px-1 text-center font-semibold border border-black bg-[#993366] text-white min-w-[88px]">
                  <div className="font-bold text-[10px]">I</div>
                  <div className="text-[8px] opacity-90 font-mono">9:00–9:55</div>
                </th>
                <th className="py-2 px-1 text-center font-semibold border border-black bg-[#993366] text-white min-w-[88px]">
                  <div className="font-bold text-[10px]">II</div>
                  <div className="text-[8px] opacity-90 font-mono">9:55–10:50</div>
                </th>
                <th className="py-2 px-0.5 text-center font-bold border border-black bg-[#EFCDDE] text-black w-[42px] min-w-[40px] text-[9px] uppercase tracking-wider">
                  <div className="[writing-mode:vertical-rl] rotate-180 text-[8px] font-bold text-center mx-auto tracking-widest uppercase text-black">
                    TEA BREAK
                  </div>
                </th>
                <th className="py-2 px-1 text-center font-semibold border border-black bg-[#993366] text-white min-w-[88px]">
                  <div className="font-bold text-[10px]">III</div>
                  <div className="text-[8px] opacity-90 font-mono">11:10–12:05</div>
                </th>
                <th className="py-2 px-1 text-center font-semibold border border-black bg-[#993366] text-white min-w-[88px]">
                  <div className="font-bold text-[10px]">IV</div>
                  <div className="text-[8px] opacity-90 font-mono">12:05–1:00</div>
                </th>
                <th className="py-2 px-0.5 text-center font-bold border border-black bg-[#EFCDDE] text-black w-[42px] min-w-[40px] text-[9px] uppercase tracking-wider">
                  <div className="[writing-mode:vertical-rl] rotate-180 text-[8px] font-bold text-center mx-auto tracking-widest uppercase text-black">
                    LUNCH
                  </div>
                </th>
                <th className="py-2 px-1 text-center font-semibold border border-black bg-[#993366] text-white min-w-[88px]">
                  <div className="font-bold text-[10px]">V</div>
                  <div className="text-[8px] opacity-90 font-mono">1:55–2:50</div>
                </th>
                <th className="py-2 px-0.5 text-center font-bold border border-black bg-[#EFCDDE] text-black w-[42px] min-w-[40px] text-[9px] uppercase tracking-wider">
                  <div className="[writing-mode:vertical-rl] rotate-180 text-[8px] font-bold text-center mx-auto tracking-widest uppercase text-black">
                    LEISURE
                  </div>
                </th>
                <th className="py-2 px-1 text-center font-semibold border border-black bg-[#993366] text-white min-w-[88px]">
                  <div className="font-bold text-[10px]">VI</div>
                  <div className="text-[8px] opacity-90 font-mono">3:00–3:55</div>
                </th>
                <th className="py-2 px-1 text-center font-semibold border border-black bg-[#993366] text-white min-w-[88px]">
                  <div className="font-bold text-[10px]">VII</div>
                  <div className="text-[8px] opacity-90 font-mono">3:55–4:45</div>
                </th>
              </tr>
            </thead>
            <tbody>
              {DAYS.map((day) => {
                return (
                  <tr key={day} className="border border-black h-[54px]">
                    {/* Day Column */}
                    <td className="py-1 px-1.5 text-center font-bold font-mono text-[10px] uppercase border border-black bg-canvas-paper text-ink">
                      {day.substring(0, 3)}
                    </td>

                    {/* Period 1 */}
                    {renderCell(day, 1)}

                    {/* Period 2 */}
                    {renderCell(day, 2)}

                    {/* Tea Break Column */}
                    <td className="p-0 border border-black bg-[#EFCDDE] text-center" />

                    {/* Period 3 */}
                    {renderCell(day, 3)}

                    {/* Period 4 */}
                    {renderCell(day, 4)}

                    {/* Lunch Break Column */}
                    <td className="p-0 border border-black bg-[#EFCDDE] text-center" />

                    {/* Period 5 */}
                    {renderCell(day, 5)}

                    {/* Leisure Break Column (sacrificed only when a continuous multi-period lab occupies P5–P6+) */}
                    {!isP5LabSacrificingLeisure(day) && (
                      <td className="p-0 border border-black bg-[#EFCDDE] text-center" />
                    )}

                    {/* Period 6 */}
                    {renderCell(day, 6)}

                    {/* Period 7 */}
                    {renderCell(day, 7)}
                  </tr>
                );
              })}
            </tbody>
          </table>
        </div>
      </div>

      {/* Table 1: Automatic Timetable Generator Course & Faculty Allocation Registry */}
      <GeneratorCourseTable
        courses={generatorCourses}
        title={`Course & Faculty Allocation Registry — ${selectedStudentYear} (${selectedSection})`}
        subtitle="Table 1 (VTU Format)"
        emptyMessage="No eligible subjects added to this class timetable yet."
      />

      {/* Edit Placement Modal */}
      {editingPlacement && (() => {
        const selectedEditSub =
          availableTraySubjects.find(
            (s) =>
              s.id === editSubjectId ||
              (s.courseCode && s.courseCode.trim().toUpperCase() === editSubjectId.trim().toUpperCase())
          ) ||
          deptSubjects.find(
            (s) =>
              s.id === editSubjectId ||
              (s.courseCode && s.courseCode.trim().toUpperCase() === editSubjectId.trim().toUpperCase())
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
        const allowCrossDept = isCrossDeptEditableSubject(selectedEditSub as any);
        const eligibleFac = allowCrossDept
          ? (crossDepartmentFaculty.length > 0 ? crossDepartmentFaculty : departmentFaculty)
          : departmentFaculty.filter((f) => !activeDepartmentId || f.department === activeDepartmentId || !f.department);
        const eligibleFacNames = Array.from(
          new Set(eligibleFac.map((f) => f.name?.trim()).filter((n): n is string => Boolean(n)))
        );

        return (
          <div className="fixed inset-0 z-50 flex items-center justify-center p-4 bg-ink/50 backdrop-blur-xs animate-fade-in">
            <div className="bg-surface rounded-card border border-border-beige shadow-crisp max-w-md w-full p-5 space-y-4">
              <div className="flex items-center justify-between pb-3 border-b border-border-beige">
                <div>
                  <span className="text-[10px] font-mono uppercase tracking-wider text-ink-light">
                    Edit Timetable Placement
                  </span>
                  <h4 className="font-headline font-semibold text-primary text-base">
                    {editingPlacement.day} • Period {editingPlacement.startPeriod}
                    {(editingPlacement.duration || 1) > 1
                      ? `–${editingPlacement.startPeriod + (editingPlacement.duration || 1) - 1}`
                      : ''}
                  </h4>
                </div>
                <button
                  type="button"
                  onClick={() => setEditingPlacement(null)}
                  className="p-1 text-ink-muted hover:text-ink rounded"
                  aria-label="Close edit modal"
                >
                  <X className="w-4 h-4" />
                </button>
              </div>

              <div className="space-y-3 text-xs">
                {/* Subject / Course */}
                <div>
                  <label className="block text-[10px] font-mono uppercase tracking-wider text-ink-muted mb-1 font-semibold">
                    Subject / Course
                  </label>
                  <select
                    value={editSubjectId}
                    onChange={(e) => {
                      const nextId = e.target.value;
                      setEditSubjectId(nextId);
                      const nextSub = availableTraySubjects.find(
                        (s) =>
                          s.id === nextId ||
                          (s.courseCode && s.courseCode.trim().toUpperCase() === nextId.trim().toUpperCase())
                      );
                      if (nextSub?.assignedFaculty) {
                        setEditFaculty(nextSub.assignedFaculty);
                      }
                    }}
                    className="w-full px-3 py-2 text-xs bg-canvas rounded border border-border-beige text-ink font-semibold focus:outline-none focus:border-primary"
                  >
                    {!selectedEditSub && (
                      <option value={editSubjectId}>
                        {editingPlacement.subjectTitle}
                        {editingPlacement.subjectCode ? ` (${editingPlacement.subjectCode})` : ''}
                      </option>
                    )}
                    {availableTraySubjects.map((sub) => (
                      <option key={sub.id} value={sub.id}>
                        {sub.courseTitle}{sub.courseCode ? ` (${sub.courseCode})` : ''}
                      </option>
                    ))}
                  </select>
                </div>

                {/* Assigned Faculty */}
                <div>
                  <label className="block text-[10px] font-mono uppercase tracking-wider text-ink-muted mb-1 font-semibold">
                    Assigned Faculty
                  </label>
                  <select
                    value={editFaculty}
                    onChange={(e) => setEditFaculty(e.target.value)}
                    className="w-full px-3 py-2 text-xs bg-canvas rounded border border-border-beige text-ink font-semibold focus:outline-none focus:border-primary"
                  >
                    {editFaculty && !eligibleFacNames.includes(editFaculty) && (
                      <option value={editFaculty}>{editFaculty}</option>
                    )}
                    {eligibleFacNames.map((fn) => (
                      <option key={fn} value={fn}>
                        {fn}
                      </option>
                    ))}
                  </select>
                </div>

                {/* Batch (shown only for Lab / Practical placements) */}
                {isLabPlacement && (
                  <div>
                    <label className="block text-[10px] font-mono uppercase tracking-wider text-ink-muted mb-1 font-semibold">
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
                    departmentId={activeDepartmentId}
                    isLab={isLabPlacement}
                    day={editingPlacement.day}
                    period={editingPlacement.startPeriod}
                    duration={editingPlacement.duration || 1}
                    excludeSlotId={editingPlacement.id}
                    onClashStatusChange={(hasClash, msg) => setEditRoomClash(hasClash ? (msg || 'Room clash') : null)}
                  />
                </div>
              </div>

              <div className="flex justify-end gap-2 pt-3 border-t border-border-beige">
                <button
                  type="button"
                  onClick={() => setEditingPlacement(null)}
                  className="px-3.5 py-1.5 text-xs rounded border border-border-beige hover:bg-canvas-muted text-ink"
                >
                  Cancel
                </button>
                <button
                  type="button"
                  onClick={handleSaveEditedPlacement}
                  disabled={Boolean(editRoomClash)}
                  className="px-4 py-1.5 text-xs font-semibold rounded bg-primary hover:bg-primary-hover text-white shadow-crisp disabled:opacity-50"
                >
                  Save Changes
                </button>
              </div>
            </div>
          </div>
        );
      })()}

      {/* Drop Placement Modal */}
      {pendingDrop && (
        <div className="fixed inset-0 z-50 flex items-center justify-center p-4 bg-ink/50 backdrop-blur-xs animate-fade-in">
          <div className="bg-surface rounded-card border border-border-beige shadow-crisp max-w-sm w-full p-4 space-y-3">
            <div className="flex items-center justify-between pb-2 border-b border-border-beige">
              <div>
                <h4 className="font-headline font-semibold text-primary text-sm">
                  Place Subject in Timetable
                </h4>
                <span className="text-[10px] font-mono text-ink-light">
                  {pendingDrop.day} • Period {pendingDrop.startPeriod}
                </span>
              </div>
              <button
                type="button"
                onClick={() => setPendingDrop(null)}
                className="p-1 text-ink-muted hover:text-ink rounded"
              >
                <X className="w-4 h-4" />
              </button>
            </div>

            <div className="p-2 bg-canvas-paper rounded border border-border-beige text-xs space-y-1">
              {pendingDrop.subjectCode && pendingDrop.subjectCode.trim() !== '' && (
                <span className="font-mono font-bold text-primary block">{pendingDrop.subjectCode}</span>
              )}
              <p className="font-medium text-ink">{pendingDrop.subjectTitle}</p>
              <span className="text-[10px] text-ink-muted block font-mono">
                Assigned: {pendingDrop.facultyName}
              </span>
            </div>

            <div className="space-y-2 text-xs">
              <div>
                <label className="block text-[10px] font-mono uppercase tracking-wider text-ink-muted mb-0.5 font-semibold">
                  Duration (Consecutive Periods)
                </label>
                <select
                  value={modalDuration}
                  onChange={(e) => setModalDuration(Number(e.target.value))}
                  className="w-full px-2 py-1 text-xs bg-canvas rounded border border-border-beige font-semibold"
                >
                  <option value={1}>1 Period (Lecture/Tutorial)</option>
                  <option value={2}>2 Periods (Laboratory/Workshop)</option>
                  {(() => {
                    const codeU = String(pendingDrop?.subjectCode || '').trim().toUpperCase();
                    const titleU = String(pendingDrop?.subjectTitle || '').trim().toUpperCase();
                    const isCaed =
                      codeU.startsWith('25MECC13') ||
                      codeU.includes('MECC13') ||
                      /\bCAED\b/.test(codeU) ||
                      titleU.includes('COMPUTER AIDED ENGINEERING DRAWING') ||
                      /\bCAED\b/.test(titleU);
                    return isCaed ? (
                      <option value={3}>3 Periods (CAED Lab)</option>
                    ) : null;
                  })()}
                </select>
              </div>

              <div className="sm:col-span-2">
                <TimetableRoomSelector
                  value={modalRoom}
                  onChange={setModalRoom}
                  departmentId={activeDepartmentId}
                  isLab={
                    modalDuration >= 2 ||
                    (pendingDrop?.subjectTitle || '').toLowerCase().includes('lab') ||
                    (pendingDrop?.subjectTitle || '').toLowerCase().includes('practical')
                  }
                  day={pendingDrop?.day}
                  period={pendingDrop?.startPeriod}
                  duration={modalDuration}
                  onClashStatusChange={(hasClash, msg) => setModalRoomClash(hasClash ? (msg || 'Room clash') : null)}
                />
              </div>
            </div>

            <div className="flex justify-end gap-2 pt-2 border-t border-border-beige">
              <button
                type="button"
                onClick={() => setPendingDrop(null)}
                className="px-3 py-1 text-xs rounded border border-border-beige hover:bg-canvas-muted text-ink"
              >
                Cancel
              </button>
              <button
                type="button"
                onClick={handleConfirmDrop}
                disabled={Boolean(modalRoomClash)}
                className="px-3.5 py-1 text-xs font-semibold rounded bg-primary hover:bg-primary-hover text-white shadow-crisp disabled:opacity-50"
              >
                Confirm Placement
              </button>
            </div>
          </div>
        </div>
      )}

      {/* Natural-Language & Soft Constraint Manager Dialog */}
      <NaturalLanguageConstraintManager
        isOpen={isConstraintManagerOpen}
        onClose={() => setIsConstraintManagerOpen(false)}
        departmentId={activeDepartmentId || undefined}
        departmentCode={activeDepartmentCode || undefined}
      />

      <ClearTimetableConfirmModal
        isOpen={showClearConfirm}
        isClearing={isSaving}
        sectionLabel={`${selectedStudentYear} (${selectedSection})`}
        onCancel={() => setShowClearConfirm(false)}
        onConfirm={() => void handleConfirmClearAll()}
      />
    </div>
  );

  // Helper function to render each period cell
  function renderCell(day: (typeof DAYS)[number], period: number) {
    const cellPlacements = getPlacementsStartingAt(day, period);
    const cellId = `${day}-${period}`;

    // If this period is covered by a placement starting at an earlier period (and nothing starts here), skip cell
    if (cellPlacements.length === 0 && isCoveredByEarlierPlacement(day, period)) {
      return null;
    }

    const isDragTarget = dragOverCell === cellId;

    if (cellPlacements.length > 0) {
      const batches = cellPlacements.map((p) => String((p as any).batch || 'WHOLE_SECTION').toUpperCase());
      const hasDuplicateConflict =
        cellPlacements.length > 1 &&
        (batches.includes('WHOLE_SECTION') || new Set(batches).size !== batches.length);
      const baseColSpan = Math.max(...cellPlacements.map((p) => p.duration || 1));
      const colSpan =
        period === 5 && isP5LabSacrificingLeisure(day)
          ? baseColSpan + 1
          : baseColSpan;

      return (
        <td
          key={cellId}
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
                  draggable={!isPublished}
                  onDragStart={(e) => handlePlacementDragStart(e, placement)}
                  className={`group relative p-1.5 rounded border transition-all min-h-[54px] flex flex-col justify-between ${
                    isMultiPeriod ? 'items-center text-center bg-primary-subtle/20' : 'text-left'
                  } ${
                    clashing
                      ? 'border-rose-600 bg-rose-50 text-rose-950 shadow-crisp'
                      : isMultiPeriod
                      ? 'border-[#993366]/40 hover:border-[#993366] text-black shadow-xs'
                      : 'border-neutral-300 bg-white hover:border-[#993366] text-black shadow-xs'
                  } ${isPublished ? 'cursor-default' : 'cursor-grab active:cursor-grabbing'}`}
                  title={`Draggable Subject Slot:\n${placement.subjectTitle}\nFaculty: ${placement.facultyName}${placement.room && placement.room !== 'LH-201' && !placement.room.toLowerCase().includes('provisional') ? `\nVenue: ${placement.room}` : ''}`}
                >
                  <div className={`w-full flex items-center gap-1 ${isMultiPeriod ? 'justify-center relative' : 'justify-between'}`}>
                    <span className="font-mono font-bold text-[#4A1525] text-xs flex items-center gap-1 flex-wrap justify-center">
                      {placement.subjectCode || placement.subjectTitle}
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
                    {!isPublished && (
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
                            handleDeletePlacement(placement.id);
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
                    title={placement.subjectTitle}
                  >
                    {placement.subjectTitle}
                  </div>

                  <div className={`w-full flex items-center text-[9px] text-neutral-700 font-mono pt-0.5 border-t border-neutral-200 mt-0.5 ${isMultiPeriod ? 'justify-center gap-1.5 flex-wrap' : 'justify-between'}`}>
                    <span
                      className={`truncate font-semibold text-black ${isMultiPeriod ? 'max-w-[160px]' : 'max-w-[85px]'}`}
                      title={placement.facultyName}
                    >
                      {placement.facultyName}
                    </span>
                    {placement.room && placement.room.trim() && placement.room !== 'LH-201' && !placement.room.toLowerCase().includes('provisional') && (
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

    return (
      <td
        key={cellId}
        onDragOver={(e) => handleDragOver(e, cellId)}
        onDragLeave={handleDragLeave}
        onDrop={(e) => handleDrop(e, day, period)}
        className={`p-1 border border-black align-middle text-center bg-white transition-all h-[58px] ${
          isDragTarget && !isPublished ? 'bg-pink-50' : 'bg-white'
        }`}
      >
        <div
          className={`w-full h-full min-h-[50px] rounded border border-dashed flex flex-col items-center justify-center text-[10px] p-0.5 ${
            isDragTarget && !isPublished
              ? 'border-[#993366] bg-[#EFCDDE]/30 text-[#4A1525]'
              : 'border-neutral-300 text-neutral-400'
          }`}
        >
          {isDragTarget && !isPublished ? (
            <span className="font-semibold text-[#4A1525] text-[9px]">Drop to Assign</span>
          ) : (
            <span className="opacity-40 font-mono text-xs">—</span>
          )}
        </div>
      </td>
    );
  }
};
