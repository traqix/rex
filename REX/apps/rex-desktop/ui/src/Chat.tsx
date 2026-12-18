import { useState, useRef, useEffect } from 'react';
import { invoke } from '@tauri-apps/api/core';

interface SessionInfo {
  id: string;
  label: string;
}

interface TurnEvent {
  kind: string;
  text?: string;
  agent?: string;
}

interface ChatProps {
  activeSession: string | null;
  sessions: SessionInfo[];
  onNewSession: (id?: string) => void;
  onSelectSession: (id: string) => void;
  roster: { name: string; role: string; instruction: string }[];
  selectedAgents: Set<string>;
  onSelectedAgentsChange: (value: Set<string>) => void;
}

export default function Chat({ activeSession, sessions, onNewSession, onSelectSession, roster, selectedAgents, onSelectedAgentsChange }: ChatProps) {
  const [messages, setMessages] = useState<{ role: string; text: string }[]>([]);
  const [input, setInput] = useState('');
  const [running, setRunning] = useState(false);
  const [eventLog, setEventLog] = useState<string[]>([]);
  const bottomRef = useRef<HTMLDivElement>(null);

  useEffect(() => {
    if (bottomRef.current) {
      bottomRef.current.scrollIntoView({ behavior: 'smooth' });
    }
  }, [messages, eventLog]);

  const handleSend = async () => {
    if (!input.trim() || running) return;
    const userText = input.trim();
    setInput('');
    setMessages((prev) => [...prev, { role: 'user', text: userText }]);
    setRunning(true);
    setEventLog([]);

    try {
      const result = await invoke<string>('run_turn', { query: userText });
      setMessages((prev) => [...prev, { role: 'assistant', text: result }]);
    } catch (e) {
      setMessages((prev) => [...prev, { role: 'assistant', text: `Erro: ${e}` }]);
    } finally {
      setRunning(false);
    }
  };

  const handleRunTeam = async () => {
    if (!input.trim() || running) return;
    const userText = input.trim();
    setInput('');
    setMessages((prev) => [...prev, { role: 'user', text: userText }]);
    setRunning(true);
    setEventLog([]);

    try {
      const result = await invoke<string>('run_team', {
        task: userText,
        maxRounds: 3,
      });
      setMessages((prev) => [...prev, { role: 'assistant', text: result }]);
    } catch (e) {
      setMessages((prev) => [...prev, { role: 'assistant', text: `Erro: ${e}` }]);
    } finally {
      setRunning(false);
    }
  };

  const handleKey = (e: React.KeyboardEvent) => {
    if (e.key === 'Enter' && !e.shiftKey) {
      e.preventDefault();
      handleSend();
    }
  };

  return (
    <div className="chat-layout">
      <aside className="chat-sidebar">
        <div className="sidebar-section">
          <h3 className="sidebar-title">Sessões</h3>
          {sessions.length === 0 && (
            <p className="sidebar-empty">Nenhuma sessão</p>
          )}
          {sessions.map((s) => (
            <button
              key={s.id}
              className={`session-btn ${activeSession === s.id ? 'session-active' : ''}`}
              onClick={() => onSelectSession(s.id)}
            >
              {s.label || s.id.slice(0, 8)}
            </button>
          ))}
          <button className="btn btn-sm btn-primary" onClick={() => onNewSession()}>
            + Nova
          </button>
        </div>

        <div className="sidebar-section">
          <h3 className="sidebar-title">Ações</h3>
          <button
            className="btn btn-sm btn-secondary"
            onClick={handleRunTeam}
            disabled={running || !input.trim()}
          >
            ▶ Equipe
          </button>
        </div>
      </aside>

      <div className="chat-main">
        <div className="messages">
          {messages.length === 0 && (
            <p className="messages-empty">
              Comece uma conversa ou selecione uma sessão.
            </p>
          )}
          {messages.map((m, i) => (
            <div key={i} className={`msg msg-${m.role}`}>
              <span className="msg-role">{m.role === 'user' ? 'Você' : 'REX'}</span>
              <pre className="msg-text">{m.text}</pre>
            </div>
          ))}
          {running && (
            <div className="msg msg-assistant">
              <span className="msg-role">REX</span>
              <span className="msg-thinking">pensando...</span>
            </div>
          )}
          <div ref={bottomRef} />
        </div>

        <div className="chat-input-area">
          <textarea
            className="chat-input"
            value={input}
            onChange={(e) => setInput(e.target.value)}
            onKeyDown={handleKey}
            placeholder="Digite seu prompt..."
            rows={2}
            disabled={running}
          />
          <button
            className="btn btn-primary"
            onClick={handleSend}
            disabled={running || !input.trim()}
          >
            Enviar
          </button>
        </div>
      </div>
    </div>
  );
}
