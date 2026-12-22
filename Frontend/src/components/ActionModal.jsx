import React, { useEffect, useMemo, useState } from 'react';
import api from '../services/api';

const TERMINAL_STATUSES = new Set(['success', 'failed', 'timeout']);

const statusColor = (status) => {
  switch (status) {
    case 'success': return { bg: '#dcfce7', fg: '#166534', border: '#86efac' };
    case 'failed':
    case 'timeout': return { bg: '#fee2e2', fg: '#991b1b', border: '#fecaca' };
    case 'running':
    case 'dispatched': return { bg: '#dbeafe', fg: '#1e40af', border: '#93c5fd' };
    default: return { bg: '#f1f5f9', fg: '#475569', border: '#cbd5e1' };
  }
};

const labelFromStatus = (status) => {
  switch (status) {
    case 'pending': return 'Préparation…';
    case 'dispatched': return 'Envoyé à l\'équipement';
    case 'running': return 'Exécution en cours…';
    case 'success': return 'Terminé avec succès';
    case 'failed': return 'Échec';
    case 'timeout': return 'Timeout (équipement injoignable)';
    default: return status;
  }
};

const ActionModal = ({ objet, open, onClose }) => {
  const [actions, setActions] = useState([]);
  const [loading, setLoading] = useState(true);
  const [selected, setSelected] = useState(null);
  const [file, setFile] = useState(null);
  const [text, setText] = useState('');
  const [url, setUrl] = useState('');
  const [submitting, setSubmitting] = useState(false);
  const [task, setTask] = useState(null);
  const [error, setError] = useState('');
  const [printSettings, setPrintSettings] = useState({
    color: 'bw',
    copies: 1,
    format: 'A4',
    orientation: 'portrait',
    quality: 'normal',
  });

  const reset = () => {
    setSelected(null);
    setFile(null);
    setText('');
    setUrl('');
    setTask(null);
    setError('');
    setPrintSettings({
      color: 'bw',
      copies: 1,
      format: 'A4',
      orientation: 'portrait',
      quality: 'normal',
    });
  };

  useEffect(() => {
    if (!open || !objet?.id) return;
    setLoading(true);
    setError('');
    reset();
    api.get(`/objets/${objet.id}/actions`)
      .then((res) => setActions(Array.isArray(res.data) ? res.data : []))
      .catch(() => setError('Impossible de charger les actions disponibles.'))
      .finally(() => setLoading(false));
  }, [open, objet?.id]);

  useEffect(() => {
    if (!task || TERMINAL_STATUSES.has(task.status)) return;
    const pollId = setInterval(() => {
      api.get(`/tasks/${task.task_id || task.id_task}`)
        .then((res) => {
          const data = res.data || {};
          setTask((prev) => ({
            ...prev,
            status: data.status,
            result_url: data.result_url || prev.result_url,
            error: data.error || prev.error,
          }));
          if (TERMINAL_STATUSES.has(data.status)) clearInterval(pollId);
        })
        .catch(() => {});
    }, 2000);
    return () => clearInterval(pollId);
  }, [task?.task_id, task?.id_task, task?.status]);

  const currentSpec = useMemo(
    () => actions.find((a) => a.key === selected) || null,
    [actions, selected]
  );

  const canSubmit = useMemo(() => {
    if (!currentSpec || submitting) return false;
    const kind = currentSpec.input_kind;
    if (kind === 'file') return !!file;
    if (kind === 'url') return !!url.trim();
    if (kind === 'text') return currentSpec.optional || !!text.trim();
    return true;
  }, [currentSpec, file, url, text, submitting]);

  const supportsColor = useMemo(() => {
    if (!objet?.fonctionnalites) return false;
    return objet.fonctionnalites.some(f => 
      String(f).toLowerCase().includes('couleur')
    );
  }, [objet?.fonctionnalites]);

  const submit = async () => {
    if (!currentSpec) return;
    setSubmitting(true);
    setError('');
    try {
      const form = new FormData();
      form.append('action', currentSpec.key);
      if (currentSpec.input_kind === 'file' && file) form.append('file', file);
      if (currentSpec.input_kind === 'url') form.append('payload_url', url.trim());
      if (currentSpec.input_kind === 'text') form.append('payload_text', text.trim());
      
      // Ajout des réglages d'impression si c'est l'action imprimer
      if (currentSpec.key === 'imprimer') {
        form.append('settings', JSON.stringify(printSettings));
      }

      const res = await api.post(`/objets/${objet.id}/action`, form, {
        headers: { 'Content-Type': 'multipart/form-data' },
      });
      setTask({
        task_id: res.data.task_id,
        status: res.data.status,
        message: res.data.message,
        result_url: res.data.result_url,
      });
    } catch (err) {
      const status = err?.response?.status;
      const detail = err?.response?.data?.detail;
      let msg;
      if (Array.isArray(detail)) {
        msg = detail.map(d => `${(d.loc || []).join('.')} : ${d.msg}`).join(' • ');
      } else if (typeof detail === 'string') {
        msg = detail;
      } else {
        msg = err?.message || 'Échec de l\'action';
      }
      setError(`HTTP ${status || '?'} — ${msg}`);
    } finally {
      setSubmitting(false);
    }
  };

  if (!open) return null;

  const colors = task ? statusColor(task.status) : null;

  return (
    <div
      className="modal-backdrop"
      onClick={onClose}
      style={{
        position: 'fixed', inset: 0, background: 'rgba(15,23,42,0.55)',
        display: 'flex', alignItems: 'center', justifyContent: 'center',
        zIndex: 1000, padding: 16,
      }}
    >
      <div
        className="card"
        onClick={(e) => e.stopPropagation()}
        style={{
          background: 'var(--surface, #fff)', borderRadius: 14, width: 560,
          maxWidth: '100%', padding: 24, boxShadow: '0 20px 60px rgba(0,0,0,0.35)',
        }}
      >
        <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'flex-start', marginBottom: 16 }}>
          <div>
            <h3 style={{ margin: 0 }}>Action sur {objet?.name || objet?.nom_model || 'l\'équipement'}</h3>
            <p style={{ margin: '4px 0 0', color: 'var(--muted)', fontSize: '0.9rem' }}>
              {objet?.type || objet?.type_objet}
            </p>
          </div>
          <button
            type="button"
            className="icon-btn"
            onClick={onClose}
            aria-label="Fermer"
            style={{ background: 'transparent', border: 'none', fontSize: 22, cursor: 'pointer', color: '#64748b' }}
          >
            <i className="fa-solid fa-xmark" />
          </button>
        </div>

        {loading && <p>Chargement des actions…</p>}

        {!loading && actions.length === 0 && (
          <p style={{ color: '#64748b' }}>
            Aucune action disponible pour cet équipement.
          </p>
        )}

        {!loading && actions.length > 0 && !task && (
          <>
            <div style={{ display: 'grid', gap: 10, marginBottom: 16 }}>
              {actions.map((a) => (
                <button
                  key={a.key}
                  type="button"
                  onClick={() => { setSelected(a.key); setFile(null); setText(''); setUrl(''); setError(''); }}
                  style={{
                    padding: '12px 14px', borderRadius: 10,
                    border: `1px solid ${selected === a.key ? '#2563eb' : '#e2e8f0'}`,
                    background: selected === a.key ? '#eff6ff' : '#f8fafc',
                    display: 'flex', alignItems: 'center', gap: 10,
                    cursor: 'pointer', textAlign: 'left',
                  }}
                >
                  <i className="fa-solid fa-bolt" style={{ color: '#f59e0b' }} />
                  <span style={{ fontWeight: 600 }}>{a.label_fr}</span>
                </button>
              ))}
            </div>

            {currentSpec && (
              <div style={{ display: 'flex', flexDirection: 'column', gap: 10, marginBottom: 16 }}>
                {currentSpec.input_kind === 'file' && (
                  <div style={{ display: 'flex', flexDirection: 'column', gap: 12 }}>
                    <label style={{ display: 'flex', flexDirection: 'column', gap: 6 }}>
                      <span style={{ fontWeight: 600, fontSize: '0.9rem' }}>Fichier PDF à imprimer</span>
                      <input
                        type="file"
                        accept={currentSpec.accept || undefined}
                        className="input"
                        onChange={(e) => setFile(e.target.files?.[0] || null)}
                        style={{ padding: '8px', border: '1px solid #e2e8f0', borderRadius: '8px', background: '#fff' }}
                      />
                      {currentSpec.max_size && (
                        <small style={{ color: '#64748b' }}>
                          Max {(currentSpec.max_size / (1024 * 1024)).toFixed(0)} Mo
                        </small>
                      )}
                    </label>

                    {selected === 'imprimer' && (
                      <div style={{ 
                        marginTop: 8, 
                        padding: 16, 
                        background: '#f8fafc', 
                        borderRadius: 12, 
                        border: '1px solid #e2e8f0',
                        display: 'grid',
                        gridTemplateColumns: '1fr 1fr',
                        gap: 16
                      }}>
                        <div style={{ gridColumn: '1 / -1', borderBottom: '1px solid #e2e8f0', paddingBottom: 8, marginBottom: 4 }}>
                          <span style={{ fontWeight: 700, fontSize: '0.85rem', color: '#1e293b', textTransform: 'uppercase', letterSpacing: '0.025em' }}>
                            Paramètres d'impression
                          </span>
                        </div>

                        {supportsColor && (
                          <label style={{ display: 'flex', flexDirection: 'column', gap: 4 }}>
                            <span style={{ fontWeight: 600, fontSize: '0.85rem', display: 'flex', alignItems: 'center', gap: 6 }}>
                              <i className="fa-solid fa-palette" style={{ color: '#64748b', fontSize: '0.75rem' }} /> Mode Couleur
                            </span>
                            <select 
                              value={printSettings.color} 
                              onChange={(e) => setPrintSettings({...printSettings, color: e.target.value})}
                              style={{ padding: '8px', borderRadius: '8px', border: '1px solid #cbd5e1', fontSize: '0.9rem' }}
                            >
                              <option value="bw">Noir & Blanc</option>
                              <option value="color">Couleur</option>
                            </select>
                          </label>
                        )}

                        <label style={{ display: 'flex', flexDirection: 'column', gap: 4 }}>
                          <span style={{ fontWeight: 600, fontSize: '0.85rem', display: 'flex', alignItems: 'center', gap: 6 }}>
                            <i className="fa-solid fa-copy" style={{ color: '#64748b', fontSize: '0.75rem' }} /> Nombre de copies
                          </span>
                          <input 
                            type="number" 
                            min="1" 
                            max="99"
                            value={printSettings.copies} 
                            onChange={(e) => setPrintSettings({...printSettings, copies: parseInt(e.target.value) || 1})}
                            style={{ padding: '8px', borderRadius: '8px', border: '1px solid #cbd5e1', fontSize: '0.9rem' }}
                          />
                        </label>

                        <label style={{ display: 'flex', flexDirection: 'column', gap: 4 }}>
                          <span style={{ fontWeight: 600, fontSize: '0.85rem', display: 'flex', alignItems: 'center', gap: 6 }}>
                            <i className="fa-solid fa-file-lines" style={{ color: '#64748b', fontSize: '0.75rem' }} /> Format Papier
                          </span>
                          <select 
                            value={printSettings.format} 
                            onChange={(e) => setPrintSettings({...printSettings, format: e.target.value})}
                            style={{ padding: '8px', borderRadius: '8px', border: '1px solid #cbd5e1', fontSize: '0.9rem' }}
                          >
                            <option value="A4">A4</option>
                            <option value="A3">A3</option>
                          </select>
                        </label>

                        <label style={{ display: 'flex', flexDirection: 'column', gap: 4 }}>
                          <span style={{ fontWeight: 600, fontSize: '0.85rem', display: 'flex', alignItems: 'center', gap: 6 }}>
                            <i className="fa-solid fa-arrows-rotate" style={{ color: '#64748b', fontSize: '0.75rem' }} /> Orientation
                          </span>
                          <select 
                            value={printSettings.orientation} 
                            onChange={(e) => setPrintSettings({...printSettings, orientation: e.target.value})}
                            style={{ padding: '8px', borderRadius: '8px', border: '1px solid #cbd5e1', fontSize: '0.9rem' }}
                          >
                            <option value="portrait">Portrait</option>
                            <option value="landscape">Paysage</option>
                          </select>
                        </label>

                        <label style={{ display: 'flex', flexDirection: 'column', gap: 4, gridColumn: '1 / -1' }}>
                          <span style={{ fontWeight: 600, fontSize: '0.85rem', display: 'flex', alignItems: 'center', gap: 6 }}>
                            <i className="fa-solid fa-sliders" style={{ color: '#64748b', fontSize: '0.75rem' }} /> Qualité d'impression
                          </span>
                          <div style={{ display: 'flex', gap: 8 }}>
                            {['draft', 'normal', 'high'].map(q => (
                              <button
                                key={q}
                                type="button"
                                onClick={() => setPrintSettings({...printSettings, quality: q})}
                                style={{
                                  flex: 1,
                                  padding: '8px 10px',
                                  borderRadius: '8px',
                                  fontSize: '0.8rem',
                                  fontWeight: 600,
                                  border: `1px solid ${printSettings.quality === q ? '#2563eb' : '#cbd5e1'}`,
                                  background: printSettings.quality === q ? '#eff6ff' : '#fff',
                                  color: printSettings.quality === q ? '#2563eb' : '#64748b',
                                  cursor: 'pointer',
                                  textTransform: 'capitalize',
                                  transition: 'all 0.2s'
                                }}
                              >
                                {q === 'draft' ? 'Brouillon' : q === 'normal' ? 'Normal' : 'Haute'}
                              </button>
                            ))}
                          </div>
                        </label>
                      </div>
                    )}
                  </div>
                )}
                {currentSpec.input_kind === 'url' && (
                  <label style={{ display: 'flex', flexDirection: 'column', gap: 6 }}>
                    <span style={{ fontWeight: 600, fontSize: '0.9rem' }}>URL</span>
                    <input
                      type="url"
                      className="input"
                      placeholder={currentSpec.placeholder || 'https://…'}
                      value={url}
                      onChange={(e) => setUrl(e.target.value)}
                    />
                  </label>
                )}
                {currentSpec.input_kind === 'text' && (
                  <label style={{ display: 'flex', flexDirection: 'column', gap: 6 }}>
                    <span style={{ fontWeight: 600, fontSize: '0.9rem' }}>
                      Texte {currentSpec.optional ? '(optionnel)' : ''}
                    </span>
                    <textarea
                      className="input"
                      rows={3}
                      placeholder={currentSpec.placeholder}
                      value={text}
                      onChange={(e) => setText(e.target.value)}
                    />
                  </label>
                )}
                {currentSpec.input_kind === 'none' && (
                  <p style={{ color: '#475569' }}>
                    Cette action ne nécessite aucun paramètre.
                  </p>
                )}
              </div>
            )}

            {error && (
              <div style={{ padding: 10, borderRadius: 8, background: '#fee2e2', color: '#991b1b', marginBottom: 12 }}>
                {error}
              </div>
            )}

            <div style={{ display: 'flex', justifyContent: 'flex-end', gap: 8 }}>
              <button type="button" onClick={onClose} className="btn">Annuler</button>
              <button
                type="button"
                onClick={submit}
                disabled={!canSubmit}
                style={{
                  background: canSubmit ? '#2563eb' : '#94a3b8',
                  color: '#ffffff', border: 'none', padding: '10px 16px',
                  borderRadius: 8, cursor: canSubmit ? 'pointer' : 'not-allowed',
                  fontWeight: 600,
                }}
              >
                <i className={`fa-solid ${submitting ? 'fa-spinner fa-spin' : 'fa-paper-plane'}`} style={{ marginRight: 6 }} />
                {submitting ? 'Envoi…' : 'Exécuter'}
              </button>
            </div>
          </>
        )}

        {task && (
          <div>
            <div style={{
              padding: 14, borderRadius: 10,
              background: colors.bg, color: colors.fg,
              border: `1px solid ${colors.border}`, marginBottom: 14,
            }}>
              <strong>{labelFromStatus(task.status)}</strong>
              {task.error && <div style={{ marginTop: 6, fontSize: '0.9rem' }}>{task.error}</div>}
              {task.result_url && (
                <div style={{ marginTop: 10 }}>
                  {/* Caméra IP : prévisualisation MJPEG inline. Le navigateur
                      gère nativement multipart/x-mixed-replace via <img>. */}
                  {selected === 'view_stream' ? (
                    <CameraStreamPreview url={task.result_url} />
                  ) : null}
                  <a
                    href={task.result_url}
                    target="_blank"
                    rel="noopener noreferrer"
                    style={{ color: colors.fg, fontWeight: 600, textDecoration: 'underline', marginTop: 8, display: 'inline-block' }}
                  >
                    {selected === 'view_stream' ? 'Ouvrir le flux plein écran ↗' : 'Ouvrir le résultat ↗'}
                  </a>
                </div>
              )}
            </div>
            <div style={{ display: 'flex', justifyContent: 'space-between', gap: 8 }}>
              <button type="button" onClick={reset} className="btn">
                Nouvelle action
              </button>
              <button type="button" onClick={onClose} className="btn btn-primary"
                style={{ background: '#2563eb', color: '#ffffff', border: 'none', padding: '10px 16px', borderRadius: 8, cursor: 'pointer', fontWeight: 600 }}>
                Fermer
              </button>
            </div>
          </div>
        )}
      </div>
    </div>
  );
};


