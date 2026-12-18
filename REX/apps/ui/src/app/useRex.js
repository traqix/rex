import { useCallback, useEffect, useMemo, useRef, useState } from "react";

import { createBridge } from "./bridge.js";
import { describeEvent } from "./events.js";

/// Estado da janela inteira: sessoes, thread viva, equipe, diagnostico.
///
/// A regra que organiza tudo: **a thread e' uma lista unica de turnos**. Um turno
/// aberto (em execucao agora) e' o mesmo objeto que um turno lido do `.jsonl`
/// (`Turn` do Rust), so que com `stop: null` enquanto roda. Assim o componente que
/// desenha a thread nao tem dois caminhos — historico e ao vivo sao a mesma coisa,
/// e nada e' "limpo" entre turnos.
///
/// Fontes de verdade, em ordem: o `.jsonl` do Rust (persistido) e o stream de
/// eventos (em voo). Ao fim do turno a thread e' recarregada de `session_transcript`,
/// porque o Rust ja gravou — a tela nao pode divergir do que esta no disco.

/// Um turno ao vivo comeca assim: identico a `Turn` do Rust, sem `stop`.
let liveSeq = 0;
function liveTurn(query) {
  return {
    // `n` = numero do turno na sessao; reservado na hora de enviar (ver `send`).
    n: 0,
    query,
    answer: "",
    tools: [],
    stop: null,
    rounds: 0,
    tokens: 0,
    // --- so no turno vivo ------------------------------------------------
    live: true,
    // `n` nao e' conhecido ate o Rust gravar: o react precisa de uma key estavel.
    key: `live-${++liveSeq}`,
    events: [],
    metrics: null,
  };
}

/// Aplica um evento normalizado ao turno vivo (muta uma copia imutavel).
///
/// O turno vivo guarda `events` (a linha do tempo crua, que a thread agrupa) e
/// tambem `tools` no mesmo formato do Rust — para o turno ao vivo e o persistido
/// desenharem igual quando o turno fecha.
function applyEvent(turn, ev) {
  const next = { ...turn, events: [...turn.events, ev] };
  switch (ev.kind) {
    case "round_started":
      next.rounds = Math.max(next.rounds, ev.round || 0);
      break;
    case "tool_called":
      break;
    case "tool_done":
      next.tools = [
        ...turn.tools,
        {
          round: ev.round || next.rounds || 1,
          name: ev.tool || "",
          target: null,
          chars: ev.chars || 0,
          blocked: !!ev.blocked,
          action: !!ev.action,
        },
      ];
      break;
    case "stopped":
      next.stop = ev.stop || "completed";
      break;
    default:
      break;
  }
  return next;
}

