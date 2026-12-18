import { useState } from 'react';

interface RoleInfo {
  name: string;
  role: string;
  instruction: string;
}

interface AgentsProps {
  roster: RoleInfo[];
  selectedAgents: Set<string>;
  onSelectedAgentsChange: (value: Set<string>) => void;
}

export default function Agents({ roster, selectedAgents, onSelectedAgentsChange }: AgentsProps) {
  const toggle = (name: string) => {
    onSelectedAgentsChange(
      (prev) => {
        const next = new Set(prev);
        if (next.has(name)) next.delete(name);
        else next.add(name);
        return next;
      }
    );
  };

  return (
    <div className="agents-layout">
      <h2 className="agents-title">Seletor de Agentes</h2>
      <p className="agents-hint">
        Selecione os papéis para a equipe. Vazio = equipe padrão.
      </p>
      {roster.length === 0 && (
        <p className="agents-empty">Nenhum agente disponível.</p>
      )}
      <div className="agents-grid">
        {roster.map((r) => (
          <label key={r.name} className={`agent-card ${selectedAgents.has(r.name) ? 'agent-selected' : ''}`}>
            <input
              type="checkbox"
              checked={selectedAgents.has(r.name)}
              onChange={() => toggle(r.name)}
            />
            <span className="agent-name">{r.name}</span>
            <span className="agent-role">{r.role}</span>
            <span className="agent-instruction">{r.instruction}</span>
          </label>
        ))}
      </div>
      <div className="agents-count">
        {selectedAgents.size} de {roster.length} selecionado(s)
      </div>
    </div>
  );
}
