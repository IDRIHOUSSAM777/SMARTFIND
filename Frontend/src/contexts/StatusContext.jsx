import { createContext, useContext, useEffect, useRef, useState, useCallback } from 'react';
import api from '../services/api';

const StatusContext = createContext({
  statuses: {},
  connected: false,
  lastEvent: null,
  getStatus: () => undefined,
});

const RECONNECT_DELAY_MS = 3000;

function resolveWsUrl() {
  const base = api.defaults.baseURL;
  return base.replace(/^http/, 'ws') + '/ws/statuts';
}

export function StatusProvider({ children }) {
  const [statuses, setStatuses] = useState({});
  const [connected, setConnected] = useState(false);
  const [lastEvent, setLastEvent] = useState(null);
  const wsRef = useRef(null);
  const reconnectTimerRef = useRef(null);
  const closedByUnmountRef = useRef(false);

  useEffect(() => {
    let cancelled = false;
    api.get('/objets/statuses')
      .then(({ data }) => {
        if (cancelled || !data) return;
        setStatuses((prev) => ({ ...data, ...prev }));
      })
      .catch(() => { /* snapshot optionnel — le WS rattrapera */ });
    return () => { cancelled = true; };
  }, []);

  useEffect(() => {
    closedByUnmountRef.current = false;

    const connect = () => {
      if (closedByUnmountRef.current) return;
      let ws;
      try {
        ws = new WebSocket(resolveWsUrl());
      } catch (e) {
        scheduleReconnect();
        return;
      }
      wsRef.current = ws;

      ws.onopen = () => setConnected(true);
      ws.onmessage = (evt) => {
        let msg;
        try { msg = JSON.parse(evt.data); } catch { return; }
        if (!msg || typeof msg !== 'object') return;
        if (msg.event === 'subscribed') return;

        // Événement alerte → propage vers le badge Navbar (qui écoute
        // 'admin:alerts:new'). Pas de mise à jour de statuses pour ces
        // événements — ils ne portent pas de statut.
        // Exception : si l'admin est en train de regarder /admin/alerts, on
        // ne ranime PAS le badge — la page se charge elle-même de marquer
        // les nouvelles alertes comme vues, donc le badge doit rester à zéro.
        if (msg.event === 'alert') {
          try {
            const onAlertsPage = typeof window !== 'undefined'
              && typeof window.location !== 'undefined'
              && window.location.pathname.startsWith('/admin/alerts');
            if (!onAlertsPage) {
              window.dispatchEvent(new CustomEvent('admin:alerts:new', { detail: msg }));
            }
            // Toute alerte impacte aussi le dashboard (KPI sécurité, panne…)
            window.dispatchEvent(new CustomEvent('admin:refresh:stats', { detail: msg }));
          } catch { /* SSR safety */ }
          setLastEvent(msg);
          return;
        }

        // Événements de cycle de vie objet → refresh listes admin + dashboard
        if (msg.event === 'objet') {
          try {
            window.dispatchEvent(new CustomEvent('admin:refresh:objets', { detail: msg }));
            window.dispatchEvent(new CustomEvent('admin:refresh:stats', { detail: msg }));
          } catch { /* */ }
          setLastEvent(msg);
          return;
        }

        // Cycle de vie utilisateur → refresh liste users + badge pending
        if (msg.event === 'user') {
          try {
            window.dispatchEvent(new CustomEvent('admin:refresh:users', { detail: msg }));
            window.dispatchEvent(new CustomEvent('admin:refresh:stats', { detail: msg }));
          } catch { /* */ }
          setLastEvent(msg);
          return;
        }

        // Cycle de vie nœud Edge → refresh /admin/nodes + /admin/floor-attribution
        if (msg.event === 'noeud') {
          try {
            window.dispatchEvent(new CustomEvent('admin:refresh:noeuds', { detail: msg }));
            // Le bandeau orphan + le dashboard peuvent en dépendre aussi
            window.dispatchEvent(new CustomEvent('admin:refresh:stats', { detail: msg }));
          } catch { /* */ }
          setLastEvent(msg);
          return;
        }

        const id = msg.id_objet;
        const statut = msg.statut;
        if (id == null || !statut) return;
        setStatuses((prev) => {
          if (prev[id] === statut) return prev;
          return { ...prev, [id]: statut };
        });
        setLastEvent(msg);
      };
      ws.onerror = () => { /* onclose prendra le relais */ };
      ws.onclose = () => {
        setConnected(false);
        wsRef.current = null;
        scheduleReconnect();
      };
    };

    const scheduleReconnect = () => {
      if (closedByUnmountRef.current) return;
      if (reconnectTimerRef.current) return;
      reconnectTimerRef.current = setTimeout(() => {
        reconnectTimerRef.current = null;
        connect();
      }, RECONNECT_DELAY_MS);
    };

    connect();

    return () => {
      closedByUnmountRef.current = true;
      if (reconnectTimerRef.current) {
        clearTimeout(reconnectTimerRef.current);
        reconnectTimerRef.current = null;
      }
      const ws = wsRef.current;
      if (ws) {
        ws.onclose = null;
        ws.onmessage = null;
        ws.onerror = null;
        ws.onopen = null;
        try { ws.close(); } catch { /* noop */ }
        wsRef.current = null;
      }
    };
  }, []);

  const getStatus = useCallback((id) => {
    if (id == null) return undefined;
    return statuses[id] ?? statuses[String(id)];
  }, [statuses]);

  return (
    <StatusContext.Provider value={{ statuses, connected, lastEvent, getStatus }}>
      {children}
    </StatusContext.Provider>
  );
}

export function useStatusContext() {
  return useContext(StatusContext);
}

export function useLiveStatus(id, fallback) {
  const { getStatus } = useContext(StatusContext);
  const live = getStatus(id);
  return live ?? fallback;
}
