import { useEffect, useState } from 'react';
import { useNavigate } from 'react-router-dom';
import api from '../services/api';

export default function AdminFloorAttribution() {
  const navigate = useNavigate();
  const [data, setData] = useState(null);
  const [allNodes, setAllNodes] = useState([]);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState('');

  const load = async () => {
    setLoading(true);
    try {
      const [fRes, nRes] = await Promise.all([
        api.get('/admin/floor-attribution'),
        api.get('/admin/nodes'),
      ]);
      setData(fRes.data);
      setAllNodes(nRes.data || []);
    } catch (e) {
      setError(e?.response?.data?.detail || e.message);
    } finally { setLoading(false); }
  };

  useEffect(() => {
    load();
    const t = setInterval(load, 10000);

    let dbTimer = null;
    const onEvent = () => {
      if (dbTimer) clearTimeout(dbTimer);
      dbTimer = setTimeout(() => { load(); dbTimer = null; }, 300);
    };
    window.addEventListener('admin:refresh:noeuds', onEvent);
    return () => {
      clearInterval(t);
      if (dbTimer) clearTimeout(dbTimer);
      window.removeEventListener('admin:refresh:noeuds', onEvent);
    };
  }, []);

  const assign = async (nodeId, num, isPrimary) => {
    try {
      await api.post(`/admin/nodes/${nodeId}/floors`, { num_etage: num, is_primary: isPrimary });
      load();
    } catch (e) {
      alert(e?.response?.data?.detail || e.message);
    }
  };

  const unassign = async (nodeId, num) => {
    try {
      await api.delete(`/admin/nodes/${nodeId}/floors/${num}`);
      load();
    } catch (e) {
      const d = e?.response?.data?.detail;
      if (d?.code === 'would_orphan_floor') {
        alert(`❌ ${d.message}`);
      } else {
        alert(d?.message || d || e.message);
      }
    }
  };

  return (
    <div>
        <div style={{ display: 'flex', alignItems: 'center', justifyContent: 'space-between', marginBottom: 24, flexWrap: 'wrap', gap: 12 }}>
          <div>
            <h1 style={{ fontSize: 26, fontWeight: 800, margin: 0 }}>
              <i className="fa-solid fa-layer-group" style={{ color: '#1e63ff', marginRight: 10 }} />
              Attribution des étages
            </h1>
            <p style={{ color: 'var(--muted)', margin: '6px 0 0' }}>
              Vue par étage — surveillance, redondance, santé globale
            </p>
          </div>
          <button
            onClick={() => navigate('/admin/nodes')}
            style={{
              display: 'flex', alignItems: 'center', gap: 8,
              padding: '11px 18px', borderRadius: 12, fontWeight: 700,
              border: 'none', cursor: 'pointer',
              background: '#475569', color: '#fff',
            }}
          >
            <i className="fa-solid fa-arrow-left" /> Retour aux nœuds
          </button>
        </div>

        {!!error && <div className="chip chip-busy" style={{ marginBottom: 16, padding: '10px 14px' }}>{error}</div>}

        {/* Récap — stats noeuds uniquement (modèle 2-états Active/Panne) */}
        {data && (
          <div style={{
            display: 'grid', gridTemplateColumns: 'repeat(auto-fit, minmax(220px, 1fr))',
            gap: 12, marginBottom: 24,
          }}>
            <StatCard icon="fa-network-wired" label="Nœuds total"  value={data.total_nodes}   color="#1e63ff" />
            <StatCard icon="fa-circle-check"  label="Nœuds actifs" value={data.active_nodes}  color="#16a34a" />
            <StatCard icon="fa-circle-radiation" label="Nœuds en panne" value={(data.total_nodes || 0) - (data.active_nodes || 0)} color={(data.total_nodes - data.active_nodes) > 0 ? '#dc2626' : '#16a34a'} />
          </div>
        )}

        {loading && !data ? (
          <div style={{ textAlign: 'center', padding: 60, color: 'var(--muted)' }}>
            <i className="fa-solid fa-spinner fa-spin" style={{ fontSize: 32 }} />
          </div>
        ) : data?.floors?.length ? (
          <div className="card" style={{ padding: 0, overflow: 'hidden' }}>
            <table style={{ width: '100%', borderCollapse: 'collapse' }}>
              <thead style={{ background: 'var(--surface2, #f8fafc)' }}>
                <tr>
                  <Th>Étage</Th>
                  <Th>Nœuds attribués</Th>
                  <Th>Actions</Th>
                </tr>
              </thead>
              <tbody>
                {data.floors.map((f) => (
                  <FloorRow
                    key={f.num_etage}
                    floor={f}
                    allNodes={allNodes}
                    onAssign={assign}
                    onUnassign={unassign}
                  />
                ))}
              </tbody>
            </table>
          </div>
        ) : (
          <div className="card" style={{ textAlign: 'center', padding: 40 }}>
            Aucun étage en base.
          </div>
        )}
    </div>
  );
}

