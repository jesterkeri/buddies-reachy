import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import Dashboard from './components/layout/Dashboard';
import AuthGuard from './components/auth/AuthGuard';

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
  return <AuthGuard><Dashboard /></AuthGuard>;
}

export default function App() {
  return (
    <QueryClientProvider client={queryClient}>
      <AppContent />
    </QueryClientProvider>
  );
}
