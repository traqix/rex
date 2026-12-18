//! Mesa de aprovacao (F7.12, ADR-025): a implementacao de producao da porta `Approver`.
//!
//! O turno roda numa thread; quem decide e a **janela**, em outra. O `approve` do turno
//! publica o pedido, avisa a casca (evento) e **bloqueia** na condvar ate alguem
//! responder ou o prazo estourar. Estourou = `Deny`: o padrao e nao fazer.
//!
//! Sem janela (CLI, testes), ninguem responde: o turno espera o prazo e nega. Para nao
//! pagar esse prazo em teste, `with_timeout(Duration::ZERO)` nega na hora.

use std::collections::BTreeMap;
use std::sync::atomic::{AtomicU64, Ordering};
use std::sync::{Arc, Condvar, Mutex};
use std::time::{Duration, Instant};

use rex_core::{ApprovalDecision, ApprovalRequest, Approver};

/// Prazo padrao de espera pela resposta da janela.
/// Passou disso: nega (a acao nao acontece, o turno continua e explica ao modelo).
pub const APPROVAL_TIMEOUT: Duration = Duration::from_secs(300);

/// Quem avisa a casca que existe um pedido esperando (`TurnEvent::ApprovalRequested`).
type Notify = Arc<dyn Fn(&ApprovalRequest) + Send + Sync>;

struct Slot {
    decision: Mutex<Option<ApprovalDecision>>,
    ready: Condvar,
}

#[derive(Clone)]
pub struct ApprovalDesk {
    inner: Arc<Inner>,
}

struct Inner {
    pending: Mutex<BTreeMap<String, Arc<Slot>>>,
    notify: Mutex<Option<Notify>>,
    timeout: Mutex<Duration>,
    seq: AtomicU64,
}

impl Default for ApprovalDesk {
    fn default() -> Self {
        Self::new()
    }
}

impl ApprovalDesk {
    pub fn new() -> Self {
        Self {
            inner: Arc::new(Inner {
                pending: Mutex::new(BTreeMap::new()),
                notify: Mutex::new(None),
                timeout: Mutex::new(APPROVAL_TIMEOUT),
                seq: AtomicU64::new(0),
            }),
        }
    }

    /// Prazo de espera (0 = nega na hora, usado em teste e na CLI sem janela).
    pub fn with_timeout(self, timeout: Duration) -> Self {
        self.set_timeout(timeout);
        self
    }

    /// Mesma coisa, para uma mesa ja compartilhada (servico/CLI ajustam o prazo em uso).
    pub fn set_timeout(&self, timeout: Duration) {
        if let Ok(mut g) = self.inner.timeout.lock() {
            *g = timeout;
        }
    }

    /// Liga o aviso a casca. Chamado a cada turno (o evento vai para o sink daquele turno).
    pub fn set_notify(&self, notify: Notify) {
        if let Ok(mut g) = self.inner.notify.lock() {
            *g = Some(notify);
        }
    }

    /// Quantos pedidos estao esperando resposta agora (a janela mostra isso).
    pub fn pending_count(&self) -> usize {
        self.inner.pending.lock().map(|g| g.len()).unwrap_or(0)
    }

    /// Resposta da janela: `true` libera, `false` nega. Devolve `false` se o pedido
    /// ja nao existe (prazo estourado ou turno cancelado) — a UI pode ignorar.
    pub fn respond(&self, id: &str, allow: bool) -> bool {
        let slot = match self.inner.pending.lock() {
            Ok(g) => g.get(id).cloned(),
            Err(_) => None,
        };
        let Some(slot) = slot else { return false };
        if let Ok(mut d) = slot.decision.lock() {
            *d = Some(if allow {
                ApprovalDecision::Allow
            } else {
                ApprovalDecision::Deny
            });
        }
        slot.ready.notify_all();
        true
    }

    /// Nega todos os pedidos pendentes. Usado quando o turno e cancelado: ninguem
    /// vai responder, e o turno precisa soltar a thread em vez de esperar o prazo.
    pub fn deny_all(&self) -> usize {
        let ids: Vec<String> = match self.inner.pending.lock() {
            Ok(g) => g.keys().cloned().collect(),
            Err(_) => Vec::new(),
        };
        let mut n = 0;
        for id in ids {
            if self.respond(&id, false) {
                n += 1;
            }
        }
        n
    }

    /// Numera um pedido para um aprovador externo (usado em teste/dublê).
    pub fn next_id(&self) -> String {
        format!("ap-{}", self.inner.seq.fetch_add(1, Ordering::SeqCst) + 1)
    }
}

