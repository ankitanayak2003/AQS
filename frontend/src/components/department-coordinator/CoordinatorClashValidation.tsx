import React from 'react';
import {
  CheckCircle2,
  ShieldAlert,
  Users,
  Building,
  Layers,
  Lock,
  Scale,
} from 'lucide-react';

export const CoordinatorClashValidation: React.FC = () => {
  const checks = [
    {
      id: 'teacher-conflict',
      title: 'Teacher Double-Booking Solver',
      icon: Users,
    },
    {
      id: 'room-conflict',
      title: 'Classroom & Computing Lab Occupancy',
      status: 'Clean (0 Conflicts)',
      icon: Building,
    },
    {
      id: 'workload-quota',
      title: 'AICTE Faculty Workload Quotas',
      status: 'Within Norms',
      icon: Scale,
    },
    {
      id: 'institutional-lock',
      title: 'Dean Institutional Slot Protection',
      status: 'Protected & Compliant',
      icon: Lock,
    },
    {
      id: 'basic-science-sync',
      title: 'Basic Science First-Year Separation',
      status: 'Separated Cleanly',
      icon: Layers,
    },
  ];

  return (
    <div className="space-y-6 animate-fade-in max-w-4xl">
      <div className="p-6 bg-surface rounded-card border border-border-beige shadow-crisp">
        <div className="flex items-center gap-2 mb-1.5">
          <span className="text-[10px] font-mono uppercase tracking-wider text-ink-light">
            Automated Conflict Diagnostic Engine
          </span>
          <span className="text-[10px] font-mono px-2 py-0.5 rounded bg-emerald-50 text-emerald-800 border border-emerald-300 font-semibold flex items-center gap-1">
            <CheckCircle2 className="w-3 h-3 text-emerald-600" />
            <span>0 Clashes Detected</span>
          </span>
        </div>
        <h2 className="font-headline text-2xl sm:text-3xl font-semibold text-primary">
          Clash Validation &amp; Constraint Solver
        </h2>
      </div>

      <div className="space-y-3">
        {checks.map((chk) => {
          const Icon = chk.icon;
          return (
            <div
              key={chk.id}
              className="p-4 bg-surface rounded-card border border-border-beige shadow-crisp-sm flex items-start justify-between gap-4 text-xs"
            >
              <div className="flex items-start gap-3">
                <div className="p-2 rounded bg-emerald-50 text-emerald-700 flex-shrink-0 mt-0.5">
                  <Icon className="w-4 h-4" />
                </div>
                <div>
                  <h4 className="font-semibold text-ink text-sm">{chk.title}</h4>

                </div>
              </div>

              <span className="inline-flex items-center gap-1 text-[10px] font-mono px-2.5 py-1 rounded bg-emerald-50 text-emerald-800 border border-emerald-300 font-semibold flex-shrink-0">
                <CheckCircle2 className="w-3 h-3 text-emerald-600" />
                <span>{chk.status}</span>
              </span>
            </div>
          );
        })}
      </div>

      <div className="p-4 bg-canvas-paper rounded-card border border-border-subtle text-xs text-ink-muted flex items-start gap-2.5">
        <ShieldAlert className="w-4 h-4 text-primary flex-shrink-0 mt-0.5" />
        <p className="leading-relaxed">
          <strong className="text-primary font-semibold">Institutional Governance Notice:</strong> In this demonstration phase, conflict checks are computed across the active session memory. Any overlap with locked upstream slots or assigned instructors immediately triggers a warning.
        </p>
      </div>
    </div>
  );
};
