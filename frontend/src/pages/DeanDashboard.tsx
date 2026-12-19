import React, { useState } from 'react';
import { DeanTab } from '../components/dean/DeanSidebar';
import { DeanHeader } from '../components/dean/DeanHeader';
import { InstitutionalClassroomsAndLabs } from '../components/dean/InstitutionalClassroomsAndLabs';
import { FinalTimetableVerification } from '../components/dean/FinalTimetableVerification';
import { RetractableNavBar, NavItem } from '../components/common/RetractableNavBar';

const DEAN_NAV_ITEMS: NavItem[] = [
  { id: 'classrooms-labs', label: 'Institutional Classrooms & Laboratories' },
  { id: 'final-verification', label: 'Final Timetable Verification' },
];

interface DeanDashboardProps {
  onLogout: () => void;
}

export const DeanDashboard: React.FC<DeanDashboardProps> = ({ onLogout }) => {
  const [activeTab, setActiveTab] = useState<DeanTab>('classrooms-labs');
  const [isMobileNavOpen, setIsMobileNavOpen] = useState(false);

  return (
    <div className="min-h-screen flex flex-col bg-canvas text-ink pt-14">
      <DeanHeader
        activeTab={activeTab}
        onOpenMobileSidebar={() => setIsMobileNavOpen((prev) => !prev)}
        onSelectTab={setActiveTab}
      />

      <RetractableNavBar
        items={DEAN_NAV_ITEMS}
        activeTab={activeTab}
        onSelectTab={(id) => setActiveTab(id as DeanTab)}
        onLogout={onLogout}
        isOpenControlled={isMobileNavOpen}
        onToggleControlled={() => setIsMobileNavOpen((prev) => !prev)}
      />

      <main className="flex-1 p-3.5 sm:p-5 lg:p-5 max-w-7xl w-full mx-auto space-y-4">
        {activeTab === 'final-verification' ? (
          <FinalTimetableVerification />
        ) : (
          <InstitutionalClassroomsAndLabs />
        )}
      </main>
    </div>
  );
};