export function useRex(bridgeArg) {
  // A ponte e criada UMA vez por montagem. Sem isto, `createBridge()` devolvia um
  // objeto novo a cada render e os efeitos que dependem de `[bridge]` (boot e
  // assinatura do stream) re-executavam para sempre.
  const [bridge] = useState(() => bridgeArg ?? createBridge());
  const [ready, setReady] = useState(false);
  const [info, setInfo] = useState(null);
  const [indexStatus, setIndexStatus] = useState(null);
  const [doctor, setDoctor] = useState(null);
  const [sessions, setSessions] = useState([]);
  const [sessionId, setSessionId] = useState(null);
  const [roster, setRoster] = useState([]);
  const [agents, setAgents] = useState([]);
  const [turns, setTurns] = useState([]);
  const [running, setRunning] = useState(false);
  const [approval, setApproval] = useState(null);
  const [error, setError] = useState(null);
  const [loadingThread, setLoadingThread] = useState(false);
  const [lastMetrics, setLastMetrics] = useState(null);
  const [teamReport, setTeamReport] = useState(null);

  // O stream chega por callback registrado uma vez: sem ref, o callback leria
  // estado velho (closures do primeiro render).
  const stateRef = useRef({ runningId: null, sessionId: null });
  stateRef.current.sessionId = sessionId;

  /// Recarrega a thread do disco. E' a unica fonte de verdade do historico.
  const loadTranscript = useCallback(
    async (id) => {
      setLoadingThread(true);
      try {
        const tr = await bridge.transcript(id ?? null);
        if (!tr) {
          setTurns([]);
          return;
        }
        // Turno aberto no disco (`stop: null`) = a janela fechou no meio: entra
        // como esta, com o aviso de aberto, em vez de fingir que terminou.
        setTurns((tr.turns || []).map((t, i) => ({ ...t, key: `${tr.id}-${t.n}-${i}` })));
        setSessionId(tr.id);
      } catch (e) {
        setError(String(e));
      } finally {
        setLoadingThread(false);
      }
    },
    [bridge]
  );

  const refreshSessions = useCallback(async () => {
    try {
      setSessions(await bridge.sessions());
    } catch (e) {
      setError(String(e));
    }
  }, [bridge]);

  const refreshDoctor = useCallback(async () => {
    try {
      setDoctor(await bridge.doctor());
    } catch (e) {
      setError(String(e));
    }
  }, [bridge]);

  // --- boot -----------------------------------------------------------------
  useEffect(() => {
    let alive = true;
    (async () => {
      const [i, st, doc, sess, cur, roles] = await Promise.all([
        bridge.info().catch(() => null),
        bridge.indexStatus().catch(() => null),
        bridge.doctor().catch(() => null),
        bridge.sessions().catch(() => []),
        bridge.sessionId().catch(() => null),
        bridge.roster().catch(() => []),
      ]);
      if (!alive) return;
      setInfo(i);
      setIndexStatus(st);
      setDoctor(doc);
      setSessions(sess || []);
      setRoster(roles || []);
      // O seletor de papeis comeca com todos marcados (o de `main.js`: a equipe
      // padrao nao pede escolha).
      setAgents((roles || []).map((r) => r.name));
      if (cur) {
        setSessionId(cur);
        await loadTranscript(cur);
      }
      setReady(true);
    })();
    return () => {
      alive = false;
    };
  }, [bridge, loadTranscript]);

  // --- stream de eventos ----------------------------------------------------
  useEffect(() => {
    const off = bridge.onEvent((raw) => {
      const ev = describeEvent(raw);
      if (ev.kind === "approval_requested" && ev.approval) {
        setApproval(ev.approval);
      }
      setTurns((prev) =>
        prev.map((t) => (t.live ? applyEvent(t, ev) : t))
      );
    });
    return off;
  }, [bridge]);

  // --- acoes ----------------------------------------------------------------

  /// Envia um turno. O turno vivo entra na thread ANTES da chamada: a pessoa ve
  /// o proprio pedido e o progresso, nao uma tela que apaga e reescreve.
  const send = useCallback(
    async (query) => {
      const text = query.trim();
      if (!text || running) return;
      setError(null);
      setApproval(null);
      setTeamReport(null);
      setRunning(true);
      const turn = liveTurn(text);
      setTurns((prev) => [...prev, turn]);
      try {
        const report = await bridge.runTurn(text);
        setLastMetrics(report.metrics || null);
        setTurns((prev) =>
          prev.map((t) => (t.live ? { ...t, metrics: report.metrics || null } : t))
        );
      } catch (e) {
        setError(String(e));
      } finally {
        setRunning(false);
        // O Rust gravou o turno: o disco agora e' a verdade. Recarregar troca o
        // turno vivo pelo persistido, com o `n` e os tokens que o Rust calculou.
        try {
          await loadTranscript(stateRef.current.sessionId);
          await refreshSessions();
          await refreshDoctor();
        } catch (e) {
          setError(String(e));
        }
      }
    },
    [bridge, loadTranscript, refreshDoctor, refreshSessions, running]
  );

  const sendTeam = useCallback(
    async (task, maxRounds) => {
      const text = task.trim();
      if (!text || running) return;
      if (agents.length === 0) {
        setError("app.composer.noRoles");
        return;
      }
      setError(null);
      setApproval(null);
      setRunning(true);
      const turn = { ...liveTurn(text), team: true, roster: agents.slice() };
      setTurns((prev) => [...prev, turn]);
      try {
        const report = await bridge.runTeam(text, maxRounds || 0, agents);
        setTeamReport(report);
      } catch (e) {
        setError(String(e));
      } finally {
        setRunning(false);
        try {
          await loadTranscript(stateRef.current.sessionId);
          await refreshSessions();
        } catch (e) {
          setError(String(e));
        }
      }
    },
    [agents, bridge, loadTranscript, refreshSessions, running]
  );

  const cancel = useCallback(async () => {
    try {
      await bridge.cancelTurn();
    } catch (e) {
      setError(String(e));
    }
  }, [bridge]);

  const answerApproval = useCallback(
    async (allow) => {
      const id = approval?.id;
      setApproval(null);
      if (!id) return;
      try {
        await bridge.respondApproval(id, allow);
      } catch (e) {
        setError(String(e));
      }
    },
    [approval, bridge]
  );

  const openSession = useCallback(
    async (id) => {
      if (running || !id || id === sessionId) return;
      setError(null);
      setTeamReport(null);
      try {
        await bridge.newSession(id);
        setSessionId(id);
        await loadTranscript(id);
      } catch (e) {
        setError(String(e));
      }
    },
    [bridge, loadTranscript, running, sessionId]
  );

  const newSession = useCallback(async () => {
    if (running) return;
    setError(null);
    setTeamReport(null);
    try {
      const id = await bridge.newSession(null);
      setSessionId(id ?? null);
      setTurns([]);
      await refreshSessions();
    } catch (e) {
      setError(String(e));
    }
  }, [bridge, refreshSessions, running]);

  const toggleAgent = useCallback((name) => {
    setAgents((prev) =>
      prev.includes(name) ? prev.filter((n) => n !== name) : [...prev, name]
    );
  }, []);

  const currentSession = useMemo(
    () => sessions.find((s) => s.id === sessionId) || null,
    [sessionId, sessions]
  );

  return {
    demo: !!bridge.demo,
    ready,
    info,
    indexStatus,
    doctor,
    sessions,
    sessionId,
    currentSession,
    roster,
    agents,
    turns,
    running,
    approval,
    error,
    loadingThread,
    lastMetrics,
    teamReport,
    // acoes
    send,
    sendTeam,
    cancel,
    answerApproval,
    openSession,
    newSession,
    toggleAgent,
    refreshDoctor,
    refreshSessions,
    dismissError: () => setError(null),
    clearTeamReport: () => setTeamReport(null),
  };
}
