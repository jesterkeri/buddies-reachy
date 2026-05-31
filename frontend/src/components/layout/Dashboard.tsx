import { useState } from 'react';
import type { TabId } from '../../types';
import { useAutonomousPoller } from '../../api/hooks';
import TopNav from './TopNav';
import Sidebar from './Sidebar';
import ChatRoom from '../chat/ChatRoom';
import PixelOffice from '../office/PixelOffice';
import TaskBoard from '../tasks/TaskBoard';
import ActivityFeed from '../activity/ActivityFeed';
import SessionPage from '../session/SessionPage';
import SettingsPage from '../settings/SettingsPage';
import MemorySettings from '../settings/MemorySettings';
import WarRoomTimeline from '../warroom/WarRoomTimeline';
import ReceiptTrail from '../receipts/ReceiptTrail';

export default function Dashboard() {
  const [activeTab, setActiveTab] = useState<TabId>('chat');
  const [pendingMention, setPendingMention] = useState<string | null>(null);
  const [pendingPrompt, setPendingPrompt] = useState<string | null>(null);

  // Single polling owner for autonomous messages — feeds INTEL, chat, and war room
  useAutonomousPoller();

  const handleAgentClick = (name: string) => {
    // Clear any unconsumed chip prompt so the two prefill effects don't race.
    setPendingPrompt(null);
    setPendingMention(name);
    setActiveTab('chat');
  };

  // Sidebar action chips prefill a real command into the chat (then user sends).
  const handleChipPrompt = (prompt: string) => {
    setPendingMention(null);
    setPendingPrompt(prompt);
    setActiveTab('chat');
  };

  return (
    <div className="h-screen flex flex-col overflow-hidden">
      <TopNav activeTab={activeTab} onTabChange={setActiveTab} />

      <div className="flex-1 flex overflow-hidden p-3 gap-3">
        <Sidebar onChipPrompt={handleChipPrompt} />

        <main className="flex-1 overflow-hidden flex gap-3">
          <div className="flex-1 min-w-0 flex flex-col overflow-hidden">
            {activeTab === 'chat' && <ChatRoom pendingMention={pendingMention} onMentionConsumed={() => setPendingMention(null)} pendingPrompt={pendingPrompt} onPromptConsumed={() => setPendingPrompt(null)} />}
            {activeTab === 'office' && <PixelOffice onAgentClick={handleAgentClick} />}
            {activeTab === 'tasks' && <TaskBoard />}
            {activeTab === 'activity' && <ActivityFeed />}
            {activeTab === 'session' && <SessionPage />}
            {activeTab === 'connect' && <SettingsPage />}
            {activeTab === 'receipts' && <ReceiptTrail />}
            {activeTab === 'settings' && <MemorySettings />}
          </div>

          {activeTab === 'chat' && (
            <aside className="w-80 shrink-0 flex flex-col overflow-hidden">
              <WarRoomTimeline />
            </aside>
          )}
        </main>
      </div>
    </div>
  );
}
