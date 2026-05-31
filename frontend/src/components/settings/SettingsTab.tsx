import MemorySettings from './MemorySettings';
import SessionPage from '../session/SessionPage';

// The SETTINGS tab: 0G memory (recall + forget) on top, the GitHub repo
// connector below. Both are real (no key-config / BYO-provider UI here). One
// scroll container so the two panels read as a single settings surface.
export default function SettingsTab() {
  return (
    <div className="h-full overflow-y-auto">
      <MemorySettings />
      <div className="mx-6 border-t-2 border-white/10" />
      <SessionPage />
    </div>
  );
}
