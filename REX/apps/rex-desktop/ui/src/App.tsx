import { useState, useEffect, useCallback } from 'react';
import Chat from './Chat';
import Agents from './Agents';
import { invoke } from '@tauri-apps/api/core';

type Tab = 'chat' | 'agents';

interface AppInfo {
  version: string;
  workspace: string;
  model: string;
  web_enabled: boolean;
  turn_ceiling: number | null;
}

interface SessionInfo {
  id: string;
  label: string;
}

interface RoleInfo {
  name: string;
  role: string;
  instruction: string;
}

export default function App() {
  const [tab, setTab] = useState<Tab>('chat');
  const [info, setInfo] = useState<AppInfo | null>(null);
  const [sessions, setSessions] = useState<SessionInfo[]>([]);
  const [roster, setRoster] = useState<RoleInfo[]>([]);
  const [activeSession, setActiveSession] = useState<string | null>(null);
  const [selectedAgents, setSelectedAgents] = useState<Set<string>>(new Set());

  useEffect(() => {
    loadInfo();
    loadSessions();
    loadRoster();
  }, []);

  const loadInfo = async () => {
    try {
      const data = await invoke<AppInfo>('info');
      setInfo(data);
    } catch {
      /* offline */
    }
  };

  const loadSessions = async () => {
    try {
      const data = await invoke<SessionInfo[]>('sessions');
      setSessions(data);
    } catch {
      /* offline */
    }
  };

  const loadRoster = async () => {
    try {
      const data = await invoke<RoleInfo[]>('roster');
      setRoster(data);
    } catch {
      /* offline */
    }
  };

  const handleNewSession = async (id?: string) => {
    try {
      const sid = await invoke<string | null>('new_session', { id });
      if (sid) setActiveSession(sid);
      loadSessions();
    } catch {
      /* ignore */
    }
  };

  return (
    <div className="app">
      <header className="app-header">
        <h1 className="app-title">REX</h1>
        {info && (
          <span className="app-subtitle">
            {info.model} · {info.workspace}
          </span>
        )}
      </header>

      <nav className="tab-nav">
        <button
          className={`tab-btn ${tab === 'chat' ? 'tab-active' : ''}`}
          onClick={() => setTab('chat')}
        >
          Chat
        </button>
        <button
          className={`tab-btn ${tab === 'agents' ? 'tab-active' : ''}`}
          onClick={() => setTab('agents')}
        >
          Agentes
        </button>
      </nav>

      <main className={`tab-content ${tab === 'chat' ? 'active' : ''}`}>
        {tab === 'chat' && (
          <Chat
            activeSession={activeSession}
            sessions={sessions}
            onNewSession={handleNewSession}
            onSelectSession={setActiveSession}
            roster={roster}
            selectedAgents={selectedAgents}
            onSelectedAgentsChange={setSelectedAgents}
          />
        )}
      </main>

      <aside className={`tab-content ${tab === 'agents' ? 'active' : ''}`}>
        {tab === 'agents' && (
          <Agents
            roster={roster}
            selectedAgents={selectedAgents}
            onSelectedAgentsChange={setSelectedAgents}
          />
        )}
      </aside>
    </div>
  );
}
