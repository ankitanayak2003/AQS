import React from 'react';
import { AlertTriangle, Loader2, Trash2, X } from 'lucide-react';

interface ClearTimetableConfirmModalProps {
  isOpen: boolean;
  isClearing: boolean;
  sectionLabel: string;
  onCancel: () => void;
  onConfirm: () => void;
}

export const ClearTimetableConfirmModal: React.FC<ClearTimetableConfirmModalProps> = ({
  isOpen,
  isClearing,
  sectionLabel,
  onCancel,
  onConfirm,
}) => {
  if (!isOpen) return null;

  return (
    <div
      className="fixed inset-0 z-50 flex items-center justify-center p-4 bg-ink/50 backdrop-blur-xs animate-fade-in"
      role="dialog"
      aria-modal="true"
      aria-labelledby="clear-timetable-modal-title"
    >
      <div className="bg-surface rounded-card border border-border-beige shadow-crisp max-w-md w-full p-4 space-y-3">
        <div className="flex items-center justify-between pb-2 border-b border-border-beige">
          <div className="flex items-center gap-2">
            <AlertTriangle className="w-4 h-4 text-rose-600 flex-shrink-0" />
            <h4 id="clear-timetable-modal-title" className="font-headline font-semibold text-ink text-sm">
              Clear All Timetable Slots — {sectionLabel}
            </h4>
          </div>
          <button
            type="button"
            disabled={isClearing}
            onClick={onCancel}
            className="p-1 text-ink-muted hover:text-ink rounded disabled:opacity-50"
            aria-label="Close confirmation dialog"
          >
            <X className="w-4 h-4" />
          </button>
        </div>

        <p className="text-xs text-ink leading-relaxed">
          Are you sure you want to clear all timetable slots for this section? This action will remove all current placements.
        </p>

        <div className="flex justify-end gap-2 pt-2 border-t border-border-beige">
          <button
            type="button"
            disabled={isClearing}
            onClick={onCancel}
            className="px-3 py-1.5 text-xs font-medium rounded border border-border-beige hover:bg-canvas-muted text-ink disabled:opacity-50"
          >
            Cancel
          </button>
          <button
            type="button"
            disabled={isClearing}
            onClick={onConfirm}
            className="inline-flex items-center gap-1.5 px-3.5 py-1.5 text-xs font-semibold rounded bg-rose-600 hover:bg-rose-700 text-white shadow-crisp disabled:opacity-60"
          >
            {isClearing ? (
              <Loader2 className="w-3.5 h-3.5 animate-spin" />
            ) : (
              <Trash2 className="w-3.5 h-3.5" />
            )}
            <span>{isClearing ? 'Clearing...' : 'Clear All'}</span>
          </button>
        </div>
      </div>
    </div>
  );
};
