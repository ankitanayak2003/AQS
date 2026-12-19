import React from 'react';
import { DeanTab } from './DeanSidebar';
import { GlobalTopHeader } from '../common/GlobalTopHeader';

interface DeanHeaderProps {
  activeTab: DeanTab;
  onOpenMobileSidebar?: () => void;
  onSelectTab?: (tab: DeanTab) => void;
}

export const DeanHeader: React.FC<DeanHeaderProps> = ({
  activeTab,
  onOpenMobileSidebar,
}) => {
  const getTabTitle = (tab: DeanTab) => {
    if (tab === 'final-verification') {
      return 'Final Timetable Verification';
    }
    return 'Institutional Classrooms & Laboratories';
  };

  return (
    <GlobalTopHeader
      breadcrumbCategory="Office of Academic Affairs"
      breadcrumbModule="Dean Module"
      pageTitle={getTabTitle(activeTab)}
      userName="Dr. Sudarshan Rao"
      academicYear="AY 2026–27"
      onToggleMobileNav={onOpenMobileSidebar}
    />
  );
};
