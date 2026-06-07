import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import Dashboard from './components/layout/Dashboard';
import AuthGuard from './components/auth/AuthGuard';
import MemoryLockGuard from './components/auth/MemoryLockGuard';

const queryClient = new QueryClient({
  defaultOptions: {
    queries: {
      retry: 2,
      refetchOnWindowFocus: false,
    },
  },
});

function AppContent() {
  // [buddies-reachy demo patch 1] Onboarding bypass — boot straight into the
  // Dashboard. Original gated on useOnboarding().completed and rendered
  // <OnboardingFlow/> until done.
  // MemoryLockGuard sits INSIDE the QueryClientProvider but outside
  // AuthGuard so it can invalidate queries after unlock and so it
  // overlays the dashboard during a lock event.
  return (
    <AuthGuard>
      <Dashboard />
      <MemoryLockGuard />
    </AuthGuard>
  );
}

export default function App() {
  return (
    <QueryClientProvider client={queryClient}>
      <AppContent />
    </QueryClientProvider>
  );
}
