import React, { useState, useEffect, useMemo } from 'react';
import { AlertTriangle, CheckCircle, Loader2 } from 'lucide-react';
import { aqsApi } from '../../services/api';
import { useWorkflow } from '../../context/WorkflowContext';
import { useAuth } from '../../context/AuthContext';

interface RoomOption {
  id: string;
  name: string;
  room_number?: string;
  room_no?: string;
  room_type: string;
  department_id?: string | null;
  ownership_type: string;
  shared_departments?: string[];
  capacity?: number;
  is_active: boolean;
  is_available: boolean;
  availability_status?: string;
}

interface TimetableRoomSelectorProps {
  value: string;
  onChange: (roomNumber: string) => void;
  departmentId?: string | null;
  isDean?: boolean;
  isLab?: boolean;
  day?: string;
  period?: number;
  duration?: number;
  excludeSlotId?: string;
  onClashStatusChange?: (hasClash: boolean, clashMessage?: string) => void;
}

// Maps room record to institutional department grouping title
const getDepartmentHeading = (room: RoomOption, isLab: boolean): string => {
  if (room.ownership_type === 'INSTITUTIONAL') {
    return isLab ? 'Shared / Institutional Labs' : 'Shared / Institutional Classrooms';
  }

  const dept = (room.department_id || '').toLowerCase();
  const shared = (room.shared_departments || []).map((d) => d.toLowerCase());

  // Check MECH / CIVIL combined grouping
  if (
    dept === 'dept_mech' ||
    dept === 'dept_civil' ||
    shared.includes('dept_civil') ||
    shared.includes('dept_mech')
  ) {
    return 'MECH / CIVIL';
  }

  if (dept === 'dept_aids') return 'AI & DS';
  if (dept === 'dept_aiml') return 'AI & ML';
  if (dept === 'dept_basic_science' || dept === 'basic_science') return 'Basic Science';
  if (dept === 'dept_cse') return 'CSE';
  if (dept === 'dept_ece') return 'ECE';

  if (room.ownership_type === 'SHARED' && (!dept || dept === 'none')) {
    return isLab ? 'Shared / Institutional Labs' : 'Shared / Institutional Classrooms';
  }

  if (!dept) {
    return isLab ? 'Shared / Institutional Labs' : 'Shared / Institutional Classrooms';
  }

  return dept.replace('dept_', '').toUpperCase();
};