impl Approver for ApprovalDesk {
    fn approve(&self, req: &ApprovalRequest) -> ApprovalDecision {
        let timeout = self
            .inner
            .timeout
            .lock()
            .map(|g| *g)
            .unwrap_or(APPROVAL_TIMEOUT);
        if timeout.is_zero() {
            // Sem janela para responder: nao faz.
            return ApprovalDecision::Deny;
        }
        let slot = Arc::new(Slot {
            decision: Mutex::new(None),
            ready: Condvar::new(),
        });
        if let Ok(mut g) = self.inner.pending.lock() {
            g.insert(req.id.clone(), Arc::clone(&slot));
        }
        // Avisa a casca por ultimo: quando o evento chega, o pedido ja esta registrado
        // e a resposta dela (que pode vir de outra thread) encontra o slot.
        if let Ok(g) = self.inner.notify.lock() {
            if let Some(notify) = g.as_ref() {
                notify(req);
            }
        }
        let deadline = Instant::now() + timeout;
        let mut decision = match slot.decision.lock() {
            Ok(d) => d,
            Err(_) => return ApprovalDecision::Deny,
        };
        while decision.is_none() {
            let remaining = deadline.saturating_duration_since(Instant::now());
            if remaining.is_zero() {
                break;
            }
            match slot.ready.wait_timeout(decision, remaining) {
                Ok((d, _)) => decision = d,
                Err(_) => {
                    if let Ok(mut g) = self.inner.pending.lock() {
                        g.remove(&req.id);
                    }
                    return ApprovalDecision::Deny;
                }
            }
        }
        let out = decision.take().unwrap_or(ApprovalDecision::Deny);
        if let Ok(mut g) = self.inner.pending.lock() {
            g.remove(&req.id);
        }
        out
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use std::sync::mpsc;

    fn req(id: &str) -> ApprovalRequest {
        ApprovalRequest {
            id: id.to_string(),
            kind: "command".to_string(),
            summary: "comando destrutivo: rm recursivo".to_string(),
            detail: "rm -rf build".to_string(),
        }
    }

    #[test]
    fn sem_janela_nega_na_hora_no_timeout_zero() {
        let desk = ApprovalDesk::new().with_timeout(Duration::ZERO);
        assert_eq!(desk.approve(&req("ap-1")), ApprovalDecision::Deny);
        assert_eq!(desk.pending_count(), 0);
    }

    #[test]
    fn janela_permite_e_o_pedido_e_liberado() {
        let desk = ApprovalDesk::new().with_timeout(Duration::from_secs(5));
        let seen = Arc::new(Mutex::new(Vec::<String>::new()));
        let bag = Arc::clone(&seen);
        desk.set_notify(Arc::new(move |r| bag.lock().unwrap().push(r.id.clone())));

        let d = desk.clone();
        let handle = std::thread::spawn(move || d.approve(&req("ap-7")));

        // Espera o pedido aparecer antes de responder (a ordem e o que se testa).
        let mut tries = 0;
        while desk.pending_count() == 0 && tries < 200 {
            std::thread::sleep(Duration::from_millis(5));
            tries += 1;
        }
        assert_eq!(desk.pending_count(), 1, "o pedido ficou pendente");
        assert_eq!(
            seen.lock().unwrap().as_slice(),
            ["ap-7"],
            "a casca foi avisada"
        );
        assert!(desk.respond("ap-7", true), "resposta encontrou o pedido");

        assert_eq!(handle.join().unwrap(), ApprovalDecision::Allow);
        assert_eq!(desk.pending_count(), 0, "o pedido saiu da fila");
    }

    #[test]
    fn janela_nega_e_a_acao_nao_acontece() {
        let desk = ApprovalDesk::new().with_timeout(Duration::from_secs(5));
        let d = desk.clone();
        let handle = std::thread::spawn(move || d.approve(&req("ap-8")));
        let mut tries = 0;
        while desk.pending_count() == 0 && tries < 200 {
            std::thread::sleep(Duration::from_millis(5));
            tries += 1;
        }
        desk.respond("ap-8", false);
        assert_eq!(handle.join().unwrap(), ApprovalDecision::Deny);
    }

    #[test]
    fn prazo_estourado_nega_e_limpa_a_fila() {
        let desk = ApprovalDesk::new().with_timeout(Duration::from_millis(60));
        let (tx, rx) = mpsc::channel();
        let d = desk.clone();
        std::thread::spawn(move || {
            let _ = tx.send(d.approve(&req("ap-9")));
        });
        let out = rx
            .recv_timeout(Duration::from_secs(3))
            .expect("respondeu no prazo");
        assert_eq!(out, ApprovalDecision::Deny, "ninguem respondeu = nao faz");
        let mut tries = 0;
        while desk.pending_count() > 0 && tries < 200 {
            std::thread::sleep(Duration::from_millis(5));
            tries += 1;
        }
        assert_eq!(
            desk.pending_count(),
            0,
            "o pedido vencido nao fica pendurado"
        );
    }

    #[test]
    fn resposta_para_pedido_desconhecido_e_ignorada() {
        let desk = ApprovalDesk::new();
        assert!(!desk.respond("ap-nao-existe", true));
    }
}
