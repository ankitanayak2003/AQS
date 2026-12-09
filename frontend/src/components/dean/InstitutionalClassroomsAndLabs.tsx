import React, { useState, useEffect, useMemo } from 'react';
import {
  Plus,
  Edit2,
  Trash2,
  Check,
  X,
  AlertTriangle,
  Loader2,
  Building,
  RefreshCw,
  Power,
  Search,
  FileSpreadsheet,
  CheckCircle,
} from 'lucide-react';
import { aqsApi } from '../../services/api';

interface FacilityItem {
  id: string;
  name: string;
  room_number?: string;
  room_no?: string;
  room_type: 'CLASSROOM' | 'LAB' | 'SEMINAR_HALL' | string;
  department_id?: string | null;
  ownership_type: 'DEPARTMENT' | 'SHARED' | 'INSTITUTIONAL' | string;
  shared_departments?: string[];
  capacity: number;
  is_active: boolean;
  is_available: boolean;
  availability_status: 'AVAILABLE' | 'UNAVAILABLE' | 'MAINTENANCE' | string;
  notes?: string;
  updated_at?: string;
}

const ALL_DEPARTMENT_OPTIONS = [
  { id: 'dept_aids', label: 'Artificial Intelligence & Data Science' },
  { id: 'dept_aiml', label: 'Artificial Intelligence & Machine Learning' },
  { id: 'dept_basic_science', label: 'Basic Science (Math / Physics / Chem)' },
  { id: 'dept_cse', label: 'Computer Science & Engineering' },
  { id: 'dept_ece', label: 'Electronics & Communication Engineering' },
  { id: 'dept_mech', label: 'Mechanical Engineering' },
  { id: 'dept_civil', label: 'Civil Engineering' },
];

