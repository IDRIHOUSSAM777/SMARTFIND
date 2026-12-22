import { useEffect, useState } from 'react';
import { useNavigate } from 'react-router-dom';
import api from '../services/api';

/**
 * Bandeau d'alerte affiché sur le dashboard admin tant qu'il reste des
 * étages non monitorés OU des noeuds sans attribution (PART 2 du brief PFE).
 *
 * Auto-hide silencieux quand tout est OK. Refresh toutes les 15 s.
 * L'admin peut le fermer manuellement (caché jusqu'au prochain reload).
 */
export default function EdgeStatusBanner() {
  const navigate = useNavigate();
  const [data, setData] = useState(null);
  const [dismissed, setDismissed] = useState(false);

  useEffect(() => {
    let cancelled = false;
    const fetch = () => {
      api.get('/admin/floor-attribution/status-banner')
        .then((r) => { if (!cancelled) setData(r.data); })
        .catch(() => {});
    };
    fetch();
    const t = setInterval(fetch, 15000);

    // Refresh immédiat sur événement nœud (création / status_change / failover)
    let dbTimer = null;
    const onEvent = () => {
      if (dbTimer) clearTimeout(dbTimer);
      dbTimer = setTimeout(() => { fetch(); dbTimer = null; }, 300);
    };
    window.addEventListener('admin:refresh:noeuds', onEvent);
    return () => {
      cancelled = true;
      clearInterval(t);
      if (dbTimer) clearTimeout(dbTimer);
      window.removeEventListener('admin:refresh:noeuds', onEvent);
    };
  }, []);

  if (!data || !data.show_banner || dismissed) return null;

  return (
    <div style={{
      background: 'linear-gradient(90deg, #fef3c7 0%, #fde68a 100%)',
      border: '1px solid #fcd34d',
      borderRadius: 14,
      padding: '14px 18px',
      marginBottom: 18,
      display: 'flex',
      alignItems: 'center',
      gap: 14,
      boxShadow: '0 2px 6px rgba(0, 0, 0, 0.04)',
    }}>
      <div style={{
        width: 44, height: 44, borderRadius: 12,
        background: '#f59e0b22', color: '#92400e',
        display: 'flex', alignItems: 'center', justifyContent: 'center',
        flexShrink: 0,
      }}>
        <i className="fa-solid fa-triangle-exclamation" style={{ fontSize: 22 }} />
      </div>

      <div style={{ flex: 1, minWidth: 0 }}>
        <div style={{ fontWeight: 700, color: '#78350f', fontSize: 15, marginBottom: 2 }}>
          Configuration de monitoring incomplète
        </div>
        <div style={{ color: '#78350f', fontSize: 13, lineHeight: 1.4 }}>
          Vous avez <strong>{data.total_nodes} nœud{data.total_nodes > 1 ? 's' : ''} Edge</strong> ({data.active_nodes} actif{data.active_nodes > 1 ? 's' : ''}) mais{' '}
          {data.orphan_floors?.length > 0 && (
            <>
              <strong>{data.orphan_floors.length} étage{data.orphan_floors.length > 1 ? 's' : ''}</strong> non monitoré{data.orphan_floors.length > 1 ? 's' : ''}
              {' '}(étages {data.orphan_floors.join(', ')})
            </>
          )}
          {data.orphan_floors?.length > 0 && data.nodes_without_assignments?.length > 0 && ' et '}
          {data.nodes_without_assignments?.length > 0 && (
            <>
              <strong>{data.nodes_without_assignments.length} nœud{data.nodes_without_assignments.length > 1 ? 's' : ''}</strong> sans étage attribué
              {' '}({data.nodes_without_assignments.join(', ')})
            </>
          )}
          .
        </div>
      </div>

      <div style={{ display: 'flex', gap: 8, flexShrink: 0 }}>
        <button
          onClick={() => navigate('/admin/floor-attribution')}
          style={{
            padding: '10px 18px', borderRadius: 10, fontWeight: 700,
            border: 'none', cursor: 'pointer',
            background: '#1e63ff', color: '#fff',
            display: 'inline-flex', alignItems: 'center', gap: 8,
            boxShadow: '0 2px 8px rgba(30, 99, 255, 0.25)',
          }}
        >
          <i className="fa-solid fa-layer-group" />
          Configurer l'attribution des étages
        </button>
        <button
          onClick={() => setDismissed(true)}
          title="Masquer ce bandeau"
          style={{
            padding: '10px 12px', borderRadius: 10,
            border: '1px solid #fcd34d', cursor: 'pointer',
            background: 'transparent', color: '#92400e',
          }}
        >
          <i className="fa-solid fa-xmark" />
        </button>
      </div>
    </div>
  );
}
