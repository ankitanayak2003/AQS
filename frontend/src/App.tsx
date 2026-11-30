import { useEffect, useState, lazy, Suspense } from 'react';
import { LoginPage } from './pages/LoginPage';
import { WorkflowProvider } from './context/WorkflowContext';
import { AuthProvider, useAuth } from './context/AuthContext';
import { resolveAuthorizedView } from './utils/authMapping';

// Code-split dashboard pages to eliminate unnecessary bundle bloat and speed up initial app load
const StudentDashboard = lazy(() => import('./pages/StudentDashboard').then((m) => ({ default: m.StudentDashboard })));
const FacultyDashboard = lazy(() => import('./pages/FacultyDashboard').then((m) => ({ default: m.FacultyDashboard })));
const PrincipalDashboard = lazy(() => import('./pages/PrincipalDashboard').then((m) => ({ default: m.PrincipalDashboard })));
const DeanDashboard = lazy(() => import('./pages/DeanDashboard').then((m) => ({ default: m.DeanDashboard })));
const HODDashboard = lazy(() => import('./pages/HODDashboard').then((m) => ({ default: m.HODDashboard })));
const BasicScienceDashboard = lazy(() => import('./pages/BasicScienceDashboard').then((m) => ({ default: m.BasicScienceDashboard })));
const DepartmentCoordinatorDashboard = lazy(() =>
  import('./pages/DepartmentCoordinatorDashboard').then((m) => ({ default: m.DepartmentCoordinatorDashboard }))
);

const DashboardLoadingFallback = () => (
  <div className="min-h-screen flex items-center justify-center bg-canvas text-ink">
    <div className="flex flex-col items-center gap-3">
      <div className="w-8 h-8 border-2 border-indigo-600 border-t-transparent rounded-full animate-spin" />
      <div className="text-sm font-medium text-ink-muted">
        Loading portal workspace...
      </div>
    </div>
  </div>
);

function AppContent() {
  const { currentUser, isAuthenticated, isAuthLoading, logout } = useAuth();
  const [allowPublicStudentSchedule, setAllowPublicStudentSchedule] = useState(false);
  const [pathname, setPathname] = useState(() =>
    typeof window !== 'undefined' ? window.location.pathname : '/'
  );

  useEffect(() => {
    const onPopState = () => {
      setPathname(window.location.pathname);
    };
    window.addEventListener('popstate', onPopState);
    return () => window.removeEventListener('popstate', onPopState);
  }, []);

  const currentView = resolveAuthorizedView(pathname, currentUser, allowPublicStudentSchedule);

  const handleLoginSuccess = () => {
    setAllowPublicStudentSchedule(false);
  };

  const handleLogout = async () => {
    setAllowPublicStudentSchedule(false);
    await logout();
    if (typeof window !== 'undefined' && window.location.pathname !== '/') {
      window.history.replaceState(null, '', '/');
      setPathname('/');
    }
  };

  if (isAuthLoading) {
    return (
      <div className="min-h-screen flex items-center justify-center bg-canvas text-ink">
        <div className="text-sm font-medium text-ink-muted">
          Verifying AQS session...
        </div>
      </div>
    );
  }

  if (currentView === 'student-dashboard') {
    return <StudentDashboard onLogout={handleLogout} />;
  }

  if (!isAuthenticated || !currentUser) {
    return (
      <LoginPage
        onLoginSuccess={handleLoginSuccess}
        onNavigateToClassSchedule={() => setAllowPublicStudentSchedule(true)}
      />
    );
  }

  if (currentView === 'faculty-dashboard') {
    return <FacultyDashboard onLogout={handleLogout} />;
  }

  if (currentView === 'principal-dashboard') {
    return <PrincipalDashboard onLogout={handleLogout} />;
  }

  if (currentView === 'dean-dashboard') {
    return <DeanDashboard onLogout={handleLogout} />;
  }

  if (currentView === 'hod-dashboard') {
    return <HODDashboard onLogout={handleLogout} />;
  }

  if (currentView === 'basic-science-dashboard') {
    return <BasicScienceDashboard onLogout={handleLogout} />;
  }

  if (currentView === 'dept-coordinator-dashboard') {
    return <DepartmentCoordinatorDashboard onLogout={handleLogout} />;
  }

  return (
    <LoginPage
      onLoginSuccess={handleLoginSuccess}
      onNavigateToClassSchedule={() => setAllowPublicStudentSchedule(true)}
    />
  );
}

export default function App() {
  return (
    <AuthProvider>
      <WorkflowProvider>
        <Suspense fallback={<DashboardLoadingFallback />}>
          <AppContent />
        </Suspense>
      </WorkflowProvider>
    </AuthProvider>
  );
}