export const InstitutionalClassroomsAndLabs: React.FC = () => {
  const [facilities, setFacilities] = useState<FacilityItem[]>([]);
  const [loading, setLoading] = useState<boolean>(true);
  const [actionLoading, setActionLoading] = useState<string | null>(null);
  const [activeTab, setActiveTab] = useState<'CLASSROOMS' | 'LABS'>('CLASSROOMS');
  const [deptFilter, setDeptFilter] = useState<string>('ALL');
  const [statusFilter, setStatusFilter] = useState<string>('ALL');
  const [searchQuery, setSearchQuery] = useState<string>('');

  // Notification banners
  const [errorMsg, setErrorMsg] = useState<string>('');
  const [successMsg, setSuccessMsg] = useState<string>('');
  const [warningMsg, setWarningMsg] = useState<string>('');

  // Modal state
  const [modalOpen, setModalOpen] = useState<boolean>(false);
  const [editingFacility, setEditingFacility] = useState<FacilityItem | null>(null);

  // Form fields
  const [formRoomNumber, setFormRoomNumber] = useState<string>('');
  const [formName, setFormName] = useState<string>('');
  const [formRoomType, setFormRoomType] = useState<'CLASSROOM' | 'LAB'>('CLASSROOM');
  const [formDeptId, setFormDeptId] = useState<string>('');
  const [formOwnershipType, setFormOwnershipType] = useState<'DEPARTMENT' | 'SHARED' | 'INSTITUTIONAL'>('DEPARTMENT');
  const [formCapacity, setFormCapacity] = useState<number>(60);
  const [formAvailability, setFormAvailability] = useState<string>('AVAILABLE');
  const [formIsActive, setFormIsActive] = useState<boolean>(true);
  const [formNotes, setFormNotes] = useState<string>('');

  const loadFacilities = async () => {
    try {
      setLoading(true);
      setErrorMsg('');
      const data = await aqsApi.getRooms();
      if (Array.isArray(data)) {
        setFacilities(data);
      }
    } catch (err: any) {
      setErrorMsg(err.message || 'Failed to load institutional classrooms and laboratories.');
    } finally {
      setLoading(false);
    }
  };

  useEffect(() => {
    loadFacilities();
  }, []);

  const classrooms = useMemo(() => {
    return facilities.filter((f) => {
      const t = String(f.room_type || '').toUpperCase();
      return t === 'CLASSROOM' || t === 'SEMINAR_HALL';
    });
  }, [facilities]);

  const labs = useMemo(() => {
    return facilities.filter((f) => {
      const t = String(f.room_type || '').toUpperCase();
      return t === 'LAB';
    });
  }, [facilities]);

  const filteredItems = useMemo(() => {
    const list = activeTab === 'CLASSROOMS' ? classrooms : labs;
    return list.filter((item) => {
      // Dept filter
      if (deptFilter !== 'ALL') {
        if (deptFilter === 'SHARED_INSTITUTIONAL') {
          if (item.ownership_type !== 'SHARED' && item.ownership_type !== 'INSTITUTIONAL') {
            return false;
          }
        } else if (item.department_id !== deptFilter) {
          // If shared with this department, keep it
          const shared = item.shared_departments || [];
          if (!shared.includes(deptFilter)) {
            return false;
          }
        }
      }

      // Status filter
      if (statusFilter === 'ACTIVE' && !item.is_active) return false;
      if (statusFilter === 'INACTIVE' && item.is_active) return false;

      // Search query
      if (searchQuery.trim()) {
        const q = searchQuery.toLowerCase().trim();
        const num = (item.room_number || item.room_no || item.name || '').toLowerCase();
        const notes = (item.notes || '').toLowerCase();
        const dept = (item.department_id || '').toLowerCase();
        if (!num.includes(q) && !notes.includes(q) && !dept.includes(q)) {
          return false;
        }
      }

      return true;
    });
  }, [activeTab, classrooms, labs, deptFilter, statusFilter, searchQuery]);

  const handleOpenAdd = () => {
    setEditingFacility(null);
    setFormRoomNumber('');
    setFormName('');
    setFormRoomType(activeTab === 'CLASSROOMS' ? 'CLASSROOM' : 'LAB');
    setFormDeptId(ALL_DEPARTMENT_OPTIONS[0].id);
    setFormOwnershipType('DEPARTMENT');
    setFormCapacity(activeTab === 'CLASSROOMS' ? 60 : 30);
    setFormAvailability('AVAILABLE');
    setFormIsActive(true);
    setFormNotes('');
    setModalOpen(true);
  };

  const handleOpenEdit = (item: FacilityItem) => {
    setEditingFacility(item);
    setFormRoomNumber(item.room_number || item.room_no || item.name || '');
    setFormName(item.name || item.room_number || '');
    setFormRoomType(item.room_type === 'LAB' ? 'LAB' : 'CLASSROOM');
    setFormDeptId(item.department_id || '');
    setFormOwnershipType((item.ownership_type as any) || 'DEPARTMENT');
    setFormCapacity(item.capacity || (item.room_type === 'LAB' ? 30 : 60));
    setFormAvailability(item.availability_status || (item.is_available ? 'AVAILABLE' : 'MAINTENANCE'));
    setFormIsActive(item.is_active !== false);
    setFormNotes(item.notes || '');
    setModalOpen(true);
  };

  const handleToggleActive = async (item: FacilityItem) => {
    try {
      setActionLoading(item.id);
      setErrorMsg('');
      setWarningMsg('');
      const res = await aqsApi.toggleRoomActive(item.id);
      if (res && res.warning) {
        setWarningMsg(res.warning);
      } else {
        setSuccessMsg(`Facility ${item.room_number || item.name} active status updated to ${res.is_active ? 'Active' : 'Inactive'}.`);
      }
      await loadFacilities();
    } catch (err: any) {
      setErrorMsg(err.message || 'Failed to toggle active status.');
    } finally {
      setActionLoading(null);
    }
  };

  const handleDelete = async (item: FacilityItem) => {
    const label = item.room_number || item.name;
    if (!window.confirm(`Are you sure you want to permanently delete facility ${label}? This operation cannot be undone.`)) {
      return;
    }
    try {
      setActionLoading(item.id);
      setErrorMsg('');
      await aqsApi.deleteRoom(item.id);
      setSuccessMsg(`Facility ${label} deleted successfully.`);
      await loadFacilities();
    } catch (err: any) {
      setErrorMsg(err.message || `Cannot delete ${label}. It may be currently allocated in scheduled timetable slots.`);
    } finally {
      setActionLoading(null);
    }
  };

  const handleSaveFacility = async (e: React.FormEvent) => {
    e.preventDefault();
    if (!formRoomNumber.trim()) {
      setErrorMsg('Room or Laboratory number is required.');
      return;
    }
    if (formCapacity <= 0) {
      setErrorMsg('Capacity must be greater than zero.');
      return;
    }

    try {
      setActionLoading('saving');
      setErrorMsg('');
      const cleanNum = formRoomNumber.trim().replace(/\s+/g, '');
      const isLab = formRoomType === 'LAB';
      const docId = editingFacility
        ? editingFacility.id
        : isLab
        ? `lab_${cleanNum.toLowerCase()}`
        : `room_${cleanNum.toLowerCase()}`;

      const payload = {
        id: docId,
        room_number: cleanNum,
        name: formName.trim() || (isLab ? `Laboratory ${cleanNum}` : cleanNum),
        room_type: formRoomType,
        department_id: formOwnershipType === 'INSTITUTIONAL' ? null : (formDeptId || null),
        ownership_type: formOwnershipType,
        shared_departments: formOwnershipType === 'SHARED' ? (formDeptId ? [formDeptId] : []) : [],
        capacity: Number(formCapacity),
        is_active: formIsActive,
        is_available: formAvailability === 'AVAILABLE',
        availability_status: formAvailability,
        notes: formNotes.trim() || undefined,
      };

      if (editingFacility) {
        await aqsApi.updateRoom(editingFacility.id, payload);
        setSuccessMsg(`Facility ${cleanNum} updated successfully.`);
      } else {
        await aqsApi.createRoom(payload);
        setSuccessMsg(`Facility ${cleanNum} created successfully.`);
      }

      setModalOpen(false);
      await loadFacilities();
    } catch (err: any) {
      setErrorMsg(err.message || 'Failed to save facility.');
    } finally {
      setActionLoading(null);
    }
  };

  const handleExcelSync = async () => {
    if (!window.confirm('Synchronize official classrooms and laboratories from Classrooms.xlsx? Existing custom Dean notes and capacities will be preserved.')) {
      return;
    }
    try {
      setActionLoading('sync');
      setErrorMsg('');
      const res = await aqsApi.importClassrooms(false);
      setSuccessMsg(`Classroom & Lab sync complete: ${res.created_count} created, ${res.updated_count} refreshed (${res.total_parsed} total).`);
      await loadFacilities();
    } catch (err: any) {
      setErrorMsg(err.message || 'Failed to import Classrooms Excel file.');
    } finally {
      setActionLoading(null);
    }
  };

  const getDepartmentLabel = (item: FacilityItem) => {
    if (item.ownership_type === 'INSTITUTIONAL') {
      return 'Institutional Campus Facility';
    }
    if (item.ownership_type === 'SHARED') {
      if (item.shared_departments && item.shared_departments.length > 0) {
        const names = item.shared_departments.map((d) => d.replace('dept_', '').toUpperCase()).join(' & ');
        return `Shared (${names})`;
      }
      return 'Campus Shared / Multi-Department';
    }
    const match = ALL_DEPARTMENT_OPTIONS.find((d) => d.id === item.department_id);
    return match ? match.label : (item.department_id || 'Departmental').replace('dept_', '').toUpperCase();
  };

  return (
    <div className="bg-surface rounded-card border border-border-beige shadow-crisp p-4 sm:p-5">
      {/* Section Header */}
      <div className="flex flex-col sm:flex-row sm:items-center justify-between gap-3 mb-4">
        <div>
          <div className="flex items-center gap-2">
            <Building className="w-5 h-5 text-primary" />
            <h3 className="text-base font-semibold text-ink">
              Institutional Classrooms & Laboratories
            </h3>
          </div>
          <p className="text-xs text-ink-muted mt-0.5">
            Centrally manage database-backed classrooms, departmental rooms, and laboratory facilities across the institution.
          </p>
        </div>

        <div className="flex items-center gap-2">
          <button
            type="button"
            onClick={handleExcelSync}
            disabled={actionLoading !== null}
            className="flex items-center gap-1.5 px-3 py-1.5 text-xs font-medium rounded border border-border-beige bg-surface hover:bg-canvas text-ink transition-colors disabled:opacity-50"
            title="Import or synchronize rooms from Classrooms.xlsx"
          >
            {actionLoading === 'sync' ? (
              <Loader2 className="w-3.5 h-3.5 animate-spin text-primary" />
            ) : (
              <FileSpreadsheet className="w-3.5 h-3.5 text-emerald-700" />
            )}
            <span>Sync Excel</span>
          </button>

          <button
            type="button"
            onClick={loadFacilities}
            disabled={loading}
            className="p-1.5 rounded border border-border-beige bg-surface hover:bg-canvas text-ink-muted hover:text-ink transition-colors disabled:opacity-50"
            title="Refresh database records"
          >
            <RefreshCw className={`w-3.5 h-3.5 ${loading ? 'animate-spin text-primary' : ''}`} />
          </button>

          <button
            type="button"
            onClick={handleOpenAdd}
            className="flex items-center gap-1.5 px-3.5 py-1.5 text-xs font-semibold rounded bg-primary hover:bg-primary-hover text-white shadow-crisp transition-colors"
          >
            <Plus className="w-3.5 h-3.5" />
            <span>Add Facility</span>
          </button>
        </div>
      </div>

      {/* Notifications */}
      {errorMsg && (
        <div className="mb-3 p-2.5 bg-red-50 border border-red-200 text-red-900 text-xs rounded-md flex items-start gap-2">
          <AlertTriangle className="w-4 h-4 text-red-600 shrink-0 mt-0.5" />
          <div className="flex-1">{errorMsg}</div>
          <button type="button" onClick={() => setErrorMsg('')} className="text-red-500 hover:text-red-800">
            <X className="w-3.5 h-3.5" />
          </button>
        </div>
      )}
      {successMsg && (
        <div className="mb-3 p-2.5 bg-emerald-50 border border-emerald-200 text-emerald-900 text-xs rounded-md flex items-start gap-2">
          <CheckCircle className="w-4 h-4 text-emerald-600 shrink-0 mt-0.5" />
          <div className="flex-1">{successMsg}</div>
          <button type="button" onClick={() => setSuccessMsg('')} className="text-emerald-500 hover:text-emerald-800">
            <X className="w-3.5 h-3.5" />
          </button>
        </div>
      )}
      {warningMsg && (
        <div className="mb-3 p-2.5 bg-amber-50 border border-amber-200 text-amber-900 text-xs rounded-md flex items-start gap-2">
          <AlertTriangle className="w-4 h-4 text-amber-600 shrink-0 mt-0.5" />
          <div className="flex-1 font-medium">{warningMsg}</div>
          <button type="button" onClick={() => setWarningMsg('')} className="text-amber-500 hover:text-amber-800">
            <X className="w-3.5 h-3.5" />
          </button>
        </div>
      )}

      {/* Main Tabs and Filter Bar */}
      <div className="bg-surface rounded-card border border-border-beige p-3.5 shadow-crisp mb-3">
        <div className="flex flex-col sm:flex-row items-stretch sm:items-center justify-between gap-3 border-b border-border-beige pb-3 mb-3">
          {/* Tabs */}
          <div className="flex items-center gap-1.5 p-1 bg-canvas rounded-md border border-border-beige">
            <button
              type="button"
              onClick={() => setActiveTab('CLASSROOMS')}
              className={`px-3 py-1 text-xs font-semibold rounded transition-colors ${
                activeTab === 'CLASSROOMS'
                  ? 'bg-surface text-primary shadow-xs border border-border-beige'
                  : 'text-ink-muted hover:text-ink'
              }`}
            >
              Classrooms ({classrooms.length})
            </button>
            <button
              type="button"
              onClick={() => setActiveTab('LABS')}
              className={`px-3 py-1 text-xs font-semibold rounded transition-colors ${
                activeTab === 'LABS'
                  ? 'bg-surface text-primary shadow-xs border border-border-beige'
                  : 'text-ink-muted hover:text-ink'
              }`}
            >
              Laboratories ({labs.length})
            </button>
          </div>

          {/* Search */}
          <div className="relative min-w-[200px]">
            <Search className="w-3.5 h-3.5 text-ink-muted absolute left-2.5 top-1/2 -translate-y-1/2" />
            <input
              type="text"
              value={searchQuery}
              onChange={(e) => setSearchQuery(e.target.value)}
              placeholder={`Search ${activeTab === 'CLASSROOMS' ? 'classrooms' : 'labs'}...`}
              className="w-full pl-8 pr-2.5 py-1 text-xs bg-canvas rounded border border-border-beige font-mono text-ink placeholder:text-ink-muted"
            />
          </div>
        </div>

        {/* Filter dropdowns */}
        <div className="grid grid-cols-1 sm:grid-cols-2 lg:grid-cols-3 gap-2.5">
          <div>
            <label className="block text-[10px] font-mono uppercase tracking-wider text-ink-muted mb-0.5 font-semibold">
              Department Ownership / Scope
            </label>
            <select
              value={deptFilter}
              onChange={(e) => setDeptFilter(e.target.value)}
              className="w-full px-2.5 py-1 text-xs bg-canvas rounded border border-border-beige text-ink"
            >
              <option value="ALL">All Ownership Scopes</option>
              <option value="SHARED_INSTITUTIONAL">Shared & Institutional Facilities</option>
              {ALL_DEPARTMENT_OPTIONS.map((d) => (
                <option key={d.id} value={d.id}>
                  {d.label}
                </option>
              ))}
            </select>
          </div>

          <div>
            <label className="block text-[10px] font-mono uppercase tracking-wider text-ink-muted mb-0.5 font-semibold">
              Active Status
            </label>
            <select
              value={statusFilter}
              onChange={(e) => setStatusFilter(e.target.value)}
              className="w-full px-2.5 py-1 text-xs bg-canvas rounded border border-border-beige text-ink"
            >
              <option value="ALL">All Statuses (Active & Inactive)</option>
              <option value="ACTIVE">Active Facilities Only</option>
              <option value="INACTIVE">Inactive / Deactivated Only</option>
            </select>
          </div>

          <div className="flex items-end justify-between text-xs text-ink-muted px-1 pb-1">
            <span>
              Showing <strong className="text-ink">{filteredItems.length}</strong> of{' '}
              {activeTab === 'CLASSROOMS' ? classrooms.length : labs.length} facilities
            </span>
            {(deptFilter !== 'ALL' || statusFilter !== 'ALL' || searchQuery.trim()) && (
              <button
                type="button"
                onClick={() => {
                  setDeptFilter('ALL');
                  setStatusFilter('ALL');
                  setSearchQuery('');
                }}
                className="text-primary hover:underline text-[11px]"
              >
                Reset filters
              </button>
            )}
          </div>
        </div>
      </div>

      {/* Facilities Grid / Table */}
      {loading ? (
        <div className="p-8 text-center bg-surface rounded-card border border-border-beige">
          <Loader2 className="w-6 h-6 animate-spin text-primary mx-auto mb-2" />
          <p className="text-xs text-ink-muted">Loading institutional facilities from Firestore...</p>
        </div>
      ) : filteredItems.length === 0 ? (
        <div className="p-8 text-center bg-surface rounded-card border border-border-beige">
          <p className="text-xs font-medium text-ink-muted">
            No {activeTab.toLowerCase()} found matching the selected filter criteria.
          </p>
        </div>
      ) : (
        <div className="grid grid-cols-1 md:grid-cols-2 lg:grid-cols-3 gap-3">
          {filteredItems.map((facility) => {
            const isLab = facility.room_type === 'LAB';
            const roomNum = facility.room_number || facility.room_no || facility.name;
            const isCurrentlyActive = facility.is_active !== false;
            const isAvailable = facility.is_available && facility.availability_status === 'AVAILABLE';

            return (
              <div
                key={facility.id}
                className={`p-3.5 rounded-card border transition-all ${
                  isCurrentlyActive
                    ? 'bg-surface border-border-beige shadow-xs hover:border-border-muted'
                    : 'bg-canvas-muted/60 border-border-subtle opacity-75'
                }`}
              >
                <div className="flex items-start justify-between gap-2 mb-2">
                  <div className="flex items-center gap-2">
                    <span className="text-sm font-mono font-bold text-ink tracking-tight">
                      {roomNum}
                    </span>
                    <span
                      className={`px-1.5 py-0.5 rounded text-[10px] font-semibold font-mono uppercase ${
                        isLab
                          ? 'bg-purple-50 text-purple-800 border border-purple-200'
                          : 'bg-blue-50 text-blue-800 border border-blue-200'
                      }`}
                    >
                      {isLab ? 'Lab' : 'Classroom'}
                    </span>
                  </div>

                  {/* Status Badges */}
                  <div className="flex items-center gap-1.5">
                    <span
                      className={`px-1.5 py-0.5 rounded text-[10px] font-medium flex items-center gap-1 ${
                        isCurrentlyActive
                          ? 'bg-emerald-50 text-emerald-800 border border-emerald-200'
                          : 'bg-neutral-100 text-neutral-600 border border-neutral-300'
                      }`}
                      title={isCurrentlyActive ? 'Facility is in active use' : 'Facility is deactivated from allocation'}
                    >
                      <span className={`w-1.5 h-1.5 rounded-full ${isCurrentlyActive ? 'bg-emerald-600' : 'bg-neutral-400'}`} />
                      {isCurrentlyActive ? 'Active' : 'Inactive'}
                    </span>

                    <span
                      className={`px-1.5 py-0.5 rounded text-[10px] font-medium ${
                        isAvailable
                          ? 'bg-teal-50 text-teal-800 border border-teal-200'
                          : facility.availability_status === 'MAINTENANCE'
                          ? 'bg-amber-50 text-amber-800 border border-amber-200'
                          : 'bg-rose-50 text-rose-800 border border-rose-200'
                      }`}
                    >
                      {facility.availability_status || (isAvailable ? 'Available' : 'Unavailable')}
                    </span>
                  </div>
                </div>

                {/* Details */}
                <div className="space-y-1 text-xs">
                  <div className="flex items-center justify-between text-ink-muted">
                    <span className="font-mono text-[10px] uppercase">Department / Scope:</span>
                    <span className="font-medium text-ink text-right max-w-[210px] truncate" title={getDepartmentLabel(facility)}>
                      {getDepartmentLabel(facility)}
                    </span>
                  </div>

                  <div className="flex items-center justify-between text-ink-muted">
                    <span className="font-mono text-[10px] uppercase">Capacity:</span>
                    <span className="font-semibold text-ink">
                      {facility.capacity || (isLab ? 30 : 60)} {isLab ? 'Workstations' : 'Seats'}
                    </span>
                  </div>

                  {facility.notes && (
                    <div className="pt-1 text-[11px] text-ink-muted italic border-t border-border-subtle truncate" title={facility.notes}>
                      {facility.notes}
                    </div>
                  )}
                </div>

                {/* Actions */}
                <div className="flex items-center justify-end gap-1.5 pt-2.5 mt-2.5 border-t border-border-subtle">
                  <button
                    type="button"
                    onClick={() => handleToggleActive(facility)}
                    disabled={actionLoading === facility.id}
                    className={`flex items-center gap-1 px-2 py-1 rounded text-[11px] font-medium border transition-colors ${
                      isCurrentlyActive
                        ? 'border-neutral-300 text-neutral-700 hover:bg-neutral-100'
                        : 'border-emerald-300 bg-emerald-50 text-emerald-800 hover:bg-emerald-100'
                    }`}
                    title={isCurrentlyActive ? 'Deactivate facility' : 'Activate facility'}
                  >
                    {actionLoading === facility.id ? (
                      <Loader2 className="w-3 h-3 animate-spin" />
                    ) : (
                      <Power className="w-3 h-3" />
                    )}
                    <span>{isCurrentlyActive ? 'Deactivate' : 'Activate'}</span>
                  </button>

                  <button
                    type="button"
                    onClick={() => handleOpenEdit(facility)}
                    className="p-1 text-ink-muted hover:text-primary rounded hover:bg-canvas transition-colors"
                    title="Edit Facility Details"
                  >
                    <Edit2 className="w-3.5 h-3.5" />
                  </button>

                  <button
                    type="button"
                    onClick={() => handleDelete(facility)}
                    disabled={actionLoading === facility.id}
                    className="p-1 text-ink-muted hover:text-red-600 rounded hover:bg-canvas transition-colors"
                    title="Delete Facility"
                  >
                    <Trash2 className="w-3.5 h-3.5" />
                  </button>
                </div>
              </div>
            );
          })}
        </div>
      )}

      {/* Add / Edit Modal */}
      {modalOpen && (
        <div className="fixed inset-0 z-50 flex items-center justify-center p-4 bg-ink/40 backdrop-blur-xs">
          <div className="bg-surface rounded-card border border-border-beige shadow-crisp max-w-lg w-full p-5 overflow-hidden animate-in fade-in zoom-in-95 duration-150">
            <div className="flex items-center justify-between pb-3 border-b border-border-beige mb-4">
              <h4 className="font-semibold text-ink text-sm">
                {editingFacility ? `Edit Facility: ${editingFacility.room_number || editingFacility.name}` : 'Add New Institutional Facility'}
              </h4>
              <button
                type="button"
                onClick={() => setModalOpen(false)}
                className="text-ink-muted hover:text-ink rounded p-1"
              >
                <X className="w-4 h-4" />
              </button>
            </div>

            <form onSubmit={handleSaveFacility} className="space-y-3.5">
              <div className="grid grid-cols-2 gap-3">
                <div>
                  <label className="block text-[10px] font-mono uppercase tracking-wider text-ink-muted mb-0.5 font-semibold">
                    Room / Lab Number *
                  </label>
                  <input
                    type="text"
                    required
                    value={formRoomNumber}
                    onChange={(e) => setFormRoomNumber(e.target.value)}
                    placeholder="e.g. A305, F112"
                    className="w-full px-2.5 py-1.5 text-xs bg-canvas rounded border border-border-beige font-mono text-ink"
                  />
                </div>

                <div>
                  <label className="block text-[10px] font-mono uppercase tracking-wider text-ink-muted mb-0.5 font-semibold">
                    Facility Type *
                  </label>
                  <select
                    value={formRoomType}
                    onChange={(e) => {
                      const newType = e.target.value as 'CLASSROOM' | 'LAB';
                      setFormRoomType(newType);
                      if (!editingFacility) {
                        setFormCapacity(newType === 'LAB' ? 30 : 60);
                      }
                    }}
                    className="w-full px-2.5 py-1.5 text-xs bg-canvas rounded border border-border-beige text-ink"
                  >
                    <option value="CLASSROOM">Classroom / Lecture Hall</option>
                    <option value="LAB">Laboratory Facility</option>
                  </select>
                </div>
              </div>

              <div className="grid grid-cols-2 gap-3">
                <div>
                  <label className="block text-[10px] font-mono uppercase tracking-wider text-ink-muted mb-0.5 font-semibold">
                    Ownership Type *
                  </label>
                  <select
                    value={formOwnershipType}
                    onChange={(e) => setFormOwnershipType(e.target.value as any)}
                    className="w-full px-2.5 py-1.5 text-xs bg-canvas rounded border border-border-beige text-ink"
                  >
                    <option value="DEPARTMENT">Departmental Exclusive</option>
                    <option value="SHARED">Shared Across Departments</option>
                    <option value="INSTITUTIONAL">Institutional / Campus-Wide</option>
                  </select>
                </div>

                <div>
                  <label className="block text-[10px] font-mono uppercase tracking-wider text-ink-muted mb-0.5 font-semibold">
                    Owning Department
                  </label>
                  <select
                    value={formDeptId}
                    onChange={(e) => setFormDeptId(e.target.value)}
                    disabled={formOwnershipType === 'INSTITUTIONAL'}
                    className="w-full px-2.5 py-1.5 text-xs bg-canvas rounded border border-border-beige text-ink disabled:opacity-50"
                  >
                    <option value="">None / Campus Shared</option>
                    {ALL_DEPARTMENT_OPTIONS.map((d) => (
                      <option key={d.id} value={d.id}>
                        {d.label}
                      </option>
                    ))}
                  </select>
                </div>
              </div>

              <div className="grid grid-cols-2 gap-3">
                <div>
                  <label className="block text-[10px] font-mono uppercase tracking-wider text-ink-muted mb-0.5 font-semibold">
                    Capacity (Seats / Workstations) *
                  </label>
                  <input
                    type="number"
                    min={5}
                    max={500}
                    required
                    value={formCapacity}
                    onChange={(e) => setFormCapacity(Number(e.target.value))}
                    className="w-full px-2.5 py-1.5 text-xs bg-canvas rounded border border-border-beige text-ink"
                  />
                </div>

                <div>
                  <label className="block text-[10px] font-mono uppercase tracking-wider text-ink-muted mb-0.5 font-semibold">
                    Availability Status
                  </label>
                  <select
                    value={formAvailability}
                    onChange={(e) => setFormAvailability(e.target.value)}
                    className="w-full px-2.5 py-1.5 text-xs bg-canvas rounded border border-border-beige text-ink"
                  >
                    <option value="AVAILABLE">Available for Scheduling</option>
                    <option value="MAINTENANCE">Under Maintenance</option>
                    <option value="UNAVAILABLE">Unavailable / Locked</option>
                  </select>
                </div>
              </div>

              <div>
                <label className="flex items-center gap-2 cursor-pointer pt-1">
                  <input
                    type="checkbox"
                    checked={formIsActive}
                    onChange={(e) => setFormIsActive(e.target.checked)}
                    className="rounded border-border-beige text-primary focus:ring-0"
                  />
                  <span className="text-xs text-ink font-medium">
                    Active Facility (available for future timetable generation & manual assignment)
                  </span>
                </label>
              </div>

              <div>
                <label className="block text-[10px] font-mono uppercase tracking-wider text-ink-muted mb-0.5 font-semibold">
                  Facility Notes / Equipment Info (Optional)
                </label>
                <textarea
                  rows={2}
                  value={formNotes}
                  onChange={(e) => setFormNotes(e.target.value)}
                  placeholder="e.g. Equipped with high-performance GPUs and projectors."
                  className="w-full px-2.5 py-1.5 text-xs bg-canvas rounded border border-border-beige text-ink"
                />
              </div>

              <div className="flex items-center justify-end gap-2 pt-3 border-t border-border-beige">
                <button
                  type="button"
                  onClick={() => setModalOpen(false)}
                  className="px-3.5 py-1.5 text-xs rounded border border-border-beige hover:bg-canvas text-ink transition-colors"
                >
                  Cancel
                </button>
                <button
                  type="submit"
                  disabled={actionLoading !== null}
                  className="flex items-center gap-1.5 px-4 py-1.5 text-xs font-semibold rounded bg-primary hover:bg-primary-hover text-white shadow-crisp transition-colors disabled:opacity-50"
                >
                  {actionLoading === 'saving' ? (
                    <Loader2 className="w-3.5 h-3.5 animate-spin" />
                  ) : (
                    <Check className="w-3.5 h-3.5" />
                  )}
                  <span>Save Facility</span>
                </button>
              </div>
            </form>
          </div>
        </div>
      )}
    </div>
  );
};
