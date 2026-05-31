import MemorySettings from './MemorySettings';
import SessionPage from '../session/SessionPage';

// The SETTINGS tab: 0G memory (recall + forget) and the GitHub repo connector,
// side by side on wide screens (stacks on narrow). Both are real — no key-config
// / BYO-provider UI here.
export default function SettingsTab() {
  return (
    <div className="h-full overflow-y-auto p-6">
      <div className="grid grid-cols-1 xl:grid-cols-2 gap-6 items-start">
        <MemorySettings />
        <SessionPage />
      </div>
    </div>
  );
}