// ─────────────────────────────────────────────────────────────────
//  Prévisualisation du flux MJPEG d'une caméra IP
//  - Loading spinner pendant que le navigateur établit le multipart
//  - État erreur si le flux est inaccessible (ex: webcam désactivée)
//  - Bouton fullscreen + bouton refresh
//  - Cache-bust à chaque refresh pour forcer une nouvelle connexion
// ─────────────────────────────────────────────────────────────────
const CameraStreamPreview = ({ url }) => {
  const [loaded, setLoaded] = React.useState(false);
  const [error, setError] = React.useState(false);
  const [cacheKey, setCacheKey] = React.useState(Date.now());
  const containerRef = React.useRef(null);

  React.useEffect(() => {
    console.log('[FRONT CAMERA MODAL]', { url, cacheKey });
  }, [url, cacheKey]);

  const refresh = () => {
    setLoaded(false);
    setError(false);
    setCacheKey(Date.now());
  };

  const goFullscreen = () => {
    const el = containerRef.current;
    if (!el) return;
    if (el.requestFullscreen) el.requestFullscreen();
    else if (el.webkitRequestFullscreen) el.webkitRequestFullscreen();
  };

  return (
    <div
      ref={containerRef}
      style={{
        marginBottom: 10, borderRadius: 10, overflow: 'hidden',
        background: '#000', border: '1px solid rgba(0,0,0,0.1)',
        position: 'relative', minHeight: 240,
      }}
    >
      {/* Loading state */}
      {!loaded && !error && (
        <div style={{
          position: 'absolute', inset: 0, display: 'flex',
          alignItems: 'center', justifyContent: 'center',
          color: '#94a3b8', fontSize: 13, flexDirection: 'column', gap: 10,
        }}>
          <i className="fa-solid fa-spinner fa-spin" style={{ fontSize: 28 }} />
          <span>Connexion au flux vidéo…</span>
        </div>
      )}

      {/* Error state */}
      {error && (
        <div style={{
          position: 'absolute', inset: 0, display: 'flex',
          alignItems: 'center', justifyContent: 'center', flexDirection: 'column',
          gap: 10, color: '#f87171', padding: 20, textAlign: 'center',
        }}>
          <i className="fa-solid fa-video-slash" style={{ fontSize: 32 }} />
          <strong>Flux indisponible</strong>
          <span style={{ fontSize: 12, color: '#94a3b8' }}>
            La caméra ne répond pas. Vérifie qu'elle tourne et que ton réseau est OK.
          </span>
          <button
            onClick={refresh}
            style={{
              padding: '8px 16px', borderRadius: 8, border: '1px solid #94a3b8',
              background: 'transparent', color: '#fff', cursor: 'pointer', fontWeight: 600,
            }}
          >
            <i className="fa-solid fa-rotate-right" /> Réessayer
          </button>
        </div>
      )}

      {/* Le flux MJPEG */}
      <img
        key={cacheKey}
        src={`${url}${url.includes('?') ? '&' : '?'}_=${cacheKey}`}
        alt="Flux caméra en direct"
        onLoad={() => setLoaded(true)}
        onError={() => { setError(true); console.error('[STREAM ERROR]', url); }}
        style={{
          display: 'block', width: '100%',
          maxHeight: 420, objectFit: 'contain',
          opacity: loaded && !error ? 1 : 0,
          transition: 'opacity 0.3s',
        }}
      />

      {/* Overlay controls */}
      {loaded && !error && (
        <div style={{
          position: 'absolute', top: 8, right: 8, display: 'flex', gap: 6,
        }}>
          <button
            onClick={refresh}
            title="Reconnecter le flux"
            style={{
              border: 'none', cursor: 'pointer',
              background: 'rgba(0,0,0,0.55)', color: '#fff',
              padding: '6px 10px', borderRadius: 6, fontSize: 12,
            }}
          >
            <i className="fa-solid fa-rotate-right" />
          </button>
          <button
            onClick={goFullscreen}
            title="Plein écran"
            style={{
              border: 'none', cursor: 'pointer',
              background: 'rgba(0,0,0,0.55)', color: '#fff',
              padding: '6px 10px', borderRadius: 6, fontSize: 12,
            }}
          >
            <i className="fa-solid fa-expand" />
          </button>
        </div>
      )}

      {/* Badge LIVE */}
      {loaded && !error && (
        <div style={{
          position: 'absolute', top: 8, left: 8,
          background: 'rgba(220, 38, 38, 0.92)', color: '#fff',
          padding: '4px 10px', borderRadius: 999, fontSize: 11, fontWeight: 700,
          display: 'flex', alignItems: 'center', gap: 6,
        }}>
          <span style={{
            width: 7, height: 7, borderRadius: '50%', background: '#fff',
            animation: 'pulse-live 1.5s ease-in-out infinite',
          }} />
          LIVE
        </div>
      )}

      <style>{`
        @keyframes pulse-live {
          0%, 100% { opacity: 1; }
          50% { opacity: 0.3; }
        }
      `}</style>
    </div>
  );
};

export default ActionModal;