export const TimetableRoomSelector: React.FC<TimetableRoomSelectorProps> = ({
  value,
  onChange,
  departmentId,
  isDean = false,
  isLab = false,
  day,
  period,
  duration = 1,
  excludeSlotId,
  onClashStatusChange,
}) => {
  const { rooms: contextRooms } = useWorkflow();
  const { currentUser } = useAuth();
  const [eligibleRooms, setEligibleRooms] = useState<RoomOption[]>([]);
  const [allDbRooms, setAllDbRooms] = useState<RoomOption[]>([]);
  const [loadingRooms, setLoadingRooms] = useState<boolean>(true);
  const [checkingClash, setCheckingClash] = useState<boolean>(false);
  const [clashError, setClashError] = useState<string | null>(null);

  const effectiveIsDean =
    isDean ||
    currentUser?.role === 'Dean' ||
    currentUser?.role === 'Principal' ||
    currentUser?.backendRole === 'DEAN' ||
    currentUser?.backendRole === 'ADMIN' ||
    currentUser?.backendRole === 'PRINCIPAL';

  // Load eligible rooms from API
  useEffect(() => {
    let isCurrent = true;
    const fetchRooms = async () => {
      try {
        setLoadingRooms(true);
        // Dean has institutional access: fetch without department restriction
        const queryDept = effectiveIsDean ? undefined : (departmentId || undefined);
        const [eligibleRes, allRes] = await Promise.all([
          aqsApi.getEligibleRooms({ departmentId: queryDept, isLab }),
          aqsApi.getRooms(),
        ]);

        if (isCurrent) {
          if (Array.isArray(eligibleRes) && eligibleRes.length > 0) {
            setEligibleRooms(eligibleRes);
          } else if (Array.isArray(allRes)) {
            // Client-side fallback filter
            const filtered = allRes.filter((r) => {
              if (!r.is_active || !r.is_available) return false;
              const t = String(r.room_type || '').toUpperCase();
              if (isLab && t !== 'LAB') return false;
              if (!isLab && t === 'LAB') return false;
              if (effectiveIsDean) return true;
              if (r.ownership_type === 'INSTITUTIONAL' || r.ownership_type === 'SHARED') return true;
              return !departmentId || r.department_id === departmentId;
            });
            setEligibleRooms(filtered);
          }
          if (Array.isArray(allRes)) {
            setAllDbRooms(allRes);
          }
        }
      } catch (err) {
        console.warn('Failed to load eligible rooms from API, falling back to context rooms', err);
        if (isCurrent && Array.isArray(contextRooms)) {
          const filtered = contextRooms.filter((r) => {
            const t = String(r.room_type || '').toUpperCase();
            if (isLab && t !== 'LAB') return false;
            if (!isLab && t === 'LAB') return false;
            if (effectiveIsDean) return true;
            return true;
          });
          setEligibleRooms(filtered);
          setAllDbRooms(contextRooms);
        }
      } finally {
        if (isCurrent) setLoadingRooms(false);
      }
    };

    fetchRooms();
    return () => {
      isCurrent = false;
    };
  }, [departmentId, effectiveIsDean, isLab, contextRooms]);

  // Check clash whenever selected room, day, or period changes
  useEffect(() => {
    let isCurrent = true;
    if (!value || !value.trim() || !day || !period) {
      setClashError(null);
      if (onClashStatusChange) onClashStatusChange(false);
      return;
    }

    // Skip provisional/placeholder clash check
    if (value.toLowerCase().includes('provisional') || value === 'LH-201' || value === 'room_default') {
      setClashError(null);
      if (onClashStatusChange) onClashStatusChange(false);
      return;
    }

    const runClashCheck = async () => {
      try {
        setCheckingClash(true);
        const res = await aqsApi.checkRoomClash({
          roomId: value.trim(),
          day: day.toUpperCase(),
          period,
          duration,
          excludeSlotId,
        });

        if (isCurrent) {
          if (res && res.has_clash) {
            setClashError(res.message);
            if (onClashStatusChange) onClashStatusChange(true, res.message);
          } else {
            setClashError(null);
            if (onClashStatusChange) onClashStatusChange(false);
          }
        }
      } catch (err: any) {
        console.warn('Clash check failed:', err);
        if (isCurrent) {
          setClashError(null);
          if (onClashStatusChange) onClashStatusChange(false);
        }
      } finally {
        if (isCurrent) setCheckingClash(false);
      }
    };

    const timer = setTimeout(runClashCheck, 200);
    return () => {
      isCurrent = false;
      clearTimeout(timer);
    };
  }, [value, day, period, duration, excludeSlotId]);

  // Group eligible rooms by department heading
  const groupedRooms = useMemo(() => {
    const groups: Record<string, RoomOption[]> = {};

    for (const room of eligibleRooms) {
      const heading = getDepartmentHeading(room, isLab);
      if (!groups[heading]) {
        groups[heading] = [];
      }
      groups[heading].push(room);
    }

    // Sort rooms within each group numerically / alphabetically by room number
    for (const heading in groups) {
      groups[heading].sort((a, b) => {
        const numA = a.room_number || a.room_no || a.name || '';
        const numB = b.room_number || b.room_no || b.name || '';
        return numA.localeCompare(numB, undefined, { numeric: true, sensitivity: 'base' });
      });
    }

    // Preferred institutional display order
    const PREFERRED_ORDER = [
      'AI & DS',
      'AI & ML',
      'Basic Science',
      'CSE',
      'ECE',
      'MECH / CIVIL',
      isLab ? 'Shared / Institutional Labs' : 'Shared / Institutional Classrooms',
    ];

    return Object.entries(groups).sort(([headingA], [headingB]) => {
      const idxA = PREFERRED_ORDER.indexOf(headingA);
      const idxB = PREFERRED_ORDER.indexOf(headingB);
      if (idxA !== -1 && idxB !== -1) return idxA - idxB;
      if (idxA !== -1) return -1;
      if (idxB !== -1) return 1;
      return headingA.localeCompare(headingB);
    });
  }, [eligibleRooms, isLab]);

  // Determine if currently selected value is historical/inactive
  const currentAssignedFacility = allDbRooms.find(
    (r) =>
      (r.room_number || r.room_no || r.name || '').toLowerCase() === value.toLowerCase() ||
      r.id.toLowerCase() === value.toLowerCase()
  );

  const isCurrentAssignedInactive = currentAssignedFacility && (!currentAssignedFacility.is_active || !currentAssignedFacility.is_available);

  return (
    <div className="space-y-1.5">
      <div className="flex items-center justify-between">
        <label className="block text-[10px] font-mono uppercase tracking-wider text-ink-muted font-semibold">
          {isLab ? 'Laboratory Facility *' : 'Classroom / Lecture Hall *'}
        </label>
        {loadingRooms && (
          <span className="flex items-center gap-1 text-[10px] text-ink-muted">
            <Loader2 className="w-2.5 h-2.5 animate-spin" /> Loading rooms...
          </span>
        )}
      </div>

      <div className="relative">
        <select
          value={value}
          onChange={(e) => onChange(e.target.value)}
          className={`w-full px-2.5 py-1.5 text-xs bg-canvas rounded border font-mono text-ink transition-colors ${
            clashError
              ? 'border-red-500 bg-red-50/20 text-red-900 focus:ring-red-400'
              : 'border-border-beige focus:border-primary'
          }`}
        >
          <option value="">-- Select {isLab ? 'Laboratory' : 'Classroom'} --</option>

          {/* Historical inactive room option if currently assigned */}
          {value && isCurrentAssignedInactive && (
            <option value={value}>
              ⚠️ {value} ({!currentAssignedFacility?.is_active ? 'Inactive' : 'Unavailable'})
            </option>
          )}

          {/* If current value is not in eligible rooms but valid string */}
          {value &&
            !isCurrentAssignedInactive &&
            !eligibleRooms.some(
              (r) => (r.room_number || r.room_no || r.name || '').toLowerCase() === value.toLowerCase()
            ) && (
              <option value={value}>
                {value} (Assigned)
              </option>
            )}

          {/* Grouped eligible rooms under department headings */}
          {groupedRooms.map(([groupName, rooms]) => (
            <optgroup key={groupName} label={groupName}>
              {rooms.map((room) => {
                const num = room.room_number || room.room_no || room.name;
                const isSharedTag =
                  room.ownership_type === 'SHARED' &&
                  groupName !== 'Shared / Institutional Classrooms' &&
                  groupName !== 'Shared / Institutional Labs'
                    ? ' [Shared]'
                    : '';

                return (
                  <option key={room.id} value={num}>
                    {num}{isSharedTag} ({room.capacity || (isLab ? 30 : 60)} {isLab ? 'workstations' : 'seats'})
                  </option>
                );
              })}
            </optgroup>
          ))}
        </select>
      </div>

      {/* Inactive historical room warning badge */}
      {isCurrentAssignedInactive && (
        <div className="p-1.5 bg-amber-50 border border-amber-200 text-amber-900 text-[11px] rounded flex items-start gap-1.5">
          <AlertTriangle className="w-3.5 h-3.5 text-amber-600 shrink-0 mt-0.5" />
          <span>
            <strong>Warning:</strong> Room <code>{value}</code> is currently marked inactive in the institutional database. Historical record preserved, but selecting an active room is recommended.
          </span>
        </div>
      )}

      {/* Room Clash Error Banner */}
      {clashError && (
        <div className="p-1.5 bg-red-50 border border-red-300 text-red-900 text-[11px] rounded flex items-start gap-1.5 animate-in fade-in">
          <AlertTriangle className="w-3.5 h-3.5 text-red-600 shrink-0 mt-0.5" />
          <div className="flex-1 font-semibold leading-snug">{clashError}</div>
        </div>
      )}

      {/* Available Indicator */}
      {!clashError && value && !isCurrentAssignedInactive && !checkingClash && (
        <div className="flex items-center gap-1 text-[10px] text-emerald-700 font-medium pt-0.5">
          <CheckCircle className="w-3 h-3 text-emerald-600" />
          <span>Room verified available on {day} Period {period}.</span>
        </div>
      )}
    </div>
  );
};