function FloorRow({ floor, allNodes, onAssign, onUnassign }) {
  const [showAssignMenu, setShowAssignMenu] = useState(false);
  const assignedIds = new Set(floor.noeuds.map((n) => n.id_noeud));
  const available = allNodes.filter((n) => !assignedIds.has(n.id_noeud));

  return (
    <tr style={{ borderTop: '1px solid var(--border)' }}>
      <Td>
        <div style={{ fontWeight: 700 }}>{floor.nom_etage || `Étage ${floor.num_etage}`}</div>
        <div style={{ fontSize: 11, color: 'var(--muted)' }}>num_etage={floor.num_etage}</div>
      </Td>
      <Td>
        {floor.noeuds.length === 0 ? (
          <span style={{ fontStyle: 'italic', color: 'var(--muted)', fontSize: 13 }}>Aucun</span>
        ) : (
          <div style={{ display: 'flex', flexWrap: 'wrap', gap: 6 }}>
            {floor.noeuds.map((n) => {
              const primary = n.assignments.find((a) => a.num_etage === floor.num_etage)?.is_primary;
              return (
                <span key={n.id_noeud} style={{
                  display: 'inline-flex', alignItems: 'center', gap: 6,
                  padding: '4px 10px', borderRadius: 999, fontSize: 11, fontWeight: 600,
                  background: primary ? '#dbeafe' : 'var(--surface2, #f1f5f9)',
                  color: primary ? '#1e40af' : 'inherit',
                  border: primary ? '1px solid #93c5fd' : '1px solid var(--border)',
                }}>
                  {primary && <i className="fa-solid fa-star" style={{ fontSize: 9 }} />}
                  {n.nom}
                  <NodeStatusDot statut={n.statut} />
                  <button
                    onClick={() => onUnassign(n.id_noeud, floor.num_etage)}
                    style={{ border: 'none', background: 'transparent', cursor: 'pointer', padding: 0, color: 'inherit' }}
                    title="Retirer ce nœud"
                  >
                    <i className="fa-solid fa-xmark" />
                  </button>
                </span>
              );
            })}
          </div>
        )}
      </Td>
      <Td>
        {available.length > 0 ? (
          showAssignMenu ? (
            <div style={{ display: 'flex', gap: 6, flexWrap: 'wrap' }}>
              {available.map((n) => (
                <button
                  key={n.id_noeud}
                  onClick={() => { onAssign(n.id_noeud, floor.num_etage, floor.noeuds.length === 0); setShowAssignMenu(false); }}
                  style={{
                    padding: '4px 10px', borderRadius: 999, fontSize: 11,
                    border: '1px dashed #1e63ff', background: 'transparent',
                    color: '#1e63ff', cursor: 'pointer', fontWeight: 600,
                  }}
                >
                  + {n.nom}
                </button>
              ))}
              <button
                onClick={() => setShowAssignMenu(false)}
                style={{ padding: '4px 10px', borderRadius: 999, fontSize: 11, border: 'none', background: 'transparent', color: 'var(--muted)', cursor: 'pointer' }}
              >Annuler</button>
            </div>
          ) : (
            <button
              onClick={() => setShowAssignMenu(true)}
              style={{
                padding: '6px 14px', borderRadius: 8, fontSize: 12,
                border: '1px solid var(--border)', background: 'var(--bg)',
                color: 'var(--text)', cursor: 'pointer', fontWeight: 600,
              }}
            >
              <i className="fa-solid fa-plus" /> Assigner
            </button>
          )
        ) : (
          <span style={{ fontSize: 11, color: 'var(--muted)' }}>Tous les nœuds sont assignés</span>
        )}
      </Td>
    </tr>
  );
}

function NodeStatusDot({ statut }) {
  // Modèle 2-états : Active (vert) | Panne (rouge)
  const color = statut === 'Active' ? '#16a34a' : '#dc2626';
  return <span style={{ width: 7, height: 7, borderRadius: '50%', background: color, display: 'inline-block' }} title={statut} />;
}

function StatCard({ icon, label, value, color }) {
  return (
    <div className="card" style={{ padding: 16, display: 'flex', alignItems: 'center', gap: 12 }}>
      <div style={{
        width: 44, height: 44, borderRadius: 12,
        background: `${color}22`, color,
        display: 'flex', alignItems: 'center', justifyContent: 'center',
      }}>
        <i className={`fa-solid ${icon}`} style={{ fontSize: 18 }} />
      </div>
      <div>
        <div style={{ fontSize: 22, fontWeight: 800, lineHeight: 1 }}>{value}</div>
        <div style={{ fontSize: 11, color: 'var(--muted)', marginTop: 4, fontWeight: 600, textTransform: 'uppercase', letterSpacing: 0.3 }}>{label}</div>
      </div>
    </div>
  );
}

function Th({ children }) {
  return <th style={{ padding: '12px 16px', textAlign: 'left', fontSize: 11, fontWeight: 700, textTransform: 'uppercase', letterSpacing: 0.4, color: 'var(--muted)' }}>{children}</th>;
}
function Td({ children }) {
  return <td style={{ padding: '14px 16px', verticalAlign: 'middle' }}>{children}</td>;
}
