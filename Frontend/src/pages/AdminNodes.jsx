import { useEffect, useMemo, useState } from 'react';
import { useNavigate } from 'react-router-dom';
import api from '../services/api';

// Modèle 2-états (cf. brief PART 14 et diagramme de séquence) :
//   Active = heartbeat reçu récemment
//   Panne  = pas de heartbeat depuis le seuil watchdog
const STATUS_STYLES = {
  Active: { bg: '#dcfce7', fg: '#166534', icon: 'fa-circle-check'    },
  Panne:  { bg: '#fee2e2', fg: '#991b1b', icon: 'fa-circle-radiation' },
};

function relTime(iso) {
  if (!iso) return 'jamais';
  const d = new Date(iso);
  const sec = Math.floor((Date.now() - d.getTime()) / 1000);
  if (sec < 0) return 'à l’instant';
  if (sec < 60) return `il y a ${sec}s`;
  if (sec < 3600) return `il y a ${Math.floor(sec / 60)} min`;
  if (sec < 86400) return `il y a ${Math.floor(sec / 3600)} h`;
  return d.toLocaleString();
}

export default function AdminNodes() {
  const navigate = useNavigate();
  const [nodes, setNodes] = useState([]);
  const [floors, setFloors] = useState([]);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState('');
  const [creating, setCreating] = useState(false);

  const load = async () => {
    setLoading(true);
    try {
      const [nRes, fRes] = await Promise.all([
        api.get('/admin/nodes'),
        api.get('/search/filters'),
      ]);
      setNodes(nRes.data || []);
      setFloors((fRes.data?.etages || []).map(Number).sort((a, b) => a - b));
    } catch (e) {
      setError(e?.response?.data?.detail || e.message);
    } finally {
      setLoading(false);
    }
  };

  useEffect(() => {
    load();
    // Polling de fond toutes les 10s (heartbeats actualisent les KPI live).
    // Les événements (création / failover / status_change) déclenchent un
    // refresh immédiat via les CustomEvent dispatched par StatusContext.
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

  const handleDelete = async (id, name) => {
    if (!confirm(`Supprimer le nœud "${name}" ?\nL'opération sera refusée si des étages deviendraient orphelins.`)) return;
    try {
      await api.delete(`/admin/nodes/${id}`);
      load();
    } catch (e) {
      const d = e?.response?.data?.detail;
      if (d?.code === 'would_orphan_floors') {
        const ok = confirm(
          `⚠️ Cette suppression laisserait les étages ${JSON.stringify(d.orphan_floors)} sans monitoring.\n\nForcer quand même ? (les étages deviendront orphelins).`
        );
        if (ok) {
          await api.delete(`/admin/nodes/${id}?force=true`);
          load();
        }
      } else {
        alert(typeof d === 'string' ? d : (d?.message || e.message));
      }
    }
  };

  return (
    <div>
        <div style={{ display: 'flex', alignItems: 'center', justifyContent: 'space-between', marginBottom: 24, flexWrap: 'wrap', gap: 12 }}>
          <div>
            <h1 style={{ fontSize: 26, fontWeight: 800, margin: 0 }}>
              <i className="fa-solid fa-network-wired" style={{ color: '#1e63ff', marginRight: 10 }} />
              Nœuds Edge
            </h1>
            <p style={{ color: 'var(--muted)', margin: '6px 0 0' }}>
              Console de supervision — surveillance, attribution, failover automatique
            </p>
          </div>
          <div style={{ display: 'flex', gap: 10 }}>
            <button
              onClick={() => navigate('/admin/floor-attribution')}
              style={btnStyle('#475569')}
            >
              <i className="fa-solid fa-layer-group" /> Attribution des étages
            </button>
            <button
              onClick={() => setCreating(true)}
              style={btnStyle('#16a34a')}
            >
              <i className="fa-solid fa-plus" /> Créer un nœud
            </button>
          </div>
        </div>

        {!!error && (
          <div className="chip chip-busy" style={{ marginBottom: 16, padding: '10px 14px' }}>{error}</div>
        )}

        {loading && nodes.length === 0 ? (
          <div style={{ textAlign: 'center', padding: 60, color: 'var(--muted)' }}>
            <i className="fa-solid fa-spinner fa-spin" style={{ fontSize: 32 }} />
          </div>
        ) : nodes.length === 0 ? (
          <EmptyNodesCard onCreate={() => setCreating(true)} />
        ) : (
          <div style={{ display: 'grid', gridTemplateColumns: 'repeat(auto-fill, minmax(380px, 1fr))', gap: 16 }}>
            {nodes.map((n) => (
              <NodeCard key={n.id_noeud} node={n} onDelete={handleDelete} floors={floors} onChange={load} />
            ))}
          </div>
        )}

        {creating && (
          <CreateNodeModal
            floors={floors}
            existingNames={nodes.map((n) => n.nom.toLowerCase())}
            existingMacs={nodes.map((n) => (n.mac_adresse || '').toLowerCase()).filter(Boolean)}
            onClose={() => setCreating(false)}
            onCreated={() => { setCreating(false); load(); }}
          />
        )}
    </div>
  );
}

function btnStyle(bg) {
  return {
    display: 'flex', alignItems: 'center', gap: 8,
    padding: '11px 18px', borderRadius: 12,
    fontWeight: 'bold', border: 'none', cursor: 'pointer',
    background: bg, color: '#fff',
    boxShadow: `0 4px 10px ${bg}33`,
  };
}

function EmptyNodesCard({ onCreate }) {
  return (
    <div className="card" style={{ textAlign: 'center', padding: 60 }}>
      <i className="fa-solid fa-network-wired" style={{ fontSize: 56, color: 'var(--muted)' }} />
      <h3 style={{ marginTop: 16 }}>Aucun nœud Edge enregistré</h3>
      <p style={{ color: 'var(--muted)' }}>
        Créez votre premier nœud pour commencer la supervision distribuée.
      </p>
      <button onClick={onCreate} style={{ ...btnStyle('#1e63ff'), margin: '12px auto 0' }}>
        <i className="fa-solid fa-plus" /> Créer un nœud
      </button>
    </div>
  );
}

function NodeCard({ node, onDelete, floors, onChange }) {
  const [editing, setEditing] = useState(false);
  const s = STATUS_STYLES[node.statut] || STATUS_STYLES.Panne;
  const primaryFloors = node.assignments.filter((a) => a.is_primary).map((a) => a.num_etage);
  const secondaryFloors = node.assignments.filter((a) => !a.is_primary).map((a) => a.num_etage);
  const cpuPct = Math.round((node.cpu_load || 0) * 100);

  const [assigning, setAssigning] = useState(false);

  const removeFloor = async (num) => {
    if (!confirm(`Retirer l'étage ${num} de "${node.nom}" ?`)) return;
    try {
      await api.delete(`/admin/nodes/${node.id_noeud}/floors/${num}`);
      onChange();
    } catch (e) {
      const d = e?.response?.data?.detail;
      if (d?.code === 'would_orphan_floor') {
        alert(`❌ ${d.message}\n\nAttribuez d'abord cet étage à un autre nœud avant de le retirer.`);
      } else {
        alert(d?.message || d || e.message);
      }
    }
  };

  const assignFloor = async (num, isPrimary) => {
    setAssigning(true);
    try {
      await api.post(`/admin/nodes/${node.id_noeud}/floors`, { num_etage: Number(num), is_primary: isPrimary });
      onChange();
    } catch (e) {
      alert(e?.response?.data?.detail || e.message);
    } finally { setAssigning(false); }
  };

  const availableFloors = floors.filter((f) => !node.assignments.some((a) => a.num_etage === f));

  return (
    <div className="card" style={{ padding: 18 }}>
      <div style={{ display: 'flex', alignItems: 'flex-start', gap: 12, marginBottom: 12 }}>
        <div style={{
          width: 44, height: 44, borderRadius: 12,
          background: s.bg, color: s.fg,
          display: 'flex', alignItems: 'center', justifyContent: 'center',
        }}>
          <i className={`fa-solid ${s.icon}`} style={{ fontSize: 18 }} />
        </div>
        <div style={{ flex: 1 }}>
          <div style={{ display: 'flex', alignItems: 'center', gap: 8, flexWrap: 'wrap' }}>
            <h3 style={{ margin: 0, fontSize: 18, fontWeight: 700 }}>{node.nom}</h3>
            <span style={{
              padding: '2px 10px', borderRadius: 999, fontSize: 11, fontWeight: 700,
              background: s.bg, color: s.fg,
            }}>{node.statut}</span>
          </div>
          <div style={{ fontSize: 12, color: 'var(--muted)', marginTop: 4 }}>
            {node.ip_adress}:{node.port} · MAC {node.mac_adresse || '—'}
          </div>
          {node.description && (
            <div style={{ fontSize: 12, color: 'var(--muted)', marginTop: 4, fontStyle: 'italic' }}>
              {node.description}
            </div>
          )}
        </div>
        <div style={{ display: 'flex', gap: 4 }}>
          <button
            onClick={() => setEditing(true)}
            title="Modifier ce nœud"
            style={{
              border: 'none', background: 'transparent', color: '#1e63ff',
              cursor: 'pointer', padding: 6, borderRadius: 8,
            }}
          >
            <i className="fa-solid fa-pen" />
          </button>
          <button
            onClick={() => onDelete(node.id_noeud, node.nom)}
            title="Supprimer ce nœud"
            style={{
              border: 'none', background: 'transparent', color: '#dc2626',
              cursor: 'pointer', padding: 6, borderRadius: 8,
            }}
          >
            <i className="fa-solid fa-trash" />
          </button>
        </div>
      </div>

      {/* Métriques */}
      <div style={{ display: 'grid', gridTemplateColumns: '1fr 1fr 1fr', gap: 8, marginBottom: 12 }}>
        <Stat label="Objets" value={node.object_count ?? 0} />
        <Stat label="CPU" value={`${cpuPct}%`} bar={cpuPct} />
        <Stat label="Heartbeat" value={relTime(node.last_heartbeat)} small />
      </div>

      {/* Étages */}
      <div style={{ marginTop: 8 }}>
        <div style={{ fontSize: 11, fontWeight: 700, textTransform: 'uppercase', letterSpacing: 0.4, color: 'var(--muted)', marginBottom: 6 }}>
          Étages monitorés ({node.assignments.length})
        </div>
        {node.assignments.length === 0 ? (
          <div style={{ fontSize: 12, color: 'var(--muted)', fontStyle: 'italic', padding: '6px 0' }}>
            Aucun étage attribué — assignez-en au moins un pour activer le routing.
          </div>
        ) : (
          <div style={{ display: 'flex', flexWrap: 'wrap', gap: 6 }}>
            {primaryFloors.map((f) => (
              <FloorChip key={`p${f}`} num={f} primary onRemove={() => removeFloor(f)} />
            ))}
            {secondaryFloors.map((f) => (
              <FloorChip key={`s${f}`} num={f} onRemove={() => removeFloor(f)} />
            ))}
          </div>
        )}

        {availableFloors.length > 0 && (
          <div style={{ marginTop: 10, display: 'flex', alignItems: 'center', gap: 6, flexWrap: 'wrap' }}>
            <span style={{ fontSize: 11, color: 'var(--muted)' }}>+ Ajouter :</span>
            {availableFloors.map((f) => (
              <button
                key={f}
                onClick={() => assignFloor(f, false)}
                disabled={assigning}
                style={{
                  padding: '3px 9px', borderRadius: 999, fontSize: 11,
                  border: '1px dashed var(--border)', background: 'transparent',
                  color: 'var(--text)', cursor: 'pointer',
                }}
              >
                Étage {f}
              </button>
            ))}
          </div>
        )}
      </div>

      {editing && (
        <EditNodeModal
          node={node}
          onClose={() => setEditing(false)}
          onSaved={() => { setEditing(false); onChange(); }}
        />
      )}
    </div>
  );
}

function Stat({ label, value, bar, small }) {
  return (
    <div style={{ background: 'var(--surface2, #f8fafc)', padding: 10, borderRadius: 10 }}>
      <div style={{ fontSize: 10, color: 'var(--muted)', fontWeight: 700, textTransform: 'uppercase', letterSpacing: 0.3 }}>{label}</div>
      <div style={{ fontSize: small ? 12 : 16, fontWeight: 700, marginTop: 2 }}>{value}</div>
      {bar !== undefined && (
        <div style={{ marginTop: 6, height: 4, background: 'var(--border)', borderRadius: 3, overflow: 'hidden' }}>
          <div style={{
            width: `${Math.min(100, bar)}%`,
            height: '100%',
            background: bar > 80 ? '#dc2626' : bar > 50 ? '#f59e0b' : '#16a34a',
          }} />
        </div>
      )}
    </div>
  );
}

function FloorChip({ num, primary, onRemove }) {
  return (
    <span style={{
      display: 'inline-flex', alignItems: 'center', gap: 6,
      padding: '4px 10px', borderRadius: 999,
      fontSize: 11, fontWeight: 600,
      background: primary ? '#dbeafe' : 'var(--surface2, #f1f5f9)',
      color: primary ? '#1e40af' : 'var(--text)',
      border: primary ? '1px solid #93c5fd' : '1px solid var(--border)',
    }}>
      {primary && <i className="fa-solid fa-star" style={{ fontSize: 9 }} />}
      Étage {num}
      <button
        onClick={onRemove}
        style={{ border: 'none', background: 'transparent', color: 'inherit', cursor: 'pointer', padding: 0, fontSize: 11 }}
        title="Retirer cet étage"
      >
        <i className="fa-solid fa-xmark" />
      </button>
    </span>
  );
}

// Regex MAC : 6 paires hex séparées par ':' ou '-'
const MAC_REGEX = /^([0-9A-Fa-f]{2}[:-]){5}[0-9A-Fa-f]{2}$/;


// Écran de succès post-création — affiche TOUT ce que l'admin doit copier
// pour configurer le PC Edge : port auto-alloué, MAC, token, et une
// commande prête à coller dans le terminal du PC2.
function CreatedNodeSummary({ node, onClose }) {
  const [copied, setCopied] = useState('');
  const copy = (label, value) => {
    navigator.clipboard.writeText(value);
    setCopied(label);
    setTimeout(() => setCopied(''), 1500);
  };

  const centralFromBrowser = `http://${window.location.hostname}:8000`;
  const cmdWindows =
`set CENTRAL_URL=${centralFromBrowser}
set EDGE_NODE_MAC=${node.mac_adresse}
set EDGE_NODE_TOKEN=${node.token}
set DEVICE_AGENT_TOKEN=<DEVICE_AGENT_TOKEN>
python -m edge_node.main --port ${node.port} --mac ${node.mac_adresse}`;

  const cmdUnix =
`export CENTRAL_URL="${centralFromBrowser}"
export EDGE_NODE_MAC="${node.mac_adresse}"
export EDGE_NODE_TOKEN="${node.token}"
export DEVICE_AGENT_TOKEN="<DEVICE_AGENT_TOKEN>"
python -m edge_node.main --port ${node.port} --mac "${node.mac_adresse}"`;

  return (
    <div style={modalBackdrop}>
      <div className="card" style={{ maxWidth: 640, width: '100%', maxHeight: '92vh', overflow: 'auto', padding: 24 }}>
        <div style={{ display: 'flex', alignItems: 'center', gap: 12, marginBottom: 14 }}>
          <div style={{ width: 44, height: 44, borderRadius: 12, background: '#dcfce7', color: '#166534', display: 'flex', alignItems: 'center', justifyContent: 'center' }}>
            <i className="fa-solid fa-check" style={{ fontSize: 22 }} />
          </div>
          <div style={{ flex: 1 }}>
            <h2 style={{ margin: 0, fontSize: 20 }}>Nœud "{node.nom}" créé</h2>
            <div style={{ fontSize: 13, color: 'var(--muted)' }}>
              Copie ces valeurs sur le PC Edge avant de lancer le service.
            </div>
          </div>
          <button onClick={onClose} style={{ border: 'none', background: 'transparent', cursor: 'pointer', fontSize: 22 }}>
            <i className="fa-solid fa-xmark" />
          </button>
        </div>

        <SummaryRow label="Adresse IP du PC Edge" value={node.ip_adress} onCopy={() => copy('ip', node.ip_adress)} copied={copied === 'ip'} />
        <SummaryRow label="Port (auto-attribué)" value={String(node.port)} onCopy={() => copy('port', String(node.port))} copied={copied === 'port'} highlight />
        <SummaryRow label="Adresse MAC" value={node.mac_adresse || '—'} onCopy={() => copy('mac', node.mac_adresse || '')} copied={copied === 'mac'} mono />
        <SummaryRow label="Token X-Edge-Token" value={node.token} onCopy={() => copy('token', node.token)} copied={copied === 'token'} mono secret />

        <div style={{ marginTop: 18 }}>
          <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center', marginBottom: 6 }}>
            <strong style={{ fontSize: 13 }}>Commande complète à coller sur le PC Edge (Windows CMD) :</strong>
            <button
              onClick={() => copy('cmd-win', cmdWindows)}
              style={{ padding: '5px 12px', borderRadius: 8, border: '1px solid #1e63ff', background: copied === 'cmd-win' ? '#1e63ff' : 'transparent', color: copied === 'cmd-win' ? '#fff' : '#1e63ff', cursor: 'pointer', fontSize: 12, fontWeight: 700 }}
            >
              {copied === 'cmd-win' ? '✓ Copié' : 'Copier'}
            </button>
          </div>
          <pre style={{ background: '#0f172a', color: '#e2e8f0', padding: 14, borderRadius: 10, fontSize: 12, overflow: 'auto', margin: 0 }}>{cmdWindows}</pre>
        </div>

        <div style={{ marginTop: 12 }}>
          <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center', marginBottom: 6 }}>
            <strong style={{ fontSize: 13 }}>Linux / macOS :</strong>
            <button
              onClick={() => copy('cmd-unix', cmdUnix)}
              style={{ padding: '5px 12px', borderRadius: 8, border: '1px solid #1e63ff', background: copied === 'cmd-unix' ? '#1e63ff' : 'transparent', color: copied === 'cmd-unix' ? '#fff' : '#1e63ff', cursor: 'pointer', fontSize: 12, fontWeight: 700 }}
            >
              {copied === 'cmd-unix' ? '✓ Copié' : 'Copier'}
            </button>
          </div>
          <pre style={{ background: '#0f172a', color: '#e2e8f0', padding: 14, borderRadius: 10, fontSize: 12, overflow: 'auto', margin: 0 }}>{cmdUnix}</pre>
        </div>

        <div style={{ background: '#fef3c7', border: '1px solid #fcd34d', borderRadius: 10, padding: 12, marginTop: 14, fontSize: 12, color: '#78350f' }}>
          <i className="fa-solid fa-triangle-exclamation" style={{ marginRight: 6 }} />
          <strong>Important :</strong> le token est affiché une seule fois ici. Garde-le précieusement, tu en auras besoin pour redémarrer le Edge plus tard.
        </div>

        <div style={{ display: 'flex', justifyContent: 'flex-end', marginTop: 18 }}>
          <button onClick={onClose} style={btnStyle('#1e63ff')}>
            <i className="fa-solid fa-check" /> J'ai copié, fermer
          </button>
        </div>
      </div>
    </div>
  );
}

function SummaryRow({ label, value, onCopy, copied, mono, secret, highlight }) {
  const [revealed, setRevealed] = useState(!secret);
  const display = secret && !revealed ? '•'.repeat(Math.min(24, value.length)) : value;
  return (
    <div style={{ display: 'flex', alignItems: 'center', gap: 10, padding: '10px 0', borderBottom: '1px solid var(--border)' }}>
      <div style={{ minWidth: 200, fontSize: 12, fontWeight: 600, color: 'var(--muted)' }}>{label}</div>
      <div style={{
        flex: 1,
        fontFamily: mono ? 'monospace' : undefined,
        fontSize: highlight ? 18 : 14,
        fontWeight: highlight ? 800 : 500,
        color: highlight ? '#1e63ff' : 'inherit',
        wordBreak: 'break-all',
      }}>
        {display}
      </div>
      {secret && (
        <button onClick={() => setRevealed(!revealed)} title={revealed ? 'Masquer' : 'Afficher'}
          style={{ border: 'none', background: 'transparent', cursor: 'pointer', color: 'var(--muted)' }}>
          <i className={`fa-solid ${revealed ? 'fa-eye-slash' : 'fa-eye'}`} />
        </button>
      )}
      <button
        onClick={onCopy}
        style={{
          padding: '5px 10px', borderRadius: 8,
          border: copied ? '1px solid #16a34a' : '1px solid var(--border)',
          background: copied ? '#16a34a' : 'transparent',
          color: copied ? '#fff' : 'inherit',
          cursor: 'pointer', fontSize: 11, fontWeight: 700,
        }}
      >
        {copied ? '✓' : 'Copier'}
      </button>
    </div>
  );
}

function CreateNodeModal({ floors, existingNames, existingMacs, onClose, onCreated }) {
  const [nom, setNom] = useState('');
  const [ip, setIp] = useState('');
  const [mac, setMac] = useState('');
  const [description, setDescription] = useState('');
  const [primaryEtage, setPrimaryEtage] = useState('');
  const [additional, setAdditional] = useState([]);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState('');
  // Écran de succès affichant les valeurs auto-générées (port + token).
  // L'admin doit pouvoir les copier facilement pour configurer le PC Edge.
  const [created, setCreated] = useState(null);

  const nameClash = useMemo(
    () => existingNames.includes(nom.trim().toLowerCase()),
    [nom, existingNames]
  );

  // Format MAC valide ?
  const macTouched = mac.trim().length > 0;
  const macFormatOk = MAC_REGEX.test(mac.trim());
  const macNormalized = mac.trim().replace(/-/g, ':').toLowerCase();
  const macClash = macFormatOk && (existingMacs || []).includes(macNormalized);

  const submit = async (e) => {
    e.preventDefault();
    if (!nom.trim() || !ip.trim() || !macFormatOk) return;
    if (nameClash) { setError('Un nœud avec ce nom existe déjà'); return; }
    if (macClash) { setError(`Un nœud avec la MAC '${macNormalized}' existe déjà`); return; }
    setBusy(true); setError('');
    try {
      // port + token sont AUTO-générés côté serveur — on ne les envoie pas.
      const resp = await api.post('/admin/nodes', {
        nom: nom.trim(),
        ip_adress: ip.trim(),
        mac_adresse: mac.trim(),
        description: description.trim() || null,
        primary_etage: primaryEtage === '' ? null : Number(primaryEtage),
        additional_etages: additional.map(Number),
      });
      // Affiche le récap au lieu de fermer immédiatement
      setCreated(resp.data);
    } catch (err) {
      setError(err?.response?.data?.detail || err.message);
    } finally { setBusy(false); }
  };

  if (created) {
    return <CreatedNodeSummary node={created} onClose={() => { setCreated(null); onCreated(); }} />;
  }

  const toggleAdditional = (f) => {
    setAdditional((prev) => prev.includes(f) ? prev.filter((x) => x !== f) : [...prev, f]);
  };

  return (
    <div style={modalBackdrop}>
      <form onSubmit={submit} className="card" style={{ maxWidth: 560, width: '100%', maxHeight: '90vh', overflow: 'auto', padding: 24 }}>
        <div style={{ display: 'flex', alignItems: 'center', justifyContent: 'space-between', marginBottom: 16 }}>
          <h2 style={{ margin: 0, fontSize: 20 }}>Créer un nœud Edge</h2>
          <button type="button" onClick={onClose} style={{ border: 'none', background: 'transparent', cursor: 'pointer', fontSize: 20 }}>
            <i className="fa-solid fa-xmark" />
          </button>
        </div>

        <Field label="Nom *" hint="Affiché dans la console — ex: Node C, Edge-RDC, etc.">
          <input
            value={nom} onChange={(e) => setNom(e.target.value)} required autoFocus
            placeholder="Ex: Node C"
            style={inputStyle}
          />
        </Field>
        {nameClash && <div style={{ color: '#dc2626', fontSize: 12, marginTop: -8, marginBottom: 12 }}>Nom déjà pris</div>}

        <Field label="Adresse IP *" hint="L'adresse réseau du PC qui exécute edge_node/main.py">
          <input
            value={ip} onChange={(e) => setIp(e.target.value)} required
            placeholder="192.168.75.81"
            style={inputStyle}
          />
        </Field>

        <Field label="Adresse MAC *" hint="Identifiant matériel unique — format XX:XX:XX:XX:XX:XX">
          <input
            value={mac} onChange={(e) => setMac(e.target.value)} required
            placeholder="52:54:00:8C:66:95"
            style={{
              ...inputStyle,
              fontFamily: 'monospace',
              borderColor: macTouched && !macFormatOk ? '#dc2626' : (macClash ? '#dc2626' : 'var(--border)'),
            }}
          />
          {macTouched && !macFormatOk && (
            <div style={{ fontSize: 11, color: '#dc2626', marginTop: 4 }}>
              Format invalide — ex: AA:BB:CC:DD:EE:FF
            </div>
          )}
          {macFormatOk && macClash && (
            <div style={{ fontSize: 11, color: '#dc2626', marginTop: 4 }}>
              Cette MAC est déjà utilisée par un autre nœud
            </div>
          )}
        </Field>

        <Field label="Description (optionnel)">
          <input
            value={description} onChange={(e) => setDescription(e.target.value)}
            placeholder="Ex: VM Étage 1 — bureau supervision"
            style={inputStyle}
          />
        </Field>

        <Field label="Étage principal" hint="Cet étage sera marqué « primary » — le routing l'élit en priorité.">
          <select value={primaryEtage} onChange={(e) => setPrimaryEtage(e.target.value)} style={inputStyle}>
            <option value="">— Aucun (à attribuer plus tard) —</option>
            {floors.map((f) => <option key={f} value={f}>Étage {f}</option>)}
          </select>
        </Field>

        {floors.length > 1 && (
          <Field label="Étages secondaires (optionnel)" hint="Ce nœud monitorera aussi ces étages comme nœud de secours.">
            <div style={{ display: 'flex', flexWrap: 'wrap', gap: 6 }}>
              {floors.filter((f) => String(f) !== primaryEtage).map((f) => (
                <label key={f} style={{
                  display: 'inline-flex', alignItems: 'center', gap: 6,
                  padding: '5px 12px', borderRadius: 999,
                  border: '1px solid var(--border)',
                  cursor: 'pointer',
                  background: additional.includes(f) ? '#dbeafe' : 'transparent',
                  color: additional.includes(f) ? '#1e40af' : 'inherit',
                }}>
                  <input
                    type="checkbox"
                    checked={additional.includes(f)}
                    onChange={() => toggleAdditional(f)}
                    style={{ display: 'none' }}
                  />
                  Étage {f}
                </label>
              ))}
            </div>
          </Field>
        )}

        {!!error && <div className="chip chip-busy" style={{ width: '100%', justifyContent: 'center', marginTop: 8 }}>{String(error)}</div>}

        <div style={{ display: 'flex', justifyContent: 'flex-end', gap: 10, marginTop: 18 }}>
          <button type="button" onClick={onClose} style={{ ...btnStyle('#64748b') }}>Annuler</button>
          <button
            type="submit"
            disabled={busy || nameClash || macClash || !nom || !ip || !macFormatOk}
            style={{
              ...btnStyle('#1e63ff'),
              opacity: (busy || nameClash || macClash || !macFormatOk) ? 0.6 : 1,
            }}
          >
            {busy ? <i className="fa-solid fa-spinner fa-spin" /> : <i className="fa-solid fa-check" />}
            {busy ? 'Création…' : 'Confirmer'}
          </button>
        </div>
      </form>
    </div>
  );
}

function Field({ label, hint, children }) {
  return (
    <div style={{ marginBottom: 14 }}>
      <label style={{ display: 'block', fontSize: 12, fontWeight: 700, marginBottom: 4 }}>{label}</label>
      {children}
      {hint && <div style={{ fontSize: 11, color: 'var(--muted)', marginTop: 4 }}>{hint}</div>}
    </div>
  );
}


// ─────────────────────────────────────────────────────────────────────
//  Modification d'un nœud — IP / MAC / nom / description.
//
//  Important : si l'IP change, le backend force le noeud à statut Panne
//  (le service Edge tournant sur l'ancienne IP devient invalide).
//  L'admin DOIT alors relancer le service Edge sur la nouvelle IP avec
//  la commande qu'on lui rappelle dans le warning.
// ─────────────────────────────────────────────────────────────────────
function EditNodeModal({ node, onClose, onSaved }) {
  const [nom, setNom] = useState(node.nom || '');
  const [ip, setIp] = useState(node.ip_adress || '');
  const [mac, setMac] = useState(node.mac_adresse || '');
  const [description, setDescription] = useState(node.description || '');
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState('');

  const macTouched = mac.trim().length > 0;
  const macFormatOk = MAC_REGEX.test(mac.trim());

  const ipChanged = ip.trim() !== (node.ip_adress || '').trim();
  const macChanged = mac.trim().toLowerCase().replace(/-/g, ':') !== (node.mac_adresse || '').toLowerCase();
  const nomChanged = nom.trim() !== (node.nom || '');
  const descChanged = (description || '').trim() !== (node.description || '');
  const anyChange = ipChanged || macChanged || nomChanged || descChanged;

  const submit = async (e) => {
    e.preventDefault();
    if (!anyChange) { onClose(); return; }
    if (!nom.trim()) { setError('Nom requis'); return; }
    if (!ip.trim()) { setError('IP requise'); return; }
    if (!macFormatOk) { setError('Format MAC invalide'); return; }
    setBusy(true); setError('');
    try {
      const body = {};
      if (nomChanged)  body.nom = nom.trim();
      if (ipChanged)   body.ip_adress = ip.trim();
      if (macChanged)  body.mac_adresse = mac.trim();
      if (descChanged) body.description = description.trim();
      await api.put(`/admin/nodes/${node.id_noeud}`, body);
      onSaved();
    } catch (err) {
      const d = err?.response?.data?.detail;
      setError(typeof d === 'string' ? d : (d?.message || err.message));
    } finally { setBusy(false); }
  };

  return (
    <div style={modalBackdrop}>
      <form onSubmit={submit} className="card" style={{ maxWidth: 560, width: '100%', maxHeight: '92vh', overflow: 'auto', padding: 24 }}>
        <div style={{ display: 'flex', alignItems: 'center', justifyContent: 'space-between', marginBottom: 16 }}>
          <div>
            <h2 style={{ margin: 0, fontSize: 20 }}>Modifier "{node.nom}"</h2>
            <div style={{ fontSize: 12, color: 'var(--muted)' }}>
              Port {node.port} (fixe) · Token (caché) — non modifiables ici
            </div>
          </div>
          <button type="button" onClick={onClose} style={{ border: 'none', background: 'transparent', cursor: 'pointer', fontSize: 22 }}>
            <i className="fa-solid fa-xmark" />
          </button>
        </div>

        <Field label="Nom *">
          <input value={nom} onChange={(e) => setNom(e.target.value)} required style={inputStyle} />
        </Field>

        <Field label="Adresse IP *" hint="IP LAN du PC qui héberge le service edge_node">
          <input
            value={ip}
            onChange={(e) => setIp(e.target.value)}
            required
            placeholder="192.168.X.X"
            style={{ ...inputStyle, borderColor: ipChanged ? '#f59e0b' : 'var(--border)' }}
          />
        </Field>

        <Field label="Adresse MAC *" hint="Identifiant matériel — XX:XX:XX:XX:XX:XX">
          <input
            value={mac}
            onChange={(e) => setMac(e.target.value)}
            required
            placeholder="52:54:00:00:00:01"
            style={{
              ...inputStyle,
              fontFamily: 'monospace',
              borderColor: macTouched && !macFormatOk ? '#dc2626' : (macChanged ? '#f59e0b' : 'var(--border)'),
            }}
          />
          {macTouched && !macFormatOk && (
            <div style={{ fontSize: 11, color: '#dc2626', marginTop: 4 }}>
              Format invalide — ex: AA:BB:CC:DD:EE:FF
            </div>
          )}
        </Field>

        <Field label="Description">
          <input value={description} onChange={(e) => setDescription(e.target.value)} style={inputStyle} />
        </Field>

        {ipChanged && (
          <div style={{ background: '#fef3c7', border: '1px solid #fcd34d', borderRadius: 10, padding: 12, marginTop: 8, fontSize: 12, color: '#78350f' }}>
            <i className="fa-solid fa-triangle-exclamation" style={{ marginRight: 6 }} />
            <strong>L'IP change.</strong> Le nœud va repasser en <strong>Panne</strong> jusqu'au prochain heartbeat depuis la nouvelle IP. Tu dois redémarrer le service Edge sur cette nouvelle IP avec :
            <pre style={{ background: '#0f172a', color: '#e2e8f0', padding: 10, borderRadius: 8, fontSize: 11, overflow: 'auto', margin: '8px 0 0' }}>{`python -m edge_node.main --port ${node.port} --mac ${mac || node.mac_adresse}
# avec CENTRAL_URL, EDGE_NODE_MAC, EDGE_NODE_TOKEN dans l'env`}</pre>
          </div>
        )}

        {macChanged && (
          <div style={{ background: '#fef3c7', border: '1px solid #fcd34d', borderRadius: 10, padding: 12, marginTop: 8, fontSize: 12, color: '#78350f' }}>
            <i className="fa-solid fa-triangle-exclamation" style={{ marginRight: 6 }} />
            <strong>La MAC change.</strong> Le service Edge tournant avec l'ancienne MAC verra ses heartbeats refusés (404). Relance-le avec la nouvelle MAC.
          </div>
        )}

        {!!error && <div className="chip chip-busy" style={{ width: '100%', justifyContent: 'center', marginTop: 10 }}>{String(error)}</div>}

        <div style={{ display: 'flex', justifyContent: 'flex-end', gap: 10, marginTop: 18 }}>
          <button type="button" onClick={onClose} style={btnStyle('#64748b')}>Annuler</button>
          <button
            type="submit"
            disabled={busy || !anyChange || !macFormatOk}
            style={{ ...btnStyle('#1e63ff'), opacity: (busy || !anyChange || !macFormatOk) ? 0.6 : 1 }}
          >
            {busy ? <i className="fa-solid fa-spinner fa-spin" /> : <i className="fa-solid fa-check" />}
            {busy ? 'Enregistrement…' : 'Enregistrer'}
          </button>
        </div>
      </form>
    </div>
  );
}


const inputStyle = {
  width: '100%', padding: '10px 12px', borderRadius: 10,
  border: '1px solid var(--border)', background: 'var(--bg)', color: 'var(--text)',
  fontSize: 14,
};

const modalBackdrop = {
  position: 'fixed', inset: 0, background: 'rgba(15,23,42,0.55)',
  display: 'flex', alignItems: 'center', justifyContent: 'center',
  zIndex: 999, padding: 20,
};
