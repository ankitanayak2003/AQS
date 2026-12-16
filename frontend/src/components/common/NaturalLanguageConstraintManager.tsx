import React, { useState, useEffect, useCallback } from 'react';
import {
  Sparkles,
  Sliders,
  CheckCircle2,
  AlertTriangle,
  RotateCcw,
  Trash2,
  X,
  Send,
  Loader2,
  ShieldCheck,
  ShieldAlert,
  Info,
  Filter,
  Lock,
  History,
  HelpCircle,
} from 'lucide-react';
import {
  aqsApi,
  SoftConstraint,
  ConstraintPreviewResponse,
} from '../../services/api';

interface NaturalLanguageConstraintManagerProps {
  isOpen: boolean;
  onClose: () => void;
  departmentId?: string;
  departmentCode?: string;
  onConstraintsChanged?: () => void;
}

const SUGGESTED_PROMPTS = [
  'Keep faculty free during the last period whenever possible.',
  'Avoid giving faculty more than two continuous classes.',
  'Prefer practical sessions in the afternoon.',
  'Avoid theory classes immediately before or after practical sessions.',
  'Try to distribute classes evenly across the week.',
  'Give faculty a break between long teaching sessions.',
  'Prefer morning sessions for theory classes.',
  'Avoid scheduling the same subject multiple times on the same day.',
  'Remove the preference for afternoon practical sessions.',
  'Increase the importance of faculty preferences.',
  'Reduce the importance of keeping the last period free.',
];

const PROTECTED_HARD_CONSTRAINTS_LIST = [
  {
    id: 'HARD_FACULTY_NO_OVERLAP',
    name: 'Faculty Simultaneous Clash Prevention',
    description: 'A faculty member cannot teach more than one lecture, lab, duty, or external session at the same time.',
    enforcement: 'SUM(W[u, f, d, p]) <= 1 and external busy masks = 0',
  },
  {
    id: 'HARD_ROOM_NO_OVERLAP',
    name: 'Classroom Double-Booking Prevention',
    description: 'A classroom cannot host more than one lecture session at the same time across all departments.',
    enforcement: 'SUM(X[u, d, p, v]) <= 1 and external rooms busy = 0',
  },
  {
    id: 'HARD_LAB_NO_OVERLAP',
    name: 'Laboratory Facility Double-Booking Prevention',
    description: 'A laboratory cannot host more than one batch session simultaneously.',
    enforcement: 'SUM(X[u, d, p, lab_v]) <= 1 and external labs busy = 0',
  },
  {
    id: 'HARD_LUNCH_BREAK',
    name: 'Mandatory Institutional Lunch Break',
    description: 'No academic teaching sessions can start or span across the designated institutional lunch period.',
    enforcement: 'Y[u, d, lunch_period] == 0 for all scheduling units',
  },
  {
    id: 'HARD_DEAN_LOCKED_SLOTS',
    name: 'Dean Institutional Locked Slots Preservation',
    description: 'Pre-reserved institutional activity slots locked by the Dean are immutable and preserved unconditionally.',
    enforcement: 'Y[u, l_day, l_p] == 0 and assigned faculty blocked from concurrent teaching',
  },
  {
    id: 'HARD_MAX_WORKLOAD',
    name: 'Statutory Faculty Maximum Workload Limit',
    description: 'Faculty weekly teaching hours cannot exceed regulatory designation ceilings (16 hrs Asst Prof, 14 hrs Assoc Prof/Prof, 8 hrs HoD, 4 hrs Dean).',
    enforcement: 'SUM(duration * Z[u, f]) <= faculty_available_capacity[f]',
  },
  {
    id: 'HARD_THEORY_LAB_ADJACENCY',
    name: 'Theory-Lab Adjacency Restriction',
    description: 'No theory lecture can be scheduled immediately before (p-1) or immediately after (p+2) a faculty member\'s 2-hour lab session.',
    enforcement: 'W[u_lab, f, d, p] + W[u_th, f, d, p-1] <= 1 and W[u_lab, f, d, p] + W[u_th, f, d, p+2] <= 1',
  },
  {
    id: 'HARD_THEORY_MAX_ONE_PER_DAY',
    name: 'Single Theory Lecture per Subject per Day',
    description: 'At most one theory lecture session of the same subject can be scheduled in a section on any given day.',
    enforcement: 'SUM(Y[u_th, d, p] for p in periods) <= 1',
  },
];

export const NaturalLanguageConstraintManager: React.FC<NaturalLanguageConstraintManagerProps> = ({
  isOpen,
  onClose,
  departmentId,
  departmentCode,
  onConstraintsChanged,
}) => {
  const [activeTab, setActiveTab] = useState<'soft' | 'hard' | 'history'>('soft');
  const [constraints, setConstraints] = useState<SoftConstraint[]>([]);
  const [historyEntries, setHistoryEntries] = useState<any[]>([]);
  const [isLoading, setIsLoading] = useState(false);
  const [isLoadingHistory, setIsLoadingHistory] = useState(false);
  const [instruction, setInstruction] = useState('');
  const [isParsing, setIsParsing] = useState(false);
  const [isApplying, setIsApplying] = useState(false);
  const [isReverting, setIsReverting] = useState(false);
  const [preview, setPreview] = useState<ConstraintPreviewResponse | null>(null);
  const [feedback, setFeedback] = useState<{ type: 'success' | 'error' | 'info'; message: string } | null>(null);
  const [filterCategory, setFilterCategory] = useState<string>('ALL');

  const fetchConstraints = useCallback(async () => {
    setIsLoading(true);
    try {
      const data = await aqsApi.getSoftConstraints(departmentId);
      setConstraints(data || []);
    } catch (err: any) {
      console.error('Failed to load soft constraints:', err);
      setFeedback({
        type: 'error',
        message: err?.message || 'Failed to load scheduling constraints from backend.',
      });
    } finally {
      setIsLoading(false);
    }
  }, [departmentId]);

  const fetchHistory = useCallback(async () => {
    setIsLoadingHistory(true);
    try {
      const data = await aqsApi.getConstraintAuditHistory(
        departmentId ? 'DEPARTMENT' : undefined,
        departmentId || undefined,
        50
      );
      setHistoryEntries(data || []);
    } catch (err: any) {
      console.error('Failed to load audit history:', err);
    } finally {
      setIsLoadingHistory(false);
    }
  }, [departmentId]);

  useEffect(() => {
    if (isOpen) {
      fetchConstraints();
      if (activeTab === 'history') {
        fetchHistory();
      }
      setPreview(null);
      setFeedback(null);
    }
  }, [isOpen, fetchConstraints, fetchHistory, activeTab]);

  if (!isOpen) return null;

  const handleParseInstruction = async (textToParse?: string) => {
    const text = (textToParse || instruction).trim();
    if (!text) return;
    setIsParsing(true);
    setFeedback(null);
    try {
      const result = await aqsApi.parseConstraintInstruction(text, departmentId);
      setPreview(result);
      if (!result.is_safe) {
        setFeedback({
          type: 'error',
          message: `Operation intercepted: ${result.rejection_reason || result.safety_message || 'Hard constraint tampering blocked'}.`,
        });
      } else if (!result.is_supported || result.requires_clarification) {
        setFeedback({
          type: 'info',
          message: result.explanation,
        });
      }
    } catch (err: any) {
      console.error('Error parsing instruction:', err);
      setFeedback({
        type: 'error',
        message: err?.message || 'Failed to analyze natural language instruction.',
      });
    } finally {
      setIsParsing(false);
    }
  };

  const handleApplyPreview = async () => {
    if (!preview || !preview.is_safe || !preview.is_supported) return;
    if (preview.operation === 'QUERY') {
      setFeedback({ type: 'info', message: preview.explanation || 'Query operations do not modify stored constraints.' });
      return;
    }
    setIsApplying(true);
    try {
      const remainingAdditional = preview.additional_constraints || [];
      await aqsApi.applyConstraintOperation({
        ...preview,
        scope_id: preview.scope_id || departmentId || 'ALL',
      });
      if (remainingAdditional.length > 0) {
        const [nextItem, ...rest] = remainingAdditional;
        setFeedback({
          type: 'info',
          message: `Applied ${preview.rule_name || preview.target_rule_type}. ${remainingAdditional.length} additional constraint(s) require separate confirmation below.`,
        });
        setPreview({
          ...nextItem,
          additional_constraints: rest,
        });
      } else {
        setFeedback({
          type: 'success',
          message: `Successfully applied: ${preview.rule_name || preview.name || preview.target_rule_type}`,
        });
        setPreview(null);
        setInstruction('');
      }
      await fetchConstraints();
      onConstraintsChanged?.();
    } catch (err: any) {
      console.error('Failed to apply constraint operation:', err);
      setFeedback({
        type: 'error',
        message: err?.message || 'Failed to execute constraint update.',
      });
    } finally {
      setIsApplying(false);
    }
  };

  const handleToggleConstraint = async (id: string) => {
    try {
      await aqsApi.toggleSoftConstraint(id);
      await fetchConstraints();
      onConstraintsChanged?.();
    } catch (err: any) {
      console.error('Failed to toggle constraint:', err);
      setFeedback({
        type: 'error',
        message: err?.message || 'Failed to update constraint status.',
      });
    }
  };

  const handleWeightChange = async (id: string, weight: number) => {
    try {
      await aqsApi.updateSoftConstraint(id, { weight });
      setConstraints((prev) =>
        prev.map((c) => (c.id === id ? { ...c, weight } : c))
      );
      onConstraintsChanged?.();
    } catch (err: any) {
      console.error('Failed to update weight:', err);
      setFeedback({
        type: 'error',
        message: err?.message || 'Failed to update constraint weight.',
      });
    }
  };

  const handleDeleteConstraint = async (id: string) => {
    if (!window.confirm('Are you sure you want to delete this soft constraint rule?')) return;
    try {
      await aqsApi.deleteSoftConstraint(id);
      setFeedback({ type: 'info', message: 'Constraint deleted. You can undo this using "Revert Last Change".' });
      await fetchConstraints();
      onConstraintsChanged?.();
    } catch (err: any) {
      console.error('Failed to delete constraint:', err);
      setFeedback({
        type: 'error',
        message: err?.message || 'Failed to delete constraint.',
      });
    }
  };

  const handleRevert = async () => {
    setIsReverting(true);
    try {
      const res = await aqsApi.revertConstraintOperation();
      setFeedback({
        type: 'success',
        message: `Successfully reverted: ${res?.reverted?.action || 'previous change'}.`,
      });
      await fetchConstraints();
      if (activeTab === 'history') {
        await fetchHistory();
      }
      onConstraintsChanged?.();
    } catch (err: any) {
      console.error('Failed to revert constraint:', err);
      setFeedback({
        type: 'error',
        message: err?.message || 'No previous operations available to revert.',
      });
    } finally {
      setIsReverting(false);
    }
  };

  const filteredConstraints = constraints.filter((c) => {
    if (filterCategory === 'ALL') return true;
    return c.category === filterCategory;
  });

  return (
    <div className="fixed inset-0 z-50 overflow-y-auto bg-black/50 backdrop-blur-xs flex items-center justify-center p-3 sm:p-5 animate-fade-in">
      <div className="bg-surface rounded-card border border-border-beige shadow-crisp-xl w-full max-w-4xl max-h-[90vh] flex flex-col overflow-hidden text-ink">
        
        {/* Modal Header */}
        <div className="px-5 py-4 border-b border-border-beige flex items-center justify-between bg-canvas-paper">
          <div className="flex items-center gap-2.5">
            <div className="p-2 rounded bg-primary-subtle text-primary border border-primary/20">
              <Sparkles className="w-5 h-5" />
            </div>
            <div>
              <div className="flex items-center gap-2">
                <h3 className="font-headline text-lg sm:text-xl font-bold text-primary">
                  Scheduling Preferences & Constraints
                </h3>
                {departmentCode && (
                  <span className="px-2 py-0.5 rounded text-[10px] font-mono font-bold bg-primary-subtle text-primary border border-primary/20">
                    {departmentCode}
                  </span>
                )}
              </div>
              <p className="text-xs text-ink-muted">
                Tune CP-SAT solver objective weights using natural language or inspect protected academic rules.
              </p>
            </div>
          </div>
          <button
            type="button"
            onClick={onClose}
            className="p-1.5 rounded text-ink-muted hover:text-ink hover:bg-canvas-subtle transition-colors"
          >
            <X className="w-5 h-5" />
          </button>
        </div>

        {/* Navigation Tabs */}
        <div className="px-5 border-b border-border-beige bg-surface flex items-center gap-4 text-xs font-semibold">
          <button
            type="button"
            onClick={() => setActiveTab('soft')}
            className={`py-2.5 border-b-2 flex items-center gap-1.5 transition-colors ${
              activeTab === 'soft'
                ? 'border-primary text-primary'
                : 'border-transparent text-ink-muted hover:text-ink'
            }`}
          >
            <Sliders className="w-4 h-4" />
            <span>Configurable Soft Constraints ({constraints.length})</span>
          </button>

          <button
            type="button"
            onClick={() => setActiveTab('hard')}
            className={`py-2.5 border-b-2 flex items-center gap-1.5 transition-colors ${
              activeTab === 'hard'
                ? 'border-primary text-primary'
                : 'border-transparent text-ink-muted hover:text-ink'
            }`}
          >
            <Lock className="w-4 h-4 text-amber-600" />
            <span>Protected Hard Constraints ({PROTECTED_HARD_CONSTRAINTS_LIST.length})</span>
          </button>

          <button
            type="button"
            onClick={() => {
              setActiveTab('history');
              fetchHistory();
            }}
            className={`py-2.5 border-b-2 flex items-center gap-1.5 transition-colors ${
              activeTab === 'history'
                ? 'border-primary text-primary'
                : 'border-transparent text-ink-muted hover:text-ink'
            }`}
          >
            <History className="w-4 h-4" />
            <span>Audit History</span>
          </button>
        </div>

        {/* Modal Body */}
        <div className="flex-1 overflow-y-auto p-5 space-y-5">
          {/* Feedback Alert */}
          {feedback && (
            <div
              className={`p-3 rounded-card text-xs flex items-start justify-between gap-2 border ${
                feedback.type === 'success'
                  ? 'bg-emerald-50 text-emerald-900 border-emerald-300'
                  : feedback.type === 'error'
                  ? 'bg-rose-50 text-rose-900 border-rose-300'
                  : 'bg-sky-50 text-sky-900 border-sky-300'
              }`}
            >
              <div className="flex items-center gap-2">
                {feedback.type === 'success' ? (
                  <CheckCircle2 className="w-4 h-4 text-emerald-600 flex-shrink-0" />
                ) : feedback.type === 'error' ? (
                  <AlertTriangle className="w-4 h-4 text-rose-600 flex-shrink-0" />
                ) : (
                  <Info className="w-4 h-4 text-sky-600 flex-shrink-0" />
                )}
                <span>{feedback.message}</span>
              </div>
              <button
                type="button"
                onClick={() => setFeedback(null)}
                className="text-current hover:opacity-75"
              >
                <X className="w-3.5 h-3.5" />
              </button>
            </div>
          )}

          {activeTab === 'soft' && (
            <>
              {/* Natural-Language Input Box */}
              <div className="p-4 bg-canvas-paper rounded-card border border-border-beige shadow-crisp-sm space-y-3">
                <div className="flex items-center justify-between">
                  <label className="text-xs font-bold uppercase tracking-wider text-ink-light flex items-center gap-1.5">
                    <Sparkles className="w-3.5 h-3.5 text-primary" />
                    Natural-Language Scheduling Assistant
                  </label>
                  <span className="text-[11px] text-ink-muted">
                    Converts plain English into allowlisted CP-SAT objective terms
                  </span>
                </div>

                <div className="relative">
                  <textarea
                    value={instruction}
                    onChange={(e) => setInstruction(e.target.value)}
                    placeholder="e.g. 'Keep faculty free during the last period' or 'Prefer practical sessions in the afternoon'..."
                    rows={2}
                    className="w-full text-xs p-3 rounded border border-border-beige bg-surface text-ink placeholder:text-ink-light focus:outline-none focus:ring-1 focus:ring-primary focus:border-primary resize-none"
                  />
                  <button
                    type="button"
                    disabled={isParsing || !instruction.trim()}
                    onClick={() => handleParseInstruction()}
                    className="absolute right-2.5 bottom-3 px-3 py-1.5 rounded bg-primary text-white text-xs font-semibold hover:bg-primary-hover disabled:opacity-50 disabled:cursor-not-allowed flex items-center gap-1.5 shadow-crisp-sm transition-colors"
                  >
                    {isParsing ? (
                      <Loader2 className="w-3.5 h-3.5 animate-spin" />
                    ) : (
                      <Send className="w-3.5 h-3.5" />
                    )}
                    <span>Interpret & Preview</span>
                  </button>
                </div>

                {/* Suggested Prompts Carousel */}
                <div className="flex flex-wrap items-center gap-1.5 pt-1">
                  <span className="text-[11px] text-ink-muted flex items-center gap-1 mr-1">
                    <HelpCircle className="w-3 h-3" /> Quick examples:
                  </span>
                  {SUGGESTED_PROMPTS.slice(0, 6).map((prompt, idx) => (
                    <button
                      key={idx}
                      type="button"
                      onClick={() => {
                        setInstruction(prompt);
                        handleParseInstruction(prompt);
                      }}
                      className="px-2 py-0.5 rounded text-[11px] bg-surface hover:bg-canvas-subtle border border-border-beige text-ink-muted hover:text-ink transition-colors"
                    >
                      {prompt}
                    </button>
                  ))}
                </div>
              </div>

              {/* Preview Card */}
              {preview && (
                <div
                  className={`p-4 rounded-card border shadow-crisp transition-all animate-fade-in ${
                    preview.is_safe && preview.is_supported
                      ? 'bg-emerald-50/50 border-emerald-300 text-emerald-950'
                      : !preview.is_safe
                      ? 'bg-rose-50 border-rose-300 text-rose-950'
                      : 'bg-amber-50 border-amber-300 text-amber-950'
                  }`}
                >
                  <div className="flex items-start justify-between gap-3 pb-3 border-b border-current/10">
                    <div className="flex items-center gap-2">
                      {preview.is_safe && preview.is_supported ? (
                        <div className="p-1 rounded bg-emerald-100 text-emerald-700">
                          <ShieldCheck className="w-5 h-5" />
                        </div>
                      ) : !preview.is_safe ? (
                        <div className="p-1 rounded bg-rose-100 text-rose-700">
                          <ShieldAlert className="w-5 h-5" />
                        </div>
                      ) : (
                        <div className="p-1 rounded bg-amber-100 text-amber-700">
                          <AlertTriangle className="w-5 h-5" />
                        </div>
                      )}
                      <div>
                        <div className="flex items-center gap-2">
                          <span className="font-semibold text-xs uppercase tracking-wider">
                            {preview.intent || preview.operation} Preview
                          </span>
                          <span
                            className={`px-2 py-0.5 rounded text-[10px] font-mono font-bold uppercase tracking-wider ${
                              preview.is_safe && preview.is_supported
                                ? 'bg-emerald-200 text-emerald-900'
                                : !preview.is_safe
                                ? 'bg-rose-200 text-rose-900'
                                : 'bg-amber-200 text-amber-900'
                            }`}
                          >
                            {preview.is_safe && preview.is_supported
                              ? 'Allowlisted Soft Constraint'
                              : !preview.is_safe
                              ? 'Hard Constraint Tampering Blocked'
                              : 'Unsupported / Ambiguous Rule'}
                          </span>
                        </div>
                        <p className="text-xs mt-0.5">{preview.explanation}</p>
                      </div>
                    </div>
                    <button
                      type="button"
                      onClick={() => setPreview(null)}
                      className="p-1 rounded text-current hover:opacity-75"
                    >
                      <X className="w-4 h-4" />
                    </button>
                  </div>

                  {preview.is_safe && preview.is_supported ? (
                    <div className="mt-3 space-y-3 text-xs">
                      <div className="grid grid-cols-2 sm:grid-cols-4 gap-2 bg-surface/80 p-2.5 rounded border border-emerald-200">
                        <div>
                          <span className="text-[10px] text-ink-light block uppercase">Target Rule</span>
                          <span className="font-mono font-semibold text-ink">{preview.rule_name || preview.target_rule_type}</span>
                        </div>
                        <div>
                          <span className="text-[10px] text-ink-light block uppercase">Scope</span>
                          <span className="font-semibold text-ink">{preview.scope_type}: {preview.scope_id}</span>
                        </div>
                        <div>
                          <span className="text-[10px] text-ink-light block uppercase">Confidence</span>
                          <span className="font-semibold text-ink">{Math.round((preview.confidence_score || 0.95) * 100)}%</span>
                        </div>
                        <div>
                          <span className="text-[10px] text-ink-light block uppercase">Assigned Weight</span>
                          <span className="font-semibold text-ink">{preview.weight ?? preview.requested_weight ?? 10}</span>
                        </div>
                      </div>

                      {preview.additional_constraints && preview.additional_constraints.length > 0 && (
                        <div className="p-2.5 bg-amber-50/80 border border-amber-300 rounded text-[11px] text-amber-900 space-y-1">
                          <span className="font-semibold block">
                            Additional Recognized Constraints ({preview.additional_constraints.length}) — Require Separate Confirmation:
                          </span>
                          <ul className="list-disc pl-4 space-y-0.5 font-mono text-[10px]">
                            {preview.additional_constraints.map((extra, idx) => (
                              <li key={idx}>
                                {extra.rule_name || extra.target_rule_type} ({extra.operation}, weight {extra.weight})
                              </li>
                            ))}
                          </ul>
                        </div>
                      )}

                      <div className="flex items-center justify-end gap-2 pt-1">
                        <button
                          type="button"
                          onClick={() => setPreview(null)}
                          className="px-3 py-1.5 rounded text-xs font-semibold bg-white border border-border-beige text-ink hover:bg-canvas-subtle transition-colors"
                        >
                          Cancel
                        </button>
                        <button
                          type="button"
                          disabled={isApplying}
                          onClick={handleApplyPreview}
                          className="px-4 py-1.5 rounded text-xs font-semibold bg-emerald-700 hover:bg-emerald-800 text-white flex items-center gap-1.5 shadow-crisp-sm transition-colors disabled:opacity-50"
                        >
                          {isApplying ? (
                            <Loader2 className="w-3.5 h-3.5 animate-spin" />
                          ) : (
                            <CheckCircle2 className="w-3.5 h-3.5" />
                          )}
                          <span>Confirm & Apply to Solver</span>
                        </button>
                      </div>
                    </div>
                  ) : (
                    <div className="mt-3 text-xs opacity-90">
                      <p>
                        {preview.rejection_reason || preview.safety_message || preview.explanation}
                      </p>
                    </div>
                  )}
                </div>
              )}

              {/* Active Soft Constraints List & Sliders */}
              <div className="space-y-3">
                <div className="flex flex-col sm:flex-row sm:items-center justify-between gap-2 pb-1 border-b border-border-beige">
                  <div className="flex items-center gap-2">
                    <Sliders className="w-4 h-4 text-primary" />
                    <h4 className="font-headline text-sm font-bold text-ink">
                      Active Soft Constraints ({filteredConstraints.length})
                    </h4>
                  </div>

                  <div className="flex items-center gap-2">
                    {/* Filter dropdown */}
                    <div className="flex items-center gap-1 text-xs">
                      <Filter className="w-3.5 h-3.5 text-ink-light" />
                      <select
                        value={filterCategory}
                        onChange={(e) => setFilterCategory(e.target.value)}
                        className="text-xs px-2 py-1 rounded border border-border-beige bg-surface text-ink focus:outline-none focus:ring-1 focus:ring-primary"
                      >
                        <option value="ALL">All Categories</option>
                        <option value="FACULTY_PREFERENCE">Faculty Preferences</option>
                        <option value="ADJACENCY">Adjacency & Breaks</option>
                        <option value="COMPACTNESS">Time of Day</option>
                        <option value="SPREAD">Weekly Spread</option>
                        <option value="WORKLOAD">Workload Balance</option>
                      </select>
                    </div>

                    {/* Revert Button */}
                    <button
                      type="button"
                      disabled={isReverting}
                      onClick={handleRevert}
                      className="px-2.5 py-1 rounded text-xs font-semibold bg-canvas-paper hover:bg-canvas-subtle border border-border-beige text-ink flex items-center gap-1 shadow-crisp-sm transition-colors"
                      title="Undo the most recent constraint change"
                    >
                      {isReverting ? (
                        <Loader2 className="w-3.5 h-3.5 animate-spin" />
                      ) : (
                        <RotateCcw className="w-3.5 h-3.5" />
                      )}
                      <span>Revert Last</span>
                    </button>
                  </div>
                </div>

                {isLoading ? (
                  <div className="p-8 text-center text-xs text-ink-muted flex flex-col items-center justify-center gap-2">
                    <Loader2 className="w-6 h-6 animate-spin text-primary" />
                    <span>Loading active soft constraints from Firestore...</span>
                  </div>
                ) : filteredConstraints.length === 0 ? (
                  <div className="p-6 text-center text-xs text-ink-muted bg-canvas-paper rounded-card border border-border-beige">
                    No active soft constraints found for this category.
                  </div>
                ) : (
                  <div className="grid grid-cols-1 gap-2.5">
                    {filteredConstraints.map((c) => (
                      <div
                        key={c.id}
                        className={`p-3 rounded-card border transition-all ${
                          c.is_enabled
                            ? 'bg-surface border-border-beige shadow-crisp-sm'
                            : 'bg-canvas-subtle border-border-beige/60 opacity-60'
                        }`}
                      >
                        <div className="flex flex-col sm:flex-row sm:items-center justify-between gap-2">
                          <div className="space-y-1">
                            <div className="flex items-center gap-2">
                              <span className="font-semibold text-xs text-ink">{c.name}</span>
                              <span className="px-1.5 py-0.5 rounded text-[10px] font-mono bg-canvas-paper border border-border-beige text-ink-light">
                                {c.category}
                              </span>
                              <span className="px-1.5 py-0.5 rounded text-[10px] font-mono bg-canvas-paper border border-border-beige text-ink-light">
                                {c.scope_type}: {c.scope_id}
                              </span>
                            </div>
                            {c.description && (
                              <p className="text-[11px] text-ink-muted leading-relaxed">
                                {c.description}
                              </p>
                            )}
                          </div>

                          {/* Controls: Weight Slider, Toggle, Delete */}
                          <div className="flex items-center gap-3 flex-shrink-0 self-end sm:self-center">
                            {/* Weight Slider */}
                            <div className="flex items-center gap-2">
                              <span className="text-[10px] text-ink-light font-mono">
                                Weight: {c.weight}
                              </span>
                              <input
                                type="range"
                                min="1"
                                max="35"
                                value={c.weight}
                                disabled={!c.is_enabled}
                                onChange={(e) => handleWeightChange(c.id, Number(e.target.value))}
                                className="w-20 h-1.5 bg-canvas-subtle rounded-lg appearance-none cursor-pointer accent-primary"
                              />
                            </div>

                            {/* Toggle On/Off */}
                            <button
                              type="button"
                              onClick={() => handleToggleConstraint(c.id)}
                              className={`px-2.5 py-1 rounded text-[11px] font-semibold transition-colors border ${
                                c.is_enabled
                                  ? 'bg-emerald-100 text-emerald-800 border-emerald-300'
                                  : 'bg-zinc-200 text-zinc-600 border-zinc-300'
                              }`}
                            >
                              {c.is_enabled ? 'Active' : 'Disabled'}
                            </button>

                            {/* Delete Button */}
                            <button
                              type="button"
                              onClick={() => handleDeleteConstraint(c.id)}
                              className="p-1 rounded text-ink-light hover:text-rose-600 hover:bg-rose-50 transition-colors"
                              title="Delete rule"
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
            </>
          )}

          {activeTab === 'hard' && (
            <div className="space-y-4">
              <div className="p-3 bg-amber-50 rounded-card border border-amber-200 text-amber-900 text-xs flex items-center gap-2">
                <Lock className="w-4 h-4 text-amber-600 flex-shrink-0" />
                <span>
                  <strong>Immutable Academic Safety Rules:</strong> These hard constraints are mathematically enforced by Google OR-Tools CP-SAT. They cannot be bypassed, disabled, or weakened through natural language or manual overrides.
                </span>
              </div>

              <div className="grid grid-cols-1 gap-2.5">
                {PROTECTED_HARD_CONSTRAINTS_LIST.map((hc) => (
                  <div
                    key={hc.id}
                    className="p-3 rounded-card border border-border-beige bg-surface shadow-crisp-sm flex items-start gap-3"
                  >
                    <div className="p-1.5 rounded bg-amber-100 text-amber-800 mt-0.5">
                      <Lock className="w-4 h-4" />
                    </div>
                    <div className="space-y-1 flex-1">
                      <div className="flex items-center justify-between">
                        <span className="font-semibold text-xs text-ink">{hc.name}</span>
                        <span className="px-2 py-0.5 rounded text-[10px] font-mono font-bold bg-amber-100 text-amber-800 border border-amber-200 uppercase">
                          Hard Constraint (Protected)
                        </span>
                      </div>
                      <p className="text-[11px] text-ink-muted leading-relaxed">
                        {hc.description}
                      </p>
                      <p className="text-[10px] font-mono text-ink-light">
                        Enforcement: {hc.enforcement}
                      </p>
                    </div>
                  </div>
                ))}
              </div>
            </div>
          )}

          {activeTab === 'history' && (
            <div className="space-y-3">
              <div className="flex items-center justify-between pb-1 border-b border-border-beige">
                <div className="flex items-center gap-2">
                  <History className="w-4 h-4 text-primary" />
                  <h4 className="font-headline text-sm font-bold text-ink">
                    Persistent Constraint Audit History
                  </h4>
                </div>
                <button
                  type="button"
                  onClick={fetchHistory}
                  disabled={isLoadingHistory}
                  className="px-2 py-1 rounded text-xs font-semibold bg-canvas-paper hover:bg-canvas border border-border-beige text-ink"
                >
                  {isLoadingHistory ? 'Refreshing...' : 'Refresh History'}
                </button>
              </div>

              {isLoadingHistory ? (
                <div className="p-8 text-center text-xs text-ink-muted flex flex-col items-center justify-center gap-2">
                  <Loader2 className="w-6 h-6 animate-spin text-primary" />
                  <span>Loading audit records...</span>
                </div>
              ) : historyEntries.length === 0 ? (
                <div className="p-6 text-center text-xs text-ink-muted bg-canvas-paper rounded-card border border-border-beige">
                  No constraint modification records logged yet.
                </div>
              ) : (
                <div className="space-y-2 max-h-96 overflow-y-auto">
                  {historyEntries.map((entry) => (
                    <div
                      key={entry.id}
                      className="p-2.5 rounded bg-surface border border-border-beige text-xs flex items-center justify-between gap-3"
                    >
                      <div className="space-y-0.5">
                        <div className="flex items-center gap-2">
                          <span className={`px-1.5 py-0.2 rounded text-[10px] font-bold font-mono ${
                            entry.action === 'CREATE' || entry.action === 'ADD'
                              ? 'bg-emerald-100 text-emerald-800'
                              : entry.action === 'DELETE' || entry.action === 'DISABLE'
                              ? 'bg-rose-100 text-rose-800'
                              : 'bg-sky-100 text-sky-800'
                          }`}>
                            {entry.action}
                          </span>
                          <span className="font-semibold text-ink">{entry.constraint_id}</span>
                          <span className="text-[10px] text-ink-light">({entry.scope_type}: {entry.scope_id})</span>
                        </div>
                        <p className="text-[11px] text-ink-muted">{entry.details}</p>
                      </div>
                      <div className="text-right text-[10px] text-ink-light flex-shrink-0">
                        <div>{new Date(entry.timestamp).toLocaleDateString()} {new Date(entry.timestamp).toLocaleTimeString([], { hour: '2-digit', minute: '2-digit' })}</div>
                        <div className="font-mono">{entry.actor_role} ({entry.actor_id})</div>
                      </div>
                    </div>
                  ))}
                </div>
              )}
            </div>
          )}
        </div>

        {/* Modal Footer */}
        <div className="px-5 py-3 border-t border-border-beige bg-canvas-paper flex items-center justify-between text-xs">
          <span className="text-ink-muted text-[11px]">
            Active soft constraints directly guide CP-SAT solver objective weights during timetable generation.
          </span>
          <button
            type="button"
            onClick={onClose}
            className="px-4 py-1.5 rounded bg-primary text-white text-xs font-semibold hover:bg-primary-hover shadow-crisp-sm transition-colors"
          >
            Done
          </button>
        </div>

      </div>
    </div>
  );
};
